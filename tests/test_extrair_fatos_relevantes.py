"""Etapa 6 (integração) — job de extração de FR: extractions, dupla passada, DLQ.

O corpus de teste reusa os documentos reais da amostra IPE (fixture `banco` +
carga da Etapa 2). As chamadas ao LLM entram como dublê com payloads REAIS
gravados da API (fixtures da Fase 0) — a chamada de verdade é coberta pelo
teste gated (`TESTES_LLM=1`) em test_extraction.py.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa

from core.config import CATEGORIAS_IPE_PADRAO
from extraction.extrair_fatos_relevantes import JOB_EXTRAIR_FR, executar_extracao
from extraction.fato_relevante import RespostaComUso, versao_pipeline
from extraction.schemas import Materialidade, NivelMaterialidade, RespostaFR, TipoEventoFR
from ingestion.carga_ipe import executar_carga
from ingestion.ipe import LinhaIpe
from parsing.pdf import parsear_pymupdf
from parsing.textos import texto_vigente

FIXTURES = Path(__file__).parent / "fixtures"
MODELO_DUBLE = "claude-sonnet-5"


def _documento_qualquer(engine: sa.Engine) -> int:
    with engine.connect() as conn:
        return int(conn.execute(sa.text("SELECT id FROM documents LIMIT 1")).scalar_one())


def _gravar_texto(
    engine: sa.Engine, document_id: int, parser: str, parser_versao: str, texto: str
) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO document_texts "
                "(document_id, parser, parser_versao, texto, paginas, metricas, criado_em) "
                "VALUES (:d, :p, :v, :t, :pg, '{}', :agora)"
            ),
            {
                "d": document_id,
                "p": parser,
                "v": parser_versao,
                "t": texto,
                "pg": f'[{{"pagina": 1, "inicio": 0, "fim": {len(texto)}}}]',
                "agora": datetime.now(UTC),
            },
        )


@pytest.mark.integration
def test_migracao_cria_extractions(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    assert "extractions" in inspector.get_table_names()
    colunas = {c["name"] for c in inspector.get_columns("extractions")}
    assert {
        "document_id",
        "schema_type",
        "schema_versao",
        "versao_pipeline",
        "passada",
        "payload",
        "divergencia",
        "revisado_por",
        "criado_em",
    } <= colunas
    unicas = {tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("extractions")}
    # reprocessar com prompt/modelo novo CONVIVE com o antigo — nada é deletado (§7.4/§18)
    assert (
        "document_id",
        "schema_type",
        "schema_versao",
        "versao_pipeline",
        "passada",
    ) in unicas
    fks = {fk["referred_table"] for fk in inspector.get_foreign_keys("extractions")}
    assert fks == {"documents"}


@pytest.mark.integration
def test_texto_vigente_prefere_docling_na_maior_versao(
    banco: sa.Engine, amostras_ipe: list[LinhaIpe]
) -> None:
    """Precedência definida na Etapa 5: docling > pymupdf4llm, na maior parser_versao."""
    executar_carga(banco, lambda: amostras_ipe, CATEGORIAS_IPE_PADRAO)
    doc = _documento_qualquer(banco)
    _gravar_texto(banco, doc, "pymupdf4llm", "1.28.0", "clássico antigo")
    _gravar_texto(banco, doc, "pymupdf4llm", "1.29.0", "clássico novo")
    _gravar_texto(banco, doc, "docling", "2.110.0", "docling antigo")
    _gravar_texto(banco, doc, "docling", "2.111.0", "docling novo")

    with banco.connect() as conn:
        vigente = texto_vigente(conn, doc)
    assert vigente is not None
    assert (vigente.parser, vigente.parser_versao) == ("docling", "2.111.0")
    assert vigente.texto == "docling novo"
    assert vigente.paginas[0]["fim"] == len("docling novo")


@pytest.mark.integration
def test_texto_vigente_sem_docling_usa_classico_mais_novo(
    banco: sa.Engine, amostras_ipe: list[LinhaIpe]
) -> None:
    executar_carga(banco, lambda: amostras_ipe, CATEGORIAS_IPE_PADRAO)
    doc = _documento_qualquer(banco)
    _gravar_texto(banco, doc, "pymupdf4llm", "1.28.0", "clássico antigo")
    _gravar_texto(banco, doc, "pymupdf4llm", "1.29.0", "clássico novo")

    with banco.connect() as conn:
        vigente = texto_vigente(conn, doc)
    assert vigente is not None
    assert (vigente.parser, vigente.texto) == ("pymupdf4llm", "clássico novo")

    # documento sem texto nenhum → None (não é erro)
    with banco.connect() as conn:
        assert texto_vigente(conn, -1) is None


# --- job de extração (dupla passada, DLQ, idempotência) -----------------------------


@pytest.fixture(scope="module")
def texto_fr_real() -> tuple[str, list[dict[str, int]]]:
    """FR real da COPASA parseado pela Etapa 5 — texto e offsets de verdade."""
    resultado = parsear_pymupdf(FIXTURES / "fr_copasa_1453700.pdf")
    return resultado.texto, resultado.paginas


@dataclass(frozen=True)
class CorpusFR:
    engine: sa.Engine
    frs: list[int]  # protocolos categoria='Fato Relevante', parseados com texto real
    nao_fr: int  # protocolo de outra categoria, também parseado (não pode ser selecionado)
    texto: str
    paginas: list[dict[str, int]]


def _promover_a_parseado(
    engine: sa.Engine, doc_id: int, texto: str, paginas: list[dict[str, int]]
) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE documents SET status = 'parseado' WHERE id = :id"), {"id": doc_id}
        )
        conn.execute(
            sa.text(
                "INSERT INTO document_texts "
                "(document_id, parser, parser_versao, texto, paginas, metricas, criado_em) "
                "VALUES (:d, 'pymupdf4llm', '1.28.0', :t, :pg, '{}', :agora)"
            ),
            {"d": doc_id, "t": texto, "pg": json.dumps(paginas), "agora": datetime.now(UTC)},
        )


@pytest.fixture
def corpus_fr(
    banco: sa.Engine,
    amostras_ipe: list[LinhaIpe],
    texto_fr_real: tuple[str, list[dict[str, int]]],
) -> CorpusFR:
    executar_carga(banco, lambda: amostras_ipe, CATEGORIAS_IPE_PADRAO)
    texto, paginas = texto_fr_real
    with banco.connect() as conn:
        frs = conn.execute(
            sa.text(
                "SELECT id, protocolo_enet FROM documents "
                "WHERE categoria = 'Fato Relevante' ORDER BY protocolo_enet"
            )
        ).all()
        outro = conn.execute(
            sa.text(
                "SELECT id, protocolo_enet FROM documents "
                "WHERE categoria <> 'Fato Relevante' ORDER BY protocolo_enet LIMIT 1"
            )
        ).one()
    assert len(frs) >= 2  # a amostra IPE real tem FRs da Petrobras
    for doc in [*frs, outro]:
        _promover_a_parseado(banco, doc.id, texto, paginas)
    return CorpusFR(
        engine=banco,
        frs=[int(d.protocolo_enet) for d in frs],
        nao_fr=int(outro.protocolo_enet),
        texto=texto,
        paginas=paginas,
    )


def _fabrica_duble(
    texto: str,
    paginas: list[dict[str, int]],
    *,
    divergente: int | None = None,
    quebrado: int | None = None,
) -> Callable[[int, str], Callable[[], RespostaComUso]]:
    """Dublê da API: cita um trecho REAL do texto; opcionalmente diverge ou quebra.

    `divergente`: a 2ª passada desse protocolo devolve materialidade diferente.
    `quebrado`: esse protocolo sempre cita texto inexistente (falha as 2 tentativas).
    """
    citacao = texto[paginas[0]["inicio"] : paginas[0]["inicio"] + 80].strip()
    chamadas: dict[int, int] = {}

    def fabrica(protocolo: int, texto_doc: str) -> Callable[[], RespostaComUso]:
        def chamar() -> RespostaComUso:
            chamadas[protocolo] = chamadas.get(protocolo, 0) + 1
            trecho = "citação que não existe no documento" if protocolo == quebrado else citacao
            nivel = (
                NivelMaterialidade.MEDIA
                if protocolo == divergente and chamadas[protocolo] > 1
                else NivelMaterialidade.ALTA
            )
            resposta = RespostaFR(
                tipo_evento=TipoEventoFR.OUTRO,
                resumo="Resumo do evento.",
                materialidade=Materialidade(nivel=nivel, justificativa="justificativa"),
                entidades=["COPASA"],
                trecho_chave=trecho,
            )
            return RespostaComUso(resposta=resposta, tokens_entrada=1000, tokens_saida=200)

        return chamar

    return fabrica


def _extracoes(
    engine: sa.Engine, protocolo: int
) -> list[sa.Row[tuple[int, str, bool, dict[str, object]]]]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                sa.text(
                    "SELECT e.passada, e.versao_pipeline, e.divergencia, e.payload "
                    "FROM extractions e JOIN documents d ON d.id = e.document_id "
                    "WHERE d.protocolo_enet = :p ORDER BY e.versao_pipeline, e.passada"
                ),
                {"p": protocolo},
            ).all()
        )


def _status(engine: sa.Engine, protocolo: int) -> str:
    with engine.connect() as conn:
        return str(
            conn.execute(
                sa.text("SELECT status FROM documents WHERE protocolo_enet = :p"),
                {"p": protocolo},
            ).scalar_one()
        )


@pytest.mark.integration
def test_job_extrai_fr_dupla_passada(corpus_fr: CorpusFR) -> None:
    divergente = corpus_fr.frs[0]
    resultado = executar_extracao(
        corpus_fr.engine,
        modelo=MODELO_DUBLE,
        fabrica_chamador=_fabrica_duble(corpus_fr.texto, corpus_fr.paginas, divergente=divergente),
    )
    n = len(corpus_fr.frs)
    assert resultado.extraidos == n
    assert resultado.divergencias == 1
    assert resultado.falhas == 0
    # 2 chamadas/doc x 1000 in + 200 out, preço Sonnet 5 ($3/$15 por MTok)
    assert resultado.custo_usd == Decimal("0.012") * n

    for protocolo in corpus_fr.frs:
        linhas = _extracoes(corpus_fr.engine, protocolo)
        assert [linha.passada for linha in linhas] == [1, 2]  # dupla passada (§6.5)
        assert {linha.versao_pipeline for linha in linhas} == {versao_pipeline(MODELO_DUBLE)}
        esperado = protocolo == divergente
        assert [linha.divergencia for linha in linhas] == [esperado, esperado]
        payload = linhas[0].payload
        assert payload["tipo_evento"] == "outro"
        # citação verificada: página derivada dos offsets pelo código (§14)
        assert payload["trecho_chave"]["pagina"] == corpus_fr.paginas[0]["pagina"]
        assert payload["trecho_chave"]["texto"] in corpus_fr.texto
        assert _status(corpus_fr.engine, protocolo) == "extraido"

    with corpus_fr.engine.connect() as conn:
        execucao = conn.execute(
            sa.text(
                "SELECT status, docs_processados, custo_llm FROM pipeline_runs "
                "WHERE job = :job ORDER BY id DESC LIMIT 1"
            ),
            {"job": JOB_EXTRAIR_FR},
        ).one()
    assert execucao.status == "sucesso"
    assert execucao.docs_processados == n
    assert execucao.custo_llm == Decimal("0.012") * n


@pytest.mark.integration
def test_job_idempotente(corpus_fr: CorpusFR) -> None:
    fabrica = _fabrica_duble(corpus_fr.texto, corpus_fr.paginas)
    primeiro = executar_extracao(corpus_fr.engine, modelo=MODELO_DUBLE, fabrica_chamador=fabrica)
    segundo = executar_extracao(corpus_fr.engine, modelo=MODELO_DUBLE, fabrica_chamador=fabrica)
    assert primeiro.extraidos == len(corpus_fr.frs)
    assert segundo.extraidos == 0  # todo mundo já tem extração na versão vigente
    with corpus_fr.engine.connect() as conn:
        total = conn.execute(sa.text("SELECT count(*) FROM extractions")).scalar_one()
    assert total == 2 * len(corpus_fr.frs)


@pytest.mark.integration
def test_falha_persistente_vira_carta_e_nao_derruba_lote(corpus_fr: CorpusFR) -> None:
    quebrado = corpus_fr.frs[0]
    resultado = executar_extracao(
        corpus_fr.engine,
        modelo=MODELO_DUBLE,
        fabrica_chamador=_fabrica_duble(corpus_fr.texto, corpus_fr.paginas, quebrado=quebrado),
    )
    assert resultado.falhas == 1
    assert resultado.extraidos == len(corpus_fr.frs) - 1  # o lote não caiu
    assert _status(corpus_fr.engine, quebrado) == "parseado"  # status intocado
    with corpus_fr.engine.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT erro, resolvido_em FROM dlq WHERE job = :job AND referencia = :ref"),
            {"job": JOB_EXTRAIR_FR, "ref": str(quebrado)},
        ).one()
    assert "citação" in carta.erro
    assert carta.resolvido_em is None

    # carta aberta exclui o doc dos pendentes — retry é decisão explícita
    fabrica_boa = _fabrica_duble(corpus_fr.texto, corpus_fr.paginas)
    de_novo = executar_extracao(corpus_fr.engine, modelo=MODELO_DUBLE, fabrica_chamador=fabrica_boa)
    assert de_novo.extraidos == 0

    reprocesso = executar_extracao(
        corpus_fr.engine,
        modelo=MODELO_DUBLE,
        reprocessar_falhas=True,
        fabrica_chamador=fabrica_boa,
    )
    assert reprocesso.extraidos == 1
    assert _status(corpus_fr.engine, quebrado) == "extraido"
    with corpus_fr.engine.connect() as conn:
        resolvida = conn.execute(
            sa.text("SELECT resolvido_em FROM dlq WHERE job = :job AND referencia = :ref"),
            {"job": JOB_EXTRAIR_FR, "ref": str(quebrado)},
        ).scalar_one()
    assert resolvida is not None  # sucesso resolve a carta; nada é deletado


@pytest.mark.integration
def test_reprocessamento_com_versao_nova_convive(corpus_fr: CorpusFR) -> None:
    fabrica = _fabrica_duble(corpus_fr.texto, corpus_fr.paginas)
    executar_extracao(corpus_fr.engine, modelo=MODELO_DUBLE, fabrica_chamador=fabrica)
    experimento = executar_extracao(
        corpus_fr.engine, modelo="modelo-experimental", fabrica_chamador=fabrica
    )
    assert experimento.extraidos == len(corpus_fr.frs)  # versão nova re-pendencia tudo
    assert experimento.custo_usd == Decimal("0")  # modelo sem preço tabelado: custo não inventado

    linhas = _extracoes(corpus_fr.engine, corpus_fr.frs[0])
    versoes = [linha.versao_pipeline for linha in linhas]
    assert versoes == sorted(versoes)
    assert len(linhas) == 4  # 2 versões x 2 passadas — as antigas FICAM (§7.4)


@pytest.mark.integration
def test_outra_categoria_nao_e_selecionada(corpus_fr: CorpusFR) -> None:
    executar_extracao(
        corpus_fr.engine,
        modelo=MODELO_DUBLE,
        fabrica_chamador=_fabrica_duble(corpus_fr.texto, corpus_fr.paginas),
    )
    assert _extracoes(corpus_fr.engine, corpus_fr.nao_fr) == []
    assert _status(corpus_fr.engine, corpus_fr.nao_fr) == "parseado"
