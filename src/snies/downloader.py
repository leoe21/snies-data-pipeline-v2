"""Descargador de los recursos catalogados por snies.scraper.

Reglas duras (ver PROMPT_FASE1_DESCARGA.md sección 4):
- Streaming a un `.part` en la misma carpeta destino, luego rename atómico.
- Máximo `settings.max_concurrencia` descargas simultáneas (por defecto 3),
  con una pausa entre peticiones: es un portal público de una entidad del
  Estado, no hay que saturarlo.
- Reintentos con backoff exponencial (3 intentos) ante 5xx, timeout o
  conexión cortada (tenacity).
- Verificación de magic bytes (`PK\\x03\\x04`) antes de dar el archivo por
  bueno. Si llega HTML u otra cosa, se borra y se marca como fallido.
- sha256 + tamaño; si el archivo ya existe en disco con el mismo sha256
  registrado en el manifiesto, se salta (a menos que --force).
- Un fallo individual no aborta la corrida.
- `data/raw/` y las rutas dentro de `Bases_consolidadas/` ya descargadas son
  inmutables: este módulo nunca reescribe un archivo bueno salvo --force.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

import httpx
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from snies.config import Settings, get_settings
from snies.scraper import leer_catalogo_csv

MAGIC_BYTES_ZIP = b"PK\x03\x04"  # xlsx y xlsb son contenedores ZIP (OOXML)
PAUSA_ENTRE_PETICIONES_SEGUNDOS = 0.5

logger = logging.getLogger("snies.downloader")


class DescargaFallida(Exception):
    """Error recuperable: dispara el reintento de tenacity."""


class RespuestaNoBinaria(Exception):
    """El servidor devolvió algo que no son magic bytes de zip (p.ej. HTML de error).
    No se reintenta: es un fallo determinístico del recurso, no de la red."""


@dataclass
class ResultadoDescarga:
    articulo_id: int
    grupo: str
    anio: str
    url: str
    ruta_relativa: str
    sha256: str | None
    bytes: int | None
    http_status: int | None
    content_type: str | None
    descargado_en: str | None
    intentos: int
    estado: str  # ok | fallido | saltado
    error: str | None = None


def _sha256_de_archivo(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _cargar_manifiesto(path: Path) -> dict:
    if path.exists():
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    return {}


def _guardar_manifiesto(path: Path, manifiesto: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(manifiesto, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _log_linea(log_path: Path, mensaje: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat()
    with log_path.open("a", encoding="utf-8") as f:
        f.write(f"[{ts}] {mensaje}\n")


def _es_reintentable(exc: BaseException) -> bool:
    if isinstance(exc, RespuestaNoBinaria):
        return False
    return isinstance(
        exc,
        (
            DescargaFallida,
            httpx.TimeoutException,
            httpx.TransportError,
        ),
    )


def _procesar_fila(
    fila: dict,
    settings: Settings,
    manifiesto: dict,
    manifiesto_lock: Lock,
    force: bool,
    dry_run: bool,
    progress: Progress | None,
) -> ResultadoDescarga:
    articulo_id = int(fila["articulo_id"])
    grupo = fila["grupo"]
    anio = fila["anio"]
    url = fila["url"]
    carpeta = fila["carpeta"]
    nombre_archivo = fila["nombre_archivo"]
    ruta_relativa = str(Path(carpeta) / nombre_archivo)
    destino_final = settings.descargas_dir / carpeta / nombre_archivo

    clave = ruta_relativa.replace("\\", "/")

    # --- Saltar si ya está en el manifiesto con el mismo sha256 y sigue en disco ---
    if not force and destino_final.exists():
        previo = manifiesto.get(clave)
        if previo and previo.get("estado") == "ok" and previo.get("sha256"):
            sha_actual = _sha256_de_archivo(destino_final)
            if sha_actual == previo["sha256"]:
                return ResultadoDescarga(
                    articulo_id=articulo_id,
                    grupo=grupo,
                    anio=anio,
                    url=url,
                    ruta_relativa=clave,
                    sha256=sha_actual,
                    bytes=destino_final.stat().st_size,
                    http_status=previo.get("http_status"),
                    content_type=previo.get("content_type"),
                    descargado_en=previo.get("descargado_en"),
                    intentos=0,
                    estado="saltado",
                )

    if dry_run:
        return ResultadoDescarga(
            articulo_id=articulo_id,
            grupo=grupo,
            anio=anio,
            url=url,
            ruta_relativa=clave,
            sha256=None,
            bytes=None,
            http_status=None,
            content_type=None,
            descargado_en=None,
            intentos=0,
            estado="dry-run",
        )

    task_id = None
    if progress is not None:
        task_id = progress.add_task(f"{grupo}/{nombre_archivo}", total=None)

    intentos = 0
    try:
        with httpx.Client(
            headers={"User-Agent": settings.user_agent},
            timeout=settings.timeout_segundos,
            follow_redirects=True,
        ) as client:
            time.sleep(PAUSA_ENTRE_PETICIONES_SEGUNDOS)

            def _contador():
                nonlocal intentos
                intentos += 1

            # tenacity no expone fácilmente el conteo desde fuera; lo llevamos
            # a mano envolviendo la llamada.
            status, content_type, nbytes, sha256 = _reintentar_y_contar(
                client, url, destino_final, progress, task_id, _contador
            )

        resultado = ResultadoDescarga(
            articulo_id=articulo_id,
            grupo=grupo,
            anio=anio,
            url=url,
            ruta_relativa=clave,
            sha256=sha256,
            bytes=nbytes,
            http_status=status,
            content_type=content_type,
            descargado_en=datetime.now(timezone.utc).isoformat(),
            intentos=intentos,
            estado="ok",
        )
    except Exception as exc:  # noqa: BLE001 - un fallo no debe abortar la corrida
        resultado = ResultadoDescarga(
            articulo_id=articulo_id,
            grupo=grupo,
            anio=anio,
            url=url,
            ruta_relativa=clave,
            sha256=None,
            bytes=None,
            http_status=getattr(exc, "response", None) and exc.response.status_code or None,
            content_type=None,
            descargado_en=None,
            intentos=intentos or 1,
            estado="fallido",
            error=str(exc),
        )
    finally:
        if progress is not None and task_id is not None:
            progress.remove_task(task_id)

    with manifiesto_lock:
        manifiesto[clave] = {
            k: v for k, v in asdict(resultado).items() if k != "ruta_relativa"
        }
        manifiesto[clave]["ruta_relativa"] = clave

    return resultado


def _reintentar_y_contar(client, url, destino_final, progress, task_id, contador):
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type((DescargaFallida, httpx.TimeoutException, httpx.TransportError)),
        reraise=True,
    )
    def _intento():
        contador()
        return _un_intento(client, url, destino_final, progress, task_id)

    return _intento()


def _un_intento(client: httpx.Client, url: str, destino_final: Path, progress, task_id):
    part_path = destino_final.with_suffix(destino_final.suffix + ".part")
    try:
        with client.stream("GET", url) as r:
            if r.status_code >= 500:
                raise DescargaFallida(f"HTTP {r.status_code}")
            if r.status_code != 200:
                raise RespuestaNoBinaria(f"HTTP {r.status_code}")

            content_type = r.headers.get("content-type", "")
            total = int(r.headers.get("content-length", 0)) or None
            if progress is not None and total:
                progress.update(task_id, total=total)

            part_path.parent.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha256()
            bytes_escritos = 0
            primeros_bytes = b""
            with part_path.open("wb") as f:
                for chunk in r.iter_bytes(chunk_size=1024 * 256):
                    if not chunk:
                        continue
                    if len(primeros_bytes) < 4:
                        primeros_bytes += chunk[: 4 - len(primeros_bytes)]
                    f.write(chunk)
                    h.update(chunk)
                    bytes_escritos += len(chunk)
                    if progress is not None:
                        progress.update(task_id, advance=len(chunk))

            if not primeros_bytes.startswith(MAGIC_BYTES_ZIP):
                part_path.unlink(missing_ok=True)
                raise RespuestaNoBinaria(
                    f"magic bytes inesperados: {primeros_bytes!r} (content-type={content_type})"
                )

            os.replace(part_path, destino_final)
            return r.status_code, content_type, bytes_escritos, h.hexdigest()
    except (httpx.TimeoutException, httpx.TransportError):
        part_path.unlink(missing_ok=True)
        raise
    except DescargaFallida:
        part_path.unlink(missing_ok=True)
        raise


def ejecutar_download(
    grupo: str | None = None,
    anio: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    settings: Settings | None = None,
) -> list[ResultadoDescarga]:
    settings = settings or get_settings()
    catalogo_path = settings.descargas_dir / "_catalogo.csv"
    manifiesto_path = settings.descargas_dir / "_manifiesto.json"
    log_path = settings.descargas_dir / "_descargas.log"

    if not catalogo_path.exists():
        raise FileNotFoundError(
            f"No existe {catalogo_path}. Ejecuta `snies scrape` primero."
        )

    filas = leer_catalogo_csv(catalogo_path)
    filas = [f for f in filas if not f.get("superseded_by") and f.get("grupo")]

    if grupo:
        filas = [f for f in filas if f["grupo"] == grupo]
    if anio:
        filas = [f for f in filas if f.get("anio") == str(anio)]

    manifiesto = _cargar_manifiesto(manifiesto_path)
    manifiesto_lock = Lock()

    resultados: list[ResultadoDescarga] = []

    columnas_progreso = [
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
    ]

    with Progress(*columnas_progreso) as progress:
        with ThreadPoolExecutor(max_workers=settings.max_concurrencia) as executor:
            futuros = {
                executor.submit(
                    _procesar_fila,
                    fila,
                    settings,
                    manifiesto,
                    manifiesto_lock,
                    force,
                    dry_run,
                    progress,
                ): fila
                for fila in filas
            }
            for fut in as_completed(futuros):
                resultado = fut.result()
                resultados.append(resultado)
                mensaje = (
                    f"{resultado.estado.upper()} {resultado.ruta_relativa} "
                    f"(articulo_id={resultado.articulo_id}, intentos={resultado.intentos}"
                    + (f", error={resultado.error}" if resultado.error else "")
                    + ")"
                )
                _log_linea(log_path, mensaje)

    if not dry_run:
        _guardar_manifiesto(manifiesto_path, manifiesto)

    return resultados
