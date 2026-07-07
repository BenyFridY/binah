"""Etapa 1 — migração e carga idempotente do universo no Postgres local (integração)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa

from ingestion.carga_universo import JOB_CARGA_UNIVERSO, carregar_universo, executar_carga
from ingestion.universo import (
    EmpresaB3,
    EmpresaUniverso,
    TickersNaoMapeadosError,
    mesclar_fca,
    montar_universo,
    parse_busca_b3,
    parse_cadastro,
    parse_carteira,
    parse_fca_valor_mobiliario,
)

pytestmark = pytest.mark.integration

RAIZ = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"


def _universo_das_amostras() -> list[EmpresaUniverso]:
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

    def _busca(radical: str) -> list[EmpresaB3]:
        arquivo = FIXTURES / f"b3_busca_{radical.lower()}.json"
        return parse_busca_b3(arquivo.read_bytes()) if arquivo.exists() else []

    return montar_universo(carteira, fca, cadastro, _busca)


@pytest.fixture
def banco() -> Iterator[sa.Engine]:
    """Postgres local migrado até head, com as tabelas do universo zeradas."""
    from alembic.config import Config

    from alembic import command
    from core.config import Settings

    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    command.upgrade(cfg, "head")

    engine = sa.create_engine(Settings().database_url)
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE company_aliases, companies, pipeline_runs RESTART IDENTITY"))
    yield engine
    engine.dispose()


def _contagens(engine: sa.Engine) -> tuple[int, int]:
    with engine.connect() as conn:
        empresas = conn.execute(sa.text("SELECT count(*) FROM companies")).scalar_one()
        aliases = conn.execute(sa.text("SELECT count(*) FROM company_aliases")).scalar_one()
    return int(empresas), int(aliases)


def test_migracao_cria_tabelas_do_universo(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    assert {"companies", "company_aliases", "pipeline_runs"} <= set(inspector.get_table_names())
    unicas_companies = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("companies")
    }
    assert ("codigo_cvm",) in unicas_companies
    unicas_aliases = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("company_aliases")
    }
    assert ("company_id", "tipo", "valor") in unicas_aliases


def test_carga_upsert_idempotente(banco: sa.Engine) -> None:
    universo = _universo_das_amostras()
    assert len(universo) == 2  # PETR4 + BBDC3/BBDC4 → Petrobras e Bradesco

    primeira = carregar_universo(banco, universo)
    segunda = carregar_universo(banco, universo)
    assert primeira == segunda == (2, 6)  # 2+2 tickers + 2 razões sociais
    assert _contagens(banco) == (2, 6)  # re-rodar nunca duplica (§15.11)


def test_carga_atualiza_empresa_existente(banco: sa.Engine) -> None:
    universo = _universo_das_amostras()
    carregar_universo(banco, universo)

    alterado = [
        e.model_copy(update={"situacao": "SUSPENSO(A) - DECISÃO ADM"})
        if e.codigo_cvm == 9512
        else e
        for e in universo
    ]
    carregar_universo(banco, alterado)

    with banco.connect() as conn:
        situacao = conn.execute(
            sa.text("SELECT situacao FROM companies WHERE codigo_cvm = 9512")
        ).scalar_one()
    assert situacao == "SUSPENSO(A) - DECISÃO ADM"
    assert _contagens(banco) == (2, 6)


def test_carga_registra_pipeline_run_de_sucesso(banco: sa.Engine) -> None:
    universo = _universo_das_amostras()
    executar_carga(banco, lambda: universo)

    with banco.connect() as conn:
        linha = conn.execute(
            sa.text("SELECT job, status, docs_processados, terminado FROM pipeline_runs")
        ).one()
    assert linha.job == JOB_CARGA_UNIVERSO
    assert linha.status == "sucesso"
    assert linha.docs_processados == 2
    assert linha.terminado is not None


def test_carga_com_falha_registra_e_propaga(banco: sa.Engine) -> None:
    def _montagem_quebrada() -> list[EmpresaUniverso]:
        raise TickersNaoMapeadosError(["VALE3"])

    with pytest.raises(TickersNaoMapeadosError):
        executar_carga(banco, _montagem_quebrada)

    with banco.connect() as conn:
        linha = conn.execute(sa.text("SELECT status, erros FROM pipeline_runs")).one()
    assert linha.status == "falha"
    assert "VALE3" in str(linha.erros)
