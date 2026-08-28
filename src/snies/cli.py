"""CLI del pipeline SNIES (Fase 1: solo catálogo y descarga)."""

import typer

app = typer.Typer(
    name="snies",
    help="Pipeline de descarga de las Bases consolidadas del SNIES.",
    no_args_is_help=True,
)


@app.command()
def scrape() -> None:
    """Reconstruye el catálogo de archivos desde el portal del SNIES."""
    typer.echo("scrape: aún no implementado")


@app.command()
def download() -> None:
    """Descarga los archivos del catálogo que falten o hayan cambiado."""
    typer.echo("download: aún no implementado")


@app.command()
def status() -> None:
    """Muestra el estado del catálogo y las descargas."""
    typer.echo("status: aún no implementado")


if __name__ == "__main__":
    app()
