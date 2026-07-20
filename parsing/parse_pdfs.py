"""Job de parsing da Etapa 5: documents 'baixado' → document_texts + status 'parseado'.

Fluxo por documento (transação própria — interrupção não perde progresso):
parser clássico (pymupdf4llm) SEMPRE roda e grava texto + métricas; a heurística
calibrada na Fase 0 decide se o parser pesado (Docling + OCR) re-parseia — as
duas linhas convivem em document_texts (precedência p/ a Etapa 6: docling >
pymupdf4llm, na maior parser_versao).

Idempotente e autocorretivo: pendente = doc com arquivo .pdf sem texto do parser
clássico NA VERSÃO INSTALADA — upgrade da lib torna todo o corpus pendente de
novo, e os textos antigos ficam (nada é deletado, §18). Falha vira carta na dlq
(status NÃO muda — 'falha' é do download) e o doc sai dos pendentes até
`--reprocessar-falhas`; sucesso posterior resolve a carta. `.bin` (conteúdo
não-PDF real do rad) nunca parseia: contado como anomalia visível a cada run.

Uso:

    uv run python -m parsing.parse_pdfs --limite 500
    uv run python -m parsing.parse_pdfs --reprocessar-falhas
    uv run python -m parsing.parse_pdfs --sem-docling   # só o parser rápido
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import DeadLetter, Document, DocumentText
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from parsing.pdf import (
    PARSER_PYMUPDF,
    ConteudoNaoParseavel,
    TextoParseado,
    decidir_docling,
    parsear_docling,
    parsear_pymupdf,
    texto_final_vazio,
    versao_parser,
)

JOB_PARSE_PDFS = "parse_pdfs"


@dataclass(frozen=True)
class ResultadoParse:
    parseados: int  # documentos com texto gravado + status='parseado'
    roteados_docling: int  # subconjunto re-parseado pelo parser pesado
    falhas: int  # falhas desta execução (carta na dlq; status intocado)
    nao_pdf: int  # documentos 'baixado' cujo conteúdo real não é PDF (.bin)
    texto_vazio: int  # docs onde nenhum parser (nem OCR) extraiu texto útil
    docling_falhas: int = 0  # clássico gravado mas Docling estourou (carta aberta p/ retry)


def executar_parse(
    engine: sa.Engine,
    raiz: Path,
    *,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
    particao: tuple[int, int] | None = None,
    parser_pesado: Callable[[Path], TextoParseado] | None = parsear_docling,
) -> ResultadoParse:
    """Parseia os pendentes (mais recentes primeiro), registrando em pipeline_runs.

    `parser_pesado=None` desliga o roteamento (só o clássico); os testes injetam
    um dublê com o output real do Docling para não pagar o modelo por run.
    `particao=(k, n)` restringe à fatia protocolo_enet % n == k: N workers em
    paralelo cobrem fatias disjuntas (a gravação já é à prova de corrida).
    """
    with registrar_execucao(engine, JOB_PARSE_PDFS) as execucao:
        pendentes = _pendentes(engine, limite, reprocessar_falhas, particao)
        parseados = roteados = falhas = vazios = docling_falhas = 0
        for doc in pendentes:
            try:
                resultado = parsear_pymupdf(raiz / doc.raw_path)
            except (ConteudoNaoParseavel, OSError) as excecao:
                falhas += 1
                _registrar_falha(engine, doc.protocolo_enet, excecao)
                continue
            textos = [resultado]
            erro_docling: str | None = None
            if parser_pesado is not None and decidir_docling(resultado.metricas):
                try:
                    textos.append(parser_pesado(raiz / doc.raw_path))
                    roteados += 1
                except (ConteudoNaoParseavel, OSError) as excecao:
                    # o Docling estourou (OOM/torch em doc grande): NUNCA perder o
                    # clássico já extraído (docstring §5). Grava só o clássico e
                    # mantém a carta ABERTA p/ o Docling ser re-tentado — o clássico
                    # sozinho tiraria o doc dos pendentes e o Docling nunca mais
                    # rodaria. (parsing-2)
                    erro_docling = str(excecao)
                    docling_falhas += 1
            if texto_final_vazio([texto.texto for texto in textos]):
                vazios += 1  # linhas ficam (auditáveis); a anomalia nunca é silenciosa
            _gravar_textos(
                engine, doc.id, doc.protocolo_enet, textos, docling_pendente_erro=erro_docling
            )
            parseados += 1

        nao_pdf = _contar_nao_pdf(engine)
        execucao.docs_processados = parseados
        anomalias = {
            "falhas_parse": falhas,
            "nao_pdf": nao_pdf,
            "texto_vazio": vazios,
            "docling_falhou": docling_falhas,
        }
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoParse(parseados, roteados, falhas, nao_pdf, vazios, docling_falhas)


def _pendentes(
    engine: sa.Engine,
    limite: int | None,
    reprocessar_falhas: bool,
    particao: tuple[int, int] | None = None,
) -> Sequence[sa.Row[tuple[int, int, str]]]:
    """Docs com arquivo .pdf sem texto do parser clássico na versão instalada.

    Inclui 'parseado' de propósito: upgrade da lib deixa o texto vigente ausente
    e o corpus inteiro volta a ser pendente (autocorretivo, como as Etapas 2/4).
    Carta aberta na dlq exclui o doc — retry é decisão explícita, não loop.
    """
    tem_texto_vigente = sa.exists().where(
        DocumentText.document_id == Document.id,
        DocumentText.parser == PARSER_PYMUPDF,
        DocumentText.parser_versao == versao_parser(PARSER_PYMUPDF),
    )
    carta_aberta = sa.exists().where(
        DeadLetter.job == JOB_PARSE_PDFS,
        DeadLetter.referencia == sa.cast(Document.protocolo_enet, sa.String),
        DeadLetter.resolvido_em.is_(None),
    )
    # reprocessar re-inclui carta aberta MESMO com clássico vigente: é o doc cujo
    # Docling estourou (parsing-2) e precisa ser re-tentado — o clássico sozinho já
    # o tiraria dos pendentes. Sem reprocessar, carta aberta EXCLUI (retry é decisão
    # explícita, não loop).
    pendente = (~tem_texto_vigente | carta_aberta) if reprocessar_falhas else ~tem_texto_vigente
    consulta = (
        sa.select(Document.id, Document.protocolo_enet, Document.raw_path)
        .where(
            Document.status.in_(("baixado", "parseado")),
            Document.raw_path.like("%.pdf"),
            pendente,
        )
        .order_by(Document.data_entrega.desc(), Document.protocolo_enet.desc())
    )
    if not reprocessar_falhas:
        consulta = consulta.where(~carta_aberta)
    if particao is not None:
        fatia, total = particao
        consulta = consulta.where(Document.protocolo_enet % total == fatia)
    if limite is not None:
        consulta = consulta.limit(limite)
    with engine.connect() as conn:
        return conn.execute(consulta).all()  # type: ignore[return-value]


def _gravar_textos(
    engine: sa.Engine,
    doc_id: int,
    protocolo_enet: int,
    textos: list[TextoParseado],
    *,
    docling_pendente_erro: str | None = None,
) -> None:
    """Grava com on_conflict_do_nothing: dois jobs com pendentes sobrepostos (corrida
    real de 2026-07-09) nunca sobrescrevem nem derrubam um ao outro — quem chegou
    primeiro vence, como nos financials (§15.7).

    `docling_pendente_erro` (parsing-2): o clássico foi salvo mas o Docling roteado
    estourou. Grava o clássico E mantém a carta ABERTA na MESMA transação (registrar
    em vez de resolver) — atômico p/ o doc nunca ficar 'clássico salvo sem carta'
    (não-pendente e sem retry). Sem erro, o sucesso resolve a carta como sempre.
    """
    agora = datetime.now(UTC)
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(
            insert(DocumentText)
            .values(
                [
                    {
                        "document_id": doc_id,
                        "parser": texto.parser,
                        "parser_versao": texto.parser_versao,
                        "texto": texto.texto,
                        "paginas": texto.paginas,
                        "metricas": texto.metricas,
                        "criado_em": agora,
                    }
                    for texto in textos
                ]
            )
            .on_conflict_do_nothing()
        )
        sessao.execute(sa.update(Document).where(Document.id == doc_id).values(status="parseado"))
        if docling_pendente_erro is None:
            resolver_carta_dlq(sessao, JOB_PARSE_PDFS, str(protocolo_enet))
        else:
            registrar_carta_dlq(sessao, JOB_PARSE_PDFS, str(protocolo_enet), docling_pendente_erro)


def _registrar_falha(engine: sa.Engine, protocolo_enet: int, excecao: Exception) -> None:
    with Session(engine) as sessao, sessao.begin():
        registrar_carta_dlq(sessao, JOB_PARSE_PDFS, str(protocolo_enet), str(excecao))


def _contar_nao_pdf(engine: sa.Engine) -> int:
    """Conteúdo não-PDF preservado como .bin: anomalia visível a cada run (§18)."""
    with engine.connect() as conn:
        return conn.execute(
            sa.select(sa.func.count())
            .select_from(Document)
            .where(Document.status == "baixado", Document.raw_path.like("%.bin"))
        ).scalar_one()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parsing dos PDFs baixados (Etapa 5)")
    parser.add_argument(
        "--limite", type=int, default=None, help="máximo de documentos nesta execução"
    )
    parser.add_argument(
        "--reprocessar-falhas",
        action="store_true",
        help="inclui documentos com carta aberta na dlq",
    )
    parser.add_argument(
        "--sem-docling",
        action="store_true",
        help="desliga o parser pesado (só o clássico; roteamento fica só nas métricas)",
    )
    parser.add_argument(
        "--particao",
        type=str,
        default=None,
        metavar="K/N",
        help="processa só a fatia protocolo %% N == K (workers paralelos, ex.: 0/3)",
    )
    args = parser.parse_args(argv)

    particao: tuple[int, int] | None = None
    if args.particao is not None:
        fatia, total = (int(parte) for parte in args.particao.split("/", 1))
        if not 0 <= fatia < total:
            parser.error(f"partição inválida: {args.particao} (esperado K/N com 0 <= K < N)")
        particao = (fatia, total)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    try:
        resultado = executar_parse(
            engine,
            settings.raw_storage_dir,
            limite=args.limite,
            reprocessar_falhas=args.reprocessar_falhas,
            particao=particao,
            parser_pesado=None if args.sem_docling else parsear_docling,
        )
    finally:
        engine.dispose()
    print(
        f"parse: {resultado.parseados} parseados ({resultado.roteados_docling} via docling), "
        f"{resultado.falhas} falhas (dlq), {resultado.nao_pdf} não-PDF pulados, "
        f"{resultado.texto_vazio} sem texto útil"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
