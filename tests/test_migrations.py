"""Máquina de migração: só via Alembic, nunca DDL manual (§18)."""

from pathlib import Path

import pytest
import sqlalchemy as sa

RAIZ = Path(__file__).resolve().parent.parent


@pytest.mark.integration
def test_alembic_upgrade_head_cria_alembic_version(url_banco_teste: sa.URL) -> None:
    """`alembic upgrade head` roda contra o Postgres de teste e registra a versão."""
    from alembic.config import Config

    from alembic import command

    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    command.upgrade(cfg, "head")

    engine = sa.create_engine(url_banco_teste)
    with engine.connect() as conn:
        versao = conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
    assert versao
