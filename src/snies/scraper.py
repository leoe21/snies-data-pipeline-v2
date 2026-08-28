"""Scraper del catálogo de "Bases consolidadas" del SNIES.

Reglas clave (ver .claude/skills/snies-bases-consolidadas/SKILL.md y
PROMPT_FASE1_DESCARGA.md):
- La tabla del catálogo viene renderizada en el HTML del servidor: basta
  httpx + BeautifulSoup(lxml), sin Selenium/Playwright.
- El grupo y el año se derivan del texto/título del enlace, NUNCA de la
  columna "Perfil" de la tabla (está corrupta).
- Cada fila trae el enlace duplicado (ícono + texto): deduplicar por href.
- Duplicados por (grupo, anio): gana el articulo_id mayor; el descartado
  queda marcado con superseded_by y no se descarga.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from snies.config import Settings, get_settings

# --- Estructura de salida (Bases_consolidadas/) -----------------------------
# Orden de detección: metadatos > primer curso > matriculado > admitido >
# inscrito > graduado > docente > administrativo.
GRUPOS: list[tuple[str, str]] = [
    ("metadatos", "metadatos"),
    ("matriculados_primer_curso", "primer curso"),
    ("matriculados", "matriculado"),
    ("admitidos", "admitido"),
    ("inscritos", "inscrito"),
    ("graduados", "graduado"),
    ("docentes", "docente"),
    ("administrativos", "administrativo"),
]

CARPETAS: dict[str, str] = {
    "metadatos": "00_Metadatos",
    "administrativos": "01_Adminitrativos",
    "docentes": "02_Docentes",
    "inscritos": "03_Estudiantes_Inscritos",
    "admitidos": "04_Estudiantes_Admitidos",
    "matriculados_primer_curso": "05_Estudiantes_Matriculados_primer_curso",
    "matriculados": "06_Estudiantes_Matriculados",
    "graduados": "07_Estudiantes_Graduados",
}

PREFIJOS: dict[str, str] = {
    "metadatos": "metadatos",
    "administrativos": "administrativos",
    "docentes": "docentes",
    "inscritos": "estudiantes_inscritos",
    "admitidos": "estudiantes_admitidos",
    "matriculados_primer_curso": "estudiantes_matriculados_primer_curso",
    "matriculados": "estudiantes_matriculados",
    "graduados": "estudiantes_graduados",
}

CATALOGO_COLUMNAS = [
    "articulo_id",
    "grupo",
    "carpeta",
    "anio",
    "es_historico",
    "titulo_crudo",
    "url",
    "extension",
    "nombre_archivo",
    "superseded_by",
]

_RECURSO_RE = re.compile(r"articles-(\d+)_recurso\.(\w+)", re.IGNORECASE)
_ANIO_RE = re.compile(r"(\d{4})")
_HASTA_RE = re.compile(r"hasta\s+(\d{4})")
_RANGO_RE = re.compile(r"(\d{4})\s+a\s+(\d{4})")


def normalizar_titulo(titulo: str) -> str:
    """Sin tildes, minúsculas, espacios colapsados."""
    t = unicodedata.normalize("NFKD", titulo)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.lower()
    t = re.sub(r"\s+", " ", t).strip()
    return t


def detectar_grupo(titulo_normalizado: str) -> str | None:
    for slug, patron in GRUPOS:
        if patron in titulo_normalizado:
            return slug
    return None


def detectar_anio(titulo_normalizado: str) -> tuple[int | None, bool]:
    """Devuelve (anio, es_historico)."""
    m = _RANGO_RE.search(titulo_normalizado)
    if m:
        return int(m.group(2)), True

    m = _HASTA_RE.search(titulo_normalizado)
    if m:
        return int(m.group(1)), True

    anios = _ANIO_RE.findall(titulo_normalizado)
    if anios:
        return int(anios[-1]), False

    return None, False


@dataclass
class Recurso:
    articulo_id: int
    grupo: str | None
    carpeta: str | None
    anio: int | None
    es_historico: bool
    titulo_crudo: str
    url: str
    extension: str
    nombre_archivo: str | None
    superseded_by: int | None = None


def _nombre_archivo(grupo: str, anio: int | None, es_historico: bool, ext: str) -> str:
    prefijo = PREFIJOS[grupo]
    if es_historico:
        if grupo == "graduados":
            return f"{prefijo}_2001_2017.{ext}"
        return f"{prefijo}_hasta_{anio}.{ext}"
    return f"{prefijo}_{anio}.{ext}"


def obtener_html(settings: Settings | None = None) -> tuple[str, str]:
    """Devuelve (html, url_final) — url_final tras seguir redirecciones, útil
    como base de respaldo para resolver hrefs relativos si el HTML no trae
    su propio `<base>`."""
    settings = settings or get_settings()
    with httpx.Client(
        headers={"User-Agent": settings.user_agent},
        timeout=settings.timeout_segundos,
        follow_redirects=True,
    ) as client:
        r = client.get(settings.snies_url)
        r.raise_for_status()
        return r.text, str(r.url)


def guardar_fixture_si_no_existe(html: str, fixture_path: Path) -> None:
    if not fixture_path.exists():
        fixture_path.parent.mkdir(parents=True, exist_ok=True)
        fixture_path.write_text(html, encoding="utf-8")


def parsear_catalogo(html: str, base_url: str | None = None) -> list[Recurso]:
    """Parsea el HTML del catálogo y devuelve la lista de recursos, ya con
    duplicados resueltos (superseded_by poblado, no eliminados).

    Resolución de URLs relativas: la página trae un ``<base href="...">``
    (típicamente `https://snies.mineducacion.gov.co/1778/w3-propertyvalue-...`),
    que es la referencia real para los `<a href="articles-..._recurso.xlsx">`
    relativos. Si el HTML no trae `<base>` (p. ej. un fixture recortado a
    mano), se usa `base_url` como respaldo.
    """
    soup = BeautifulSoup(html, "lxml")
    anchors = soup.select('a[href*="_recurso."]')

    base_tag = soup.find("base", href=True)
    base = base_tag["href"] if base_tag else (base_url or get_settings().snies_url)

    vistos_href: set[str] = set()
    recursos: list[Recurso] = []

    for a in anchors:
        href = a.get("href", "")
        if not href or href in vistos_href:
            continue
        vistos_href.add(href)

        m = _RECURSO_RE.search(href)
        if not m:
            continue
        articulo_id = int(m.group(1))
        extension = m.group(2).lower()

        url = urljoin(base, href)

        titulo_crudo = (a.get("title") or a.get_text() or "").strip()
        titulo_norm = normalizar_titulo(titulo_crudo)

        grupo = detectar_grupo(titulo_norm)
        anio, es_historico = detectar_anio(titulo_norm)

        nombre_archivo = None
        carpeta = None
        if grupo is not None and anio is not None:
            carpeta = CARPETAS[grupo]
            nombre_archivo = _nombre_archivo(grupo, anio, es_historico, extension)

        recursos.append(
            Recurso(
                articulo_id=articulo_id,
                grupo=grupo,
                carpeta=carpeta,
                anio=anio,
                es_historico=es_historico,
                titulo_crudo=titulo_crudo,
                url=url,
                extension=extension,
                nombre_archivo=nombre_archivo,
            )
        )

    _resolver_duplicados(recursos)
    return recursos


def _resolver_duplicados(recursos: list[Recurso]) -> None:
    """Para cada (grupo, anio) con más de un articulo_id, conserva el mayor y
    marca el resto con superseded_by. Muta la lista in-place."""
    grupos_anios: dict[tuple[str, int], list[Recurso]] = {}
    for r in recursos:
        if r.grupo is None or r.anio is None:
            continue
        grupos_anios.setdefault((r.grupo, r.anio), []).append(r)

    for _, items in grupos_anios.items():
        if len(items) <= 1:
            continue
        ganador = max(items, key=lambda r: r.articulo_id)
        for r in items:
            if r.articulo_id != ganador.articulo_id:
                r.superseded_by = ganador.articulo_id


def crear_estructura_carpetas(base_dir: Path) -> None:
    base_dir.mkdir(parents=True, exist_ok=True)
    for carpeta in CARPETAS.values():
        (base_dir / carpeta).mkdir(parents=True, exist_ok=True)


def escribir_catalogo_csv(recursos: list[Recurso], destino: Path) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    with destino.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(CATALOGO_COLUMNAS)
        for r in sorted(recursos, key=lambda r: r.articulo_id):
            writer.writerow(
                [
                    r.articulo_id,
                    r.grupo or "",
                    r.carpeta or "",
                    r.anio if r.anio is not None else "",
                    r.es_historico,
                    r.titulo_crudo,
                    r.url,
                    r.extension,
                    r.nombre_archivo or "",
                    r.superseded_by if r.superseded_by is not None else "",
                ]
            )


def leer_catalogo_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def ejecutar_scrape(settings: Settings | None = None) -> list[Recurso]:
    """Punto de entrada usado por la CLI: descarga el HTML fresco, guarda el
    fixture si no existe, parsea, resuelve duplicados, crea la estructura de
    carpetas y escribe el catálogo CSV."""
    settings = settings or get_settings()

    html, url_final = obtener_html(settings)

    repo_root = Path(__file__).resolve().parents[2]
    fixture_path = repo_root / "tests" / "fixtures" / "catalogo.html"
    guardar_fixture_si_no_existe(html, fixture_path)

    recursos = parsear_catalogo(html, base_url=url_final)

    crear_estructura_carpetas(settings.descargas_dir)
    escribir_catalogo_csv(recursos, settings.descargas_dir / "_catalogo.csv")

    return recursos
