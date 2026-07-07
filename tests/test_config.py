"""Config por ambiente via pydantic-settings; segredos fora do repo (§18)."""

from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent


def test_settings_le_database_url_do_ambiente(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.config import Settings

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h:5432/db")
    settings = Settings()
    assert settings.database_url == "postgresql+psycopg://u:p@h:5432/db"


def test_env_example_cobre_todos_os_campos() -> None:
    """Todo campo do Settings precisa estar documentado no .env.example."""
    from core.config import Settings

    exemplo = RAIZ / ".env.example"
    assert exemplo.exists(), ".env.example precisa existir na raiz do repo"

    chaves = {
        linha.split("=", 1)[0].strip()
        for linha in exemplo.read_text(encoding="utf-8").splitlines()
        if linha.strip() and not linha.strip().startswith("#") and "=" in linha
    }
    campos = {nome.upper() for nome in Settings.model_fields}
    faltando = campos - chaves
    assert not faltando, f".env.example desatualizado — faltam: {sorted(faltando)}"
