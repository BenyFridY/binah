"""Configuração da aplicação via ambiente (§18: pydantic-settings, segredos fora do repo)."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_RAIZ = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Variáveis de ambiente da aplicação. Todo campo novo entra também no `.env.example`."""

    model_config = SettingsConfigDict(
        env_file=_RAIZ / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str
