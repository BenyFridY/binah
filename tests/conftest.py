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


def _criar_banco_se_preciso(url_admin: sa.URL, nome: str) -> None:
    engine = sa.create_engine(url_admin, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            existe = conn.execute(
                sa.text("SELECT 1 FROM pg_database WHERE datname = :nome"), {"nome": nome}
            ).scalar()
            if not existe:
                conn.execute(sa.text(f'CREATE DATABASE "{nome}"'))
    finally:
        engine.dispose()


@pytest.fixture
def url_banco_teste(monkeypatch: pytest.MonkeyPatch) -> sa.URL:
    """Aponta o teste para o banco `<nome>_test` (criado se preciso) — NUNCA o real.

    A suíte trunca tabelas e grava progresso de pipeline (status/raw_path/sha256),
    e a carga — corretamente — nunca reseta progresso; contra o banco real isso
    deixava documentos 'baixados' órfãos (visto em 2026-07-07). DATABASE_URL do
    ambiente tem prioridade sobre o .env, então alembic/env.py e qualquer
    Settings() dentro do teste passam a enxergar o banco de teste.
    """
    from core.config import Settings

    url_real = sa.engine.make_url(Settings().database_url)
    url_teste = url_real.set(database=f"{url_real.database}_test")
    _criar_banco_se_preciso(url_real, str(url_teste.database))
    monkeypatch.setenv("DATABASE_URL", url_teste.render_as_string(hide_password=False))
    return url_teste


@pytest.fixture
def banco(universo_amostra: list[EmpresaUniverso], url_banco_teste: sa.URL) -> Iterator[sa.Engine]:
    """Banco de teste migrado até head, zerado e com Petrobras+Bradesco carregadas."""
    from alembic.config import Config

    from alembic import command
    from ingestion.carga_universo import carregar_universo

    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    command.upgrade(cfg, "head")

    engine = sa.create_engine(url_banco_teste)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "TRUNCATE debenture_quotes, lending_positions, insider_moves, prices, audit_log, "
                "portfolio_positions, "
                "portfolios, users, orgs, "
                "alerts, fre_fator_casamentos, fre_par_diff, fre_fatores, fre_docs, "
                "tone_drifts, promise_targets, promise_status, promises, red_flags, "
                "corporate_events, speaker_aliases, "
                "tone_scores, extractions, transcripts, media_assets, "
                "document_texts, documents, financials, financials_derived, "
                "company_aliases, companies, pipeline_runs, dlq RESTART IDENTITY"
            )
        )
    carregar_universo(engine, universo_amostra)
    yield engine
    engine.dispose()
