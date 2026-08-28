"""CLI del pipeline SNIES (Fase 1: solo catálogo y descarga)."""

from __future__ import annotations

from pathlib import Path

import typer

from snies.config import get_settings
from snies.scraper import ejecutar_scrape, leer_catalogo_csv

app = typer.Typer(
    name="snies",
    help="Pipeline de descarga de las Bases consolidadas del SNIES.",
    no_args_is_help=True,
)


@app.command()
def scrape() -> None:
    """Reconstruye el catálogo de archivos desde el portal del SNIES."""
    settings = get_settings()
    recursos = ejecutar_scrape(settings)

    total = len(recursos)
    descargables = sum(1 for r in recursos if r.superseded_by is None)
    sin_clasificar = sum(1 for r in recursos if r.grupo is None or r.anio is None)

    typer.echo(f"Catálogo generado: {settings.descargas_dir / '_catalogo.csv'}")
    typer.echo(f"Total de enlaces: {total}")
    typer.echo(f"Descargables (sin duplicados superados): {descargables}")
    if sin_clasificar:
        typer.echo(f"AVISO: {sin_clasificar} recursos sin grupo/año detectado.")


@app.command()
def download(
    grupo: str = typer.Option(None, help="Filtra por grupo (ej. metadatos, docentes)."),
    anio: int = typer.Option(None, help="Filtra por año."),
    force: bool = typer.Option(False, help="Vuelve a descargar aunque el sha256 coincida."),
    dry_run: bool = typer.Option(False, "--dry-run", help="No descarga, solo muestra qué haría."),
) -> None:
    """Descarga los archivos del catálogo que falten o hayan cambiado."""
    from snies.downloader import ejecutar_download

    settings = get_settings()
    resultados = ejecutar_download(
        grupo=grupo, anio=anio, force=force, dry_run=dry_run, settings=settings
    )

    ok = [r for r in resultados if r.estado == "ok"]
    saltados = [r for r in resultados if r.estado == "saltado"]
    fallidos = [r for r in resultados if r.estado == "fallido"]
    dry = [r for r in resultados if r.estado == "dry-run"]

    typer.echo(f"OK: {len(ok)}  Saltados: {len(saltados)}  Fallidos: {len(fallidos)}  Dry-run: {len(dry)}")
    if fallidos:
        typer.echo("Fallidos:")
        for r in fallidos:
            typer.echo(f"  - {r.ruta_relativa}: {r.error}")


@app.command()
def status() -> None:
    """Muestra el estado del catálogo y las descargas."""
    import json

    settings = get_settings()
    catalogo_path = settings.descargas_dir / "_catalogo.csv"
    manifiesto_path = settings.descargas_dir / "_manifiesto.json"

    if not catalogo_path.exists():
        typer.echo("No hay catálogo. Ejecuta `snies scrape` primero.")
        raise typer.Exit(code=1)

    filas = [f for f in leer_catalogo_csv(catalogo_path) if not f.get("superseded_by") and f.get("grupo")]
    manifiesto = {}
    if manifiesto_path.exists():
        with manifiesto_path.open(encoding="utf-8") as f:
            manifiesto = json.load(f)

    faltantes = []
    fallidos = []
    en_disco_no_ok = []

    for fila in filas:
        clave = f"{fila['carpeta']}/{fila['nombre_archivo']}"
        destino = settings.descargas_dir / fila["carpeta"] / fila["nombre_archivo"]
        registro = manifiesto.get(clave)

        if not destino.exists():
            faltantes.append(clave)
            continue
        if registro and registro.get("estado") == "fallido":
            fallidos.append(clave)

    nuevos_en_manifiesto = [k for k in manifiesto if k not in {f"{f['carpeta']}/{f['nombre_archivo']}" for f in filas}]

    typer.echo(f"Recursos esperados: {len(filas)}")
    typer.echo(f"Faltantes en disco: {len(faltantes)}")
    for f in faltantes[:20]:
        typer.echo(f"  - {f}")
    typer.echo(f"Registrados como fallidos en el manifiesto: {len(fallidos)}")
    for f in fallidos:
        typer.echo(f"  - {f}")
    if nuevos_en_manifiesto:
        typer.echo(f"En manifiesto pero ya no están en el catálogo: {len(nuevos_en_manifiesto)}")


if __name__ == "__main__":
    app()
