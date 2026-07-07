"""Etapa 2 — migração de documents e carga IPE idempotente no Postgres local (integração)."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from core.config import CATEGORIAS_IPE_PADRAO
from ingestion.carga_ipe import JOB_CARGA_IPE, executar_carga
from ingestion.carga_universo import carregar_universo
from ingestion.ipe import LinhaIpe, parse_ipe
from ingestion.universo import EmpresaUniverso

pytestmark = pytest.mark.integration

RAIZ = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"

FR_PETROBRAS = 1470713
BOLETIM_V1 = 1490423
BOLETIM_V3 = 1492968
BOLETIM_V4 = 1494069
PROTOCOLO_COLIDIDO = "009512IPE290320230104501412-42"


def _amostras() -> list[LinhaIpe]:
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

    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    command.upgrade(cfg, "head")

    engine = sa.create_engine(Settings().database_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "TRUNCATE documents, company_aliases, companies, pipeline_runs RESTART IDENTITY"
            )
        )
    carregar_universo(engine, universo_amostra)
    yield engine
    engine.dispose()


def _substituicoes(engine: sa.Engine) -> dict[int, int | None]:
    with engine.connect() as conn:
        linhas = conn.execute(
            sa.text("SELECT protocolo_enet, substituido_por_id FROM documents")
        ).all()
    return {linha.protocolo_enet: linha.substituido_por_id for linha in linhas}


def test_migracao_cria_documents(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    assert "documents" in inspector.get_table_names()
    unicas = {tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("documents")}
    assert ("protocolo_enet",) in unicas  # a identidade real (numProtocolo do link)
    assert ("protocolo_cvm",) not in unicas  # protocolo da CVM colide — é metadado, não chave
    referidas = {fk["referred_table"] for fk in inspector.get_foreign_keys("documents")}
    assert referidas == {"companies", "documents"}  # FK p/ empresa + self-FK de substituição


def test_carga_ipe_upsert_idempotente(banco: sa.Engine) -> None:
    amostras = _amostras()
    primeira = executar_carga(banco, lambda: amostras, CATEGORIAS_IPE_PADRAO)
    segunda = executar_carga(banco, lambda: amostras, CATEGORIAS_IPE_PADRAO)
    assert primeira.documentos == segunda.documentos == 14  # 9 de 2026 + 3 de 2025 + 2 de 2023
    assert primeira.vinculos == segunda.vinculos == 4  # boletim v1→v3→v4 + proposta v1→v2→v3

    with banco.connect() as conn:
        total = conn.execute(sa.text("SELECT count(*) FROM documents")).scalar_one()
        entrega = conn.execute(
            sa.text("SELECT data_entrega FROM documents WHERE protocolo_enet = :e"),
            {"e": FR_PETROBRAS},
        ).scalar_one()
    assert total == 14  # re-rodar nunca duplica (§15.11 corrigido: chave = protocolo_enet)
    assert entrega == datetime(2026, 1, 28, 3, 0, tzinfo=UTC)  # meia-noite America/Sao_Paulo


def test_carga_ipe_protocolo_colidido_grava_os_dois_documentos(banco: sa.Engine) -> None:
    # Par real de 2023: dois comunicados distintos da Petrobras com o mesmo
    # Protocolo_Entrega — ambos precisam existir no banco (nunca drop silencioso)
    executar_carga(banco, _amostras, CATEGORIAS_IPE_PADRAO)
    with banco.connect() as conn:
        linhas = conn.execute(
            sa.text(
                "SELECT protocolo_enet, assunto FROM documents WHERE protocolo_cvm = :p"
            ),
            {"p": PROTOCOLO_COLIDIDO},
        ).all()
    assert {linha.protocolo_enet for linha in linhas} == {1079828, 1079833}
    assert {linha.assunto for linha in linhas} == {
        "Caderno do Clima 2022",
        "Petrobras sobre Caderno do Clima",
    }


def test_carga_ipe_preserva_status_e_colunas_de_download(banco: sa.Engine) -> None:
    amostras = _amostras()
    executar_carga(banco, lambda: amostras, CATEGORIAS_IPE_PADRAO)
    with banco.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE documents SET status = 'baixado', raw_path = 'raw/petro.pdf', "
                "sha256 = 'abc123' WHERE protocolo_enet = :e"
            ),
            {"e": FR_PETROBRAS},
        )

    # A CVM regenera o arquivo semanalmente — metadados podem mudar para o mesmo documento
    alteradas = [
        linha.model_copy(update={"assunto": "Assunto corrigido pela CVM"})
        if linha.protocolo_enet == FR_PETROBRAS
        else linha
        for linha in amostras
    ]
    executar_carga(banco, lambda: alteradas, CATEGORIAS_IPE_PADRAO)

    with banco.connect() as conn:
        linha = conn.execute(
            sa.text(
                "SELECT status, raw_path, sha256, assunto FROM documents WHERE protocolo_enet = :e"
            ),
            {"e": FR_PETROBRAS},
        ).one()
    assert linha.status == "baixado"  # progresso do pipeline nunca é resetado pela carga
    assert linha.raw_path == "raw/petro.pdf"
    assert linha.sha256 == "abc123"
    assert linha.assunto == "Assunto corrigido pela CVM"  # metadado da CVM atualiza


def test_carga_ipe_vincula_e_revincula_versoes(banco: sa.Engine) -> None:
    amostras = _amostras()
    executar_carga(banco, lambda: amostras, CATEGORIAS_IPE_PADRAO)

    with banco.connect() as conn:
        ids: dict[int, int] = {
            linha.protocolo_enet: linha.id
            for linha in conn.execute(sa.text("SELECT protocolo_enet, id FROM documents")).all()
        }
    substituicoes = _substituicoes(banco)
    assert substituicoes[BOLETIM_V1] == ids[BOLETIM_V3]  # cadeia real com lacuna (v2 sumiu)
    assert substituicoes[BOLETIM_V3] == ids[BOLETIM_V4]
    assert substituicoes[BOLETIM_V4] is None  # última versão vigente

    # Chega um segundo boletim v3 com outra identidade → grupo vira ambíguo →
    # os vínculos antigos são desfeitos (nunca manter vínculo possivelmente errado)
    boletim_v3 = next(linha for linha in amostras if linha.protocolo_enet == BOLETIM_V3)
    conflito = boletim_v3.model_copy(update={"protocolo_enet": 9999999})
    resultado = executar_carga(banco, lambda: [*amostras, conflito], CATEGORIAS_IPE_PADRAO)
    assert resultado.grupos_ambiguos == 1

    substituicoes = _substituicoes(banco)
    assert substituicoes[BOLETIM_V1] is None
    assert substituicoes[BOLETIM_V3] is None
    assert substituicoes[BOLETIM_V4] is None

    with banco.connect() as conn:
        erros = conn.execute(
            sa.text("SELECT erros FROM pipeline_runs ORDER BY id DESC LIMIT 1")
        ).scalar_one()
    assert erros == {"grupos_versao_ambiguos": 1}  # anomalia visível no registro do job


def test_carga_ipe_registra_pipeline_run(banco: sa.Engine) -> None:
    resultado = executar_carga(banco, _amostras, CATEGORIAS_IPE_PADRAO)
    assert resultado.documentos == 14

    with banco.connect() as conn:
        linha = conn.execute(
            sa.text("SELECT job, status, docs_processados, terminado, erros FROM pipeline_runs")
        ).one()
    assert linha.job == JOB_CARGA_IPE
    assert linha.status == "sucesso"
    assert linha.docs_processados == 14
    assert linha.terminado is not None
    assert linha.erros is None  # sem anomalia: nada de lixo no registro
