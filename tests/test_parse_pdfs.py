"""Etapa 5 (integração) — job de parsing: document_texts, roteamento, DLQ, idempotência.

O corpus de teste é montado com os MESMOS documentos reais da amostra IPE
(fixture `banco` + carga da Etapa 2) e PDFs reais do rad gravados no storage
tmp — nenhum byte inventado. O parser pesado (Docling) entra como injeção que
devolve o markdown REAL do Docling 2.111 (fixture `docling_porto_1460047.md`),
para a suíte não pagar ~1 min de modelos por run; o parse pesado de verdade é
coberto pelo teste unitário gated (`TESTES_DOCLING=1`).
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from core.config import CATEGORIAS_IPE_PADRAO
from ingestion.carga_ipe import executar_carga
from ingestion.download_pdfs import chave_bruta
from ingestion.ipe import FUSO_SAO_PAULO, LinhaIpe
from parsing.parse_pdfs import JOB_PARSE_PDFS, executar_parse
from parsing.pdf import (
    PARSER_DOCLING,
    PARSER_PYMUPDF,
    ConteudoNaoParseavel,
    TextoParseado,
    versao_parser,
)

FIXTURES = Path(__file__).parent / "fixtures"
MD_DOCLING_REAL = (FIXTURES / "docling_porto_1460047.md").read_text(encoding="utf-8")
MD_DOCLING_BB_REAL = (FIXTURES / "docling_bb_1535694.md").read_text(encoding="utf-8")


@dataclass(frozen=True)
class CorpusTeste:
    engine: sa.Engine
    raiz: Path
    simples: int  # protocolo_enet com fr_copasa (não roteia)
    roteado: int  # protocolo_enet com comunicado_porto (razão 0,25 → docling)
    ata: int  # protocolo_enet com ata_cogna (não roteia)
    nao_pdf: int  # protocolo_enet com o .bin real (nunca parseia)
    escaneado_vazio: int  # protocolo_enet com o BB escaneado (nem OCR acha texto)


def _promover_a_baixado(
    engine: sa.Engine,
    raiz: Path,
    doc: sa.Row[tuple[int, int, datetime]],
    fixture: str,
    ext: str,
) -> int:
    conteudo = (FIXTURES / fixture).read_bytes()
    dia = doc.data_entrega.astimezone(FUSO_SAO_PAULO).date()
    chave = chave_bruta(dia, doc.protocolo_enet, ext)
    destino = raiz / chave
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(conteudo)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE documents SET raw_path = :chave, sha256 = :sha, status = 'baixado' "
                "WHERE id = :id"
            ),
            {"chave": chave, "sha": hashlib.sha256(conteudo).hexdigest(), "id": doc.id},
        )
    return int(doc.protocolo_enet)


@pytest.fixture
def corpus(banco: sa.Engine, amostras_ipe: list[LinhaIpe], tmp_path: Path) -> CorpusTeste:
    """14 docs reais da amostra IPE; 3 PDFs reais + 1 .bin real promovidos a 'baixado'."""
    executar_carga(banco, lambda: amostras_ipe, CATEGORIAS_IPE_PADRAO)
    with banco.connect() as conn:
        docs = conn.execute(
            sa.text(
                "SELECT id, protocolo_enet, data_entrega FROM documents "
                "ORDER BY data_entrega DESC, protocolo_enet DESC"
            )
        ).all()
    return CorpusTeste(
        engine=banco,
        raiz=tmp_path,
        simples=_promover_a_baixado(banco, tmp_path, docs[0], "fr_copasa_1453700.pdf", "pdf"),
        roteado=_promover_a_baixado(
            banco, tmp_path, docs[1], "comunicado_porto_1460047.pdf", "pdf"
        ),
        ata=_promover_a_baixado(banco, tmp_path, docs[2], "ata_cogna_1091600.pdf", "pdf"),
        nao_pdf=_promover_a_baixado(banco, tmp_path, docs[3], "nao_pdf_1173389.bin", "bin"),
        escaneado_vazio=_promover_a_baixado(
            banco, tmp_path, docs[4], "reuniao_bb_escaneado_1535694.pdf", "pdf"
        ),
    )


_TAMANHO_BB = (FIXTURES / "reuniao_bb_escaneado_1535694.pdf").stat().st_size


def _docling_gravado(caminho: Path) -> TextoParseado:
    """Dublê do parser pesado com outputs REAIS do Docling (fixtures de 2026-07-08)."""
    escaneado_bb = caminho.stat().st_size == _TAMANHO_BB
    texto = MD_DOCLING_BB_REAL if escaneado_bb else MD_DOCLING_REAL
    return TextoParseado(
        parser=PARSER_DOCLING,
        parser_versao=versao_parser(PARSER_DOCLING),
        texto=texto,
        paginas=[{"pagina": 1, "inicio": 0, "fim": len(texto)}],
        metricas={},
    )


def _textos(
    engine: sa.Engine, protocolo_enet: int
) -> Sequence[sa.Row[tuple[str, str, str, Any, Any]]]:
    with engine.connect() as conn:
        return conn.execute(
            sa.text(
                "SELECT dt.parser, dt.parser_versao, dt.texto, dt.paginas, dt.metricas "
                "FROM document_texts dt JOIN documents d ON d.id = dt.document_id "
                "WHERE d.protocolo_enet = :e ORDER BY dt.parser, dt.parser_versao"
            ),
            {"e": protocolo_enet},
        ).all()


def _status(engine: sa.Engine, protocolo_enet: int) -> str:
    with engine.connect() as conn:
        return str(
            conn.execute(
                sa.text("SELECT status FROM documents WHERE protocolo_enet = :e"),
                {"e": protocolo_enet},
            ).scalar_one()
        )


@pytest.mark.integration
def test_migracao_cria_document_texts(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    assert "document_texts" in inspector.get_table_names()
    colunas = {c["name"] for c in inspector.get_columns("document_texts")}
    assert {"document_id", "parser", "parser_versao", "texto", "paginas", "metricas"} <= colunas
    unicas = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("document_texts")
    }
    # reprocessamento com versão nova CONVIVE com o antigo — nada é deletado (§18)
    assert ("document_id", "parser", "parser_versao") in unicas
    fks = {fk["referred_table"] for fk in inspector.get_foreign_keys("document_texts")}
    assert fks == {"documents"}


@pytest.mark.integration
def test_parse_job_completo(corpus: CorpusTeste) -> None:
    resultado = executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    assert resultado.parseados == 4
    assert resultado.roteados_docling == 2  # porto (perda) + BB (escaneado)
    assert resultado.falhas == 0
    assert resultado.nao_pdf == 1

    simples = _textos(corpus.engine, corpus.simples)
    assert [t.parser for t in simples] == [PARSER_PYMUPDF]
    assert "COMPANHIA DE SANEAMENTO DE MINAS GERAIS" in simples[0].texto
    assert simples[0].parser_versao == versao_parser(PARSER_PYMUPDF)
    assert simples[0].paginas[0]["pagina"] == 1
    assert simples[0].paginas[-1]["fim"] == len(simples[0].texto)  # citação por página (§14)
    assert simples[0].metricas["razao_md_bruto"] >= 0.8

    roteado = _textos(corpus.engine, corpus.roteado)
    assert [t.parser for t in roteado] == [PARSER_DOCLING, PARSER_PYMUPDF]  # as DUAS convivem
    docling = next(t for t in roteado if t.parser == PARSER_DOCLING)
    assert "Sinistralidade" in docling.texto  # conteúdo real que o clássico perdeu

    assert _status(corpus.engine, corpus.simples) == "parseado"
    assert _status(corpus.engine, corpus.roteado) == "parseado"
    assert _status(corpus.engine, corpus.ata) == "parseado"
    assert _status(corpus.engine, corpus.nao_pdf) == "baixado"  # .bin não tem parse
    assert _textos(corpus.engine, corpus.nao_pdf) == []

    # o BB escaneado parseia (as duas linhas ficam), mas o texto final ~vazio
    # é contado como anomalia — caso real do e2e: nem o OCR achou texto
    assert _status(corpus.engine, corpus.escaneado_vazio) == "parseado"
    assert len(_textos(corpus.engine, corpus.escaneado_vazio)) == 2

    with corpus.engine.connect() as conn:
        run = conn.execute(
            sa.text(
                "SELECT job, status, docs_processados, erros FROM pipeline_runs "
                "ORDER BY id DESC LIMIT 1"
            )
        ).one()
    assert run.job == JOB_PARSE_PDFS
    assert run.status == "sucesso"
    assert run.docs_processados == 4
    assert run.erros == {"nao_pdf": 1, "texto_vazio": 1}  # anomalias visíveis, nunca silenciosas


@pytest.mark.integration
def test_parse_job_idempotente(corpus: CorpusTeste) -> None:
    primeira = executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    segunda = executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    assert primeira.parseados == 4
    assert segunda.parseados == 0  # todo mundo já tem texto na versão vigente
    assert segunda.roteados_docling == 0
    with corpus.engine.connect() as conn:
        total = conn.execute(sa.text("SELECT count(*) FROM document_texts")).scalar_one()
    assert total == 6  # 4 pymupdf + 2 docling — re-run não duplica nada


@pytest.mark.integration
def test_parse_falha_vira_carta_e_nao_derruba(corpus: CorpusTeste) -> None:
    with corpus.engine.connect() as conn:
        chave = conn.execute(
            sa.text("SELECT raw_path FROM documents WHERE protocolo_enet = :e"),
            {"e": corpus.simples},
        ).scalar_one()
    arquivo = corpus.raiz / chave
    conteudo_real = arquivo.read_bytes()
    arquivo.unlink()  # falha operacional real: arquivo sumiu do storage

    primeira = executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    assert primeira.falhas == 1
    assert primeira.parseados == 3  # a falha de um doc não derruba o lote
    assert _status(corpus.engine, corpus.simples) == "baixado"  # 'falha' é do download

    with corpus.engine.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT job, tentativas, resolvido_em FROM dlq WHERE referencia = :r"),
            {"r": str(corpus.simples)},
        ).one()
        erros = conn.execute(
            sa.text("SELECT erros FROM pipeline_runs ORDER BY id DESC LIMIT 1")
        ).scalar_one()
    assert carta.job == JOB_PARSE_PDFS
    assert carta.tentativas == 1
    assert carta.resolvido_em is None
    assert erros == {"falhas_parse": 1, "nao_pdf": 1, "texto_vazio": 1}

    # sem a flag, carta aberta é pulada (retry é decisão explícita, não loop infinito)
    sem_flag = executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    assert sem_flag.parseados == 0
    assert sem_flag.falhas == 0

    arquivo.write_bytes(conteudo_real)  # o arquivo real volta ao storage
    com_flag = executar_parse(
        corpus.engine, corpus.raiz, reprocessar_falhas=True, parser_pesado=_docling_gravado
    )
    assert com_flag.parseados == 1
    assert _status(corpus.engine, corpus.simples) == "parseado"
    with corpus.engine.connect() as conn:
        resolvida = conn.execute(
            sa.text("SELECT resolvido_em FROM dlq WHERE referencia = :r"),
            {"r": str(corpus.simples)},
        ).scalar_one()
    assert resolvida is not None  # sucesso posterior fecha a carta


def _docling_que_falha(caminho: Path) -> TextoParseado:
    """Dublê do parser pesado que ESTOURA — OOM/torch num doc grande (parsing-2)."""
    raise ConteudoNaoParseavel(f"docling OOM simulado: {caminho.name}")


@pytest.mark.integration
def test_docling_falho_preserva_classico_e_reprocessa(corpus: CorpusTeste) -> None:
    # parsing-2 (2026-07-20): quando o Docling estoura, o texto clássico JÁ
    # extraído não pode ser descartado (docstring: 'o clássico SEMPRE grava').
    # Grava o clássico, conta a anomalia e mantém a carta ABERTA p/ o Docling
    # ser re-tentado — o clássico sozinho tiraria o doc dos pendentes.
    primeira = executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_que_falha)
    assert primeira.parseados == 4  # nada perdido para a DLQ
    assert primeira.roteados_docling == 0  # nenhum Docling teve sucesso
    assert primeira.falhas == 0  # o clássico não falhou
    assert primeira.docling_falhas == 2  # porto (perda) + BB (escaneado) roteavam

    roteado = _textos(corpus.engine, corpus.roteado)
    assert [t.parser for t in roteado] == [PARSER_PYMUPDF]  # só o clássico, mas ELE FICOU
    assert len(roteado[0].texto) > 100
    assert _status(corpus.engine, corpus.roteado) == "parseado"

    with corpus.engine.connect() as conn:
        aberta = conn.execute(
            sa.text("SELECT resolvido_em FROM dlq WHERE job = :j AND referencia = :r"),
            {"j": JOB_PARSE_PDFS, "r": str(corpus.roteado)},
        ).scalar_one()
    assert aberta is None  # carta aberta p/ o Docling ser re-tentado

    # --reprocessar-falhas re-tenta o Docling; com o dublê bom, recupera a estrutura
    segunda = executar_parse(
        corpus.engine, corpus.raiz, reprocessar_falhas=True, parser_pesado=_docling_gravado
    )
    assert segunda.roteados_docling == 2
    roteado2 = _textos(corpus.engine, corpus.roteado)
    assert PARSER_DOCLING in [t.parser for t in roteado2]
    docling = next(t for t in roteado2 if t.parser == PARSER_DOCLING)
    assert "Sinistralidade" in docling.texto  # conteúdo que o clássico perdeu, recuperado
    with corpus.engine.connect() as conn:
        resolvida = conn.execute(
            sa.text("SELECT resolvido_em FROM dlq WHERE job = :j AND referencia = :r"),
            {"j": JOB_PARSE_PDFS, "r": str(corpus.roteado)},
        ).scalar_one()
    assert resolvida is not None  # Docling recuperado fecha a carta


@pytest.mark.integration
def test_reprocessamento_com_versao_nova_convive(corpus: CorpusTeste) -> None:
    executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    with corpus.engine.begin() as conn:
        # simula um texto de versão anterior da lib (upgrade de parser no futuro)
        conn.execute(
            sa.text(
                "UPDATE document_texts SET parser_versao = '0.0-antiga' "
                "WHERE document_id = (SELECT id FROM documents WHERE protocolo_enet = :e)"
            ),
            {"e": corpus.simples},
        )

    resultado = executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    assert resultado.parseados == 1  # só o doc sem texto na versão vigente

    textos = _textos(corpus.engine, corpus.simples)
    assert [(t.parser, t.parser_versao) for t in textos] == [
        (PARSER_PYMUPDF, "0.0-antiga"),
        (PARSER_PYMUPDF, versao_parser(PARSER_PYMUPDF)),
    ]  # a versão antiga NÃO foi apagada — reprocessar nunca destrói (§18)


@pytest.mark.integration
def test_particao_divide_pendentes_sem_sobreposicao(corpus: CorpusTeste) -> None:
    # Paralelismo do backfill (2026-07-09): N workers, cada um com a fatia
    # protocolo_enet % N == K — disjuntas por construção e cobrindo tudo.
    resultado_0 = executar_parse(
        corpus.engine, corpus.raiz, particao=(0, 2), parser_pesado=_docling_gravado
    )
    parseados_pela_0 = {
        enet
        for enet in (corpus.simples, corpus.roteado, corpus.ata, corpus.escaneado_vazio)
        if _status(corpus.engine, enet) == "parseado"
    }
    assert all(enet % 2 == 0 for enet in parseados_pela_0)  # só a fatia dela

    resultado_1 = executar_parse(
        corpus.engine, corpus.raiz, particao=(1, 2), parser_pesado=_docling_gravado
    )
    assert resultado_0.parseados + resultado_1.parseados == 4  # juntas cobrem tudo
    for enet in (corpus.simples, corpus.roteado, corpus.ata, corpus.escaneado_vazio):
        assert _status(corpus.engine, enet) == "parseado"


@pytest.mark.integration
def test_gravacao_sobrevive_corrida_de_jobs(corpus: CorpusTeste) -> None:
    # Corrida REAL vista em 2026-07-09: dois jobs com pendentes sobrepostos (o
    # snapshot de um antecede o commit do outro) tentaram gravar o mesmo
    # (documento, parser, versão) — o segundo INSERT precisa ser no-op silencioso
    # (mesma semântica nunca-sobrescreve dos financials), jamais derrubar o job.
    from parsing.parse_pdfs import _gravar_textos

    executar_parse(corpus.engine, corpus.raiz, parser_pesado=_docling_gravado)
    with corpus.engine.connect() as conn:
        doc_id = conn.execute(
            sa.text("SELECT id FROM documents WHERE protocolo_enet = :e"),
            {"e": corpus.simples},
        ).scalar_one()
        antes = conn.execute(sa.text("SELECT count(*) FROM document_texts")).scalar_one()

    # a outra instância chega atrasada com o mesmo texto vigente
    duplicado = TextoParseado(
        parser=PARSER_PYMUPDF,
        parser_versao=versao_parser(PARSER_PYMUPDF),
        texto="texto da instância atrasada — NÃO pode sobrescrever o gravado",
        paginas=[{"pagina": 1, "inicio": 0, "fim": 61}],
        metricas={},
    )
    _gravar_textos(corpus.engine, doc_id, corpus.simples, [duplicado])

    with corpus.engine.connect() as conn:
        depois = conn.execute(sa.text("SELECT count(*) FROM document_texts")).scalar_one()
    assert depois == antes  # nada duplicado, nada explodiu
    textos = _textos(corpus.engine, corpus.simples)
    assert "COMPANHIA DE SANEAMENTO" in textos[0].texto  # o original venceu


@pytest.mark.integration
def test_parse_respeita_limite(corpus: CorpusTeste) -> None:
    resultado = executar_parse(corpus.engine, corpus.raiz, limite=1, parser_pesado=_docling_gravado)
    assert resultado.parseados == 1
    with corpus.engine.connect() as conn:
        total = conn.execute(sa.text("SELECT count(*) FROM document_texts")).scalar_one()
    assert total in (1, 2)  # 1 doc parseado (2 linhas se o sorteado foi o roteado)
