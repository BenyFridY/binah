"""Fixtures compartilhadas — universo real (Etapa 1), amostras IPE e banco migrado (2-3)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa

from ingestion.ipe import LinhaIpe, parse_ipe
from ingestion.universo import (
    EmpresaB3,
    EmpresaUniverso,
    mesclar_fca,
    montar_universo,
    parse_cadastro,
    parse_carteira,
    parse_fca_valor_mobiliario,
)

RAIZ = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"


def _sem_busca(radical: str) -> list[EmpresaB3]:
    return []


@pytest.fixture
def universo_amostra() -> list[EmpresaUniverso]:
    """Petrobras (PETR4) e Bradesco (BBDC3+BBDC4) montadas das fixtures reais."""
    carteira = [
        p
        for p in parse_carteira((FIXTURES / "carteira_ibrx.json").read_bytes())
        if p.ticker in {"PETR4", "BBDC3", "BBDC4"}
    ]
    fca = mesclar_fca(
        [
            parse_fca_valor_mobiliario(
                (FIXTURES / "fca_valor_mobiliario_2026_amostra.csv").read_bytes()
            )
        ]
    )
    cadastro = parse_cadastro((FIXTURES / "cad_cia_aberta_amostra.csv").read_bytes())
    return montar_universo(carteira, fca, cadastro, _sem_busca)


@pytest.fixture
def amostras_ipe() -> list[LinhaIpe]:
    """Amostras reais de 2026 + 2025 + 2023 (multi-ano, com o par de protocolo colidido)."""
    linhas: list[LinhaIpe] = []
    for nome in (
        "ipe_cia_aberta_2026_amostra.csv",
        "ipe_cia_aberta_2025_amostra.csv",
        "ipe_cia_aberta_2023_amostra.csv",
    ):
        linhas.extend(parse_ipe((FIXTURES / nome).read_bytes()))
    return linhas


@pytest.fixture
def banco(universo_amostra: list[EmpresaUniverso]) -> Iterator[sa.Engine]:
    """Postgres local migrado até head, zerado e com Petrobras+Bradesco carregadas."""
    from alembic.config import Config

    from alembic import command
    from core.config import Settings
    from ingestion.carga_universo import carregar_universo

    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    command.upgrade(cfg, "head")

    engine = sa.create_engine(Settings().database_url)
    with engine.begin() as conn:
        tabelas = "documents, company_aliases, companies, pipeline_runs"
        if sa.inspect(conn).has_table("dlq"):  # nasce na migração da Etapa 3
            tabelas += ", dlq"
        conn.execute(sa.text(f"TRUNCATE {tabelas} RESTART IDENTITY"))
    carregar_universo(engine, universo_amostra)
    yield engine
    engine.dispose()
