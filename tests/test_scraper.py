"""Pruebas del scraper del catálogo SNIES, sin red, usando el HTML fijado en
tests/fixtures/catalogo.html."""

from pathlib import Path

import pytest

from snies.scraper import (
    CARPETAS,
    detectar_anio,
    detectar_grupo,
    normalizar_titulo,
    parsear_catalogo,
)

FIXTURE = Path(__file__).parent / "fixtures" / "catalogo.html"


@pytest.fixture(scope="module")
def html() -> str:
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def recursos(html):
    return parsear_catalogo(html)


# --- Conteos generales -------------------------------------------------


def test_total_enlaces(recursos):
    assert len(recursos) == 92


def test_descargables_tras_dedup(recursos):
    descargables = [r for r in recursos if r.superseded_by is None]
    assert len(descargables) == 91


def test_todos_los_recursos_tienen_grupo_y_anio(recursos):
    sin_clasificar = [r for r in recursos if r.grupo is None or r.anio is None]
    assert sin_clasificar == []


def test_conteo_por_grupo(recursos):
    descargables = [r for r in recursos if r.superseded_by is None]
    esperado = {
        "metadatos": 4,
        "administrativos": 13,
        "docentes": 13,
        "inscritos": 13,
        "admitidos": 13,
        "matriculados_primer_curso": 13,
        "matriculados": 13,
        "graduados": 9,
    }
    obtenido = {}
    for r in descargables:
        obtenido[r.grupo] = obtenido.get(r.grupo, 0) + 1
    assert obtenido == esperado


def test_extensiones_xlsb(recursos):
    xlsb = [r for r in recursos if r.extension == "xlsb"]
    assert len(xlsb) == 7


# --- Normalización de títulos -------------------------------------------


def test_normaliza_dobles_espacios_y_tildes():
    assert normalizar_titulo("Estudiantes  Admitidos 2023") == "estudiantes admitidos 2023"
    assert normalizar_titulo("Métadatos  Básicos") == "metadatos basicos"


# --- Clasificación de grupo, orden de especificidad ----------------------


def test_primer_curso_no_cae_en_matriculados():
    titulo = normalizar_titulo("Estudiantes Matriculados en primer curso 2021")
    assert detectar_grupo(titulo) == "matriculados_primer_curso"


def test_matriculados_simple():
    titulo = normalizar_titulo("Estudiantes Matriculados 2021")
    assert detectar_grupo(titulo) == "matriculados"


def test_metadatos_tiene_prioridad():
    titulo = normalizar_titulo("Metadatos bases consolidadas 2023")
    assert detectar_grupo(titulo) == "metadatos"


@pytest.mark.parametrize(
    "titulo,grupo_esperado",
    [
        ("Ir a Estudiantes  Admitidos 2023", "admitidos"),
        ("Ir a Estudiantes admitidos 2018", "admitidos"),
        ("Ir a Estudiantes inscritos hasta 2013", "inscritos"),
        ("Ir a Estudiantes graduados 2001 a 2017", "graduados"),
        ("Ir a Docentes 2020", "docentes"),
        ("Ir a Administrativos hasta 2013", "administrativos"),
    ],
)
def test_clasificacion_de_titulos_sucios(titulo, grupo_esperado):
    assert detectar_grupo(normalizar_titulo(titulo)) == grupo_esperado


def test_todos_los_titulos_del_catalogo_real_clasifican(recursos):
    """Ningún título del HTML real queda sin grupo detectado (regresión)."""
    for r in recursos:
        assert r.grupo is not None, f"sin grupo: {r.titulo_crudo!r}"


# --- Año e histórico -------------------------------------------------------


def test_anio_hasta_2013():
    anio, historico = detectar_anio(normalizar_titulo("Ir a Docentes hasta 2013"))
    assert anio == 2013
    assert historico is True


def test_anio_rango_graduados():
    anio, historico = detectar_anio(normalizar_titulo("Ir a Estudiantes graduados 2001 a 2017"))
    assert anio == 2017
    assert historico is True


def test_anio_normal():
    anio, historico = detectar_anio(normalizar_titulo("Ir a Docentes 2020"))
    assert anio == 2020
    assert historico is False


# --- Duplicado Admitidos 2023 ----------------------------------------------


def test_duplicado_admitidos_2023_resuelve_a_425153(recursos):
    admitidos_2023 = [r for r in recursos if r.grupo == "admitidos" and r.anio == 2023]
    assert {r.articulo_id for r in admitidos_2023} == {421540, 425153}

    ganador = next(r for r in admitidos_2023 if r.articulo_id == 425153)
    perdedor = next(r for r in admitidos_2023 if r.articulo_id == 421540)

    assert ganador.superseded_by is None
    assert perdedor.superseded_by == 425153


# --- Nombre de archivo y carpeta -------------------------------------------


def test_nombre_archivo_normal(recursos):
    r = next(r for r in recursos if r.grupo == "docentes" and r.anio == 2020 and not r.es_historico)
    assert r.nombre_archivo == "docentes_2020.xlsx"
    assert r.carpeta == CARPETAS["docentes"]
    assert r.carpeta == "02_Docentes"


def test_nombre_archivo_historico(recursos):
    r = next(r for r in recursos if r.grupo == "matriculados" and r.es_historico)
    assert r.nombre_archivo == "estudiantes_matriculados_hasta_2013.xlsb"
    assert r.carpeta == "06_Estudiantes_Matriculados"


def test_nombre_archivo_graduados_historico_rango(recursos):
    r = next(r for r in recursos if r.grupo == "graduados" and r.es_historico)
    assert r.nombre_archivo == "estudiantes_graduados_2001_2017.xlsb"
    assert r.carpeta == "07_Estudiantes_Graduados"


def test_carpeta_administrativos_es_literal_con_typo():
    assert CARPETAS["administrativos"] == "01_Adminitrativos"
