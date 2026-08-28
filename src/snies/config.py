"""Configuración del pipeline, leída desde variables de entorno / .env."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Neon Postgres (sin uso en Fase 1, se validan solo si se usan) ---
    database_url: str | None = Field(default=None, alias="DATABASE_URL")
    database_url_direct: str | None = Field(default=None, alias="DATABASE_URL_DIRECT")

    # --- Pipeline ---
    snies_url: str = Field(
        default="https://snies.mineducacion.gov.co/portal/ESTADISTICAS/Bases-consolidadas/",
        alias="SNIES_URL",
    )
    data_dir: Path = Field(default=Path("./data"), alias="SNIES_DATA_DIR")
    descargas_dir: Path = Field(
        default=Path("./Bases_consolidadas"), alias="SNIES_DESCARGAS_DIR"
    )
    max_concurrencia: int = Field(default=3, alias="SNIES_MAX_CONCURRENCIA")
    timeout_segundos: int = Field(default=300, alias="SNIES_TIMEOUT_SEGUNDOS")
    user_agent: str = Field(default="snies-pipeline/1.0", alias="SNIES_USER_AGENT")

    # Filtros opcionales: cadenas separadas por coma, vacío = todos
    anios: str = Field(default="", alias="SNIES_ANIOS")
    grupos: str = Field(default="", alias="SNIES_GRUPOS")
    filtro_codigo_ies: str = Field(default="", alias="SNIES_FILTRO_CODIGO_IES")

    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @property
    def anios_lista(self) -> list[int]:
        return [int(a) for a in self.anios.split(",") if a.strip()]

    @property
    def grupos_lista(self) -> list[str]:
        return [g.strip() for g in self.grupos.split(",") if g.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
