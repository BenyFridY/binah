"""Download dos PDFs do rad (Etapa 3): documents 'descoberto' → arquivo bruto + sha256.

Realidades do rad validadas em 2026-07-07 (fixtures reais em tests/fixtures/):
- reseta a conexão de cliente sem User-Agent de navegador (curl falha, httpx+UA passa);
- o header content-type MENTE (text/html servindo %PDF) → o conteúdo é classificado
  por magic bytes, nunca pelo header;
- protocolo inexistente devolve HTTP **200 com página HTML de erro**, não 404 —
  tratar como sucesso gravaria lixo no lugar do documento.

Uso (lote medido da tarefa 2 da Semana 1 / backfill controlado):

    uv run python -m ingestion.download_pdfs --limite 50
    uv run python -m ingestion.download_pdfs --reprocessar-falhas

Idempotente: só toca documentos em 'descoberto' (e 'falha', com a flag); progresso
downstream (parseado/extraido) é intocável. Falha terminal vira carta na dlq (uma
por documento; tentativas acumulam) e sucesso posterior a resolve — nada é deletado.
"""

from __future__ import annotations

import argparse
import hashlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import DeadLetter, Document
from ingestion.http import get_com_retry
from ingestion.ipe import FUSO_SAO_PAULO
from ingestion.pipeline import registrar_execucao

JOB_DOWNLOAD_PDFS = "download_pdfs"

# O rad reseta a conexão de clientes sem cara de navegador (validado em 2026-07-07)
USER_AGENT_NAVEGADOR = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
PAUSA_ENTRE_DOWNLOADS_SEGUNDOS = 0.5  # politeness com o rad; medida no lote da tarefa 2

TipoConteudo = Literal["pdf", "html", "outro"]


class PaginaDeErroRad(Exception):
    """O rad devolveu 200 com página HTML de erro em vez do documento."""


@dataclass(frozen=True)
class ResultadoDownload:
    baixados: int  # documentos gravados (arquivo + sha256 + status='baixado')
    falhas: int  # falhas terminais desta execução (status='falha' + carta na dlq)
    outros_formatos: int  # conteúdo real que não é PDF (preservado como .bin)


def cliente_rad(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """Cliente httpx que o rad aceita: UA de navegador, redirects e timeout largo."""
    return httpx.Client(
        timeout=60.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT_NAVEGADOR},
        transport=transport,
    )


def classificar_conteudo(conteudo: bytes) -> TipoConteudo:
    """Magic bytes, nunca o content-type (o rad manda text/html servindo PDF)."""
    if conteudo.startswith(b"%PDF"):
        return "pdf"
    if conteudo.lstrip().startswith(b"<"):  # a página de erro real começa com \r\n\r\n<
        return "html"
    return "outro"


def chave_bruta(data_entrega: date, protocolo_enet: int, extensao: str) -> str:
    """Chave do arquivo bruto — a mesma no disco local hoje e no bucket no deploy."""
    return f"ipe/{data_entrega.year}/{protocolo_enet}.{extensao}"


def baixar_documento(
    cliente: httpx.Client, url: str, espera: Callable[[float], None] = time.sleep
) -> tuple[bytes, TipoConteudo]:
    """Bytes do documento + tipo sniffado; página de erro do rad vira exceção."""
    resposta = get_com_retry(cliente, url, espera)
    resposta.raise_for_status()
    tipo = classificar_conteudo(resposta.content)
    if tipo == "html":
        raise PaginaDeErroRad(f"rad devolveu página de erro (HTTP 200) para {url}")
    return resposta.content, tipo


def executar_download(
    engine: sa.Engine,
    cliente: httpx.Client,
    raiz: Path,
    *,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
    pausa_segundos: float = PAUSA_ENTRE_DOWNLOADS_SEGUNDOS,
    espera: Callable[[float], None] = time.sleep,
) -> ResultadoDownload:
    """Baixa os pendentes (mais recentes primeiro), registrando em pipeline_runs.

    Cada documento é uma transação própria: interrupção no meio do lote não perde
    o progresso já gravado. Falha de um documento não derruba o job — vira carta
    na dlq e o lote segue.
    """
    with registrar_execucao(engine, JOB_DOWNLOAD_PDFS) as execucao:
        pendentes = _pendentes(engine, limite, reprocessar_falhas)
        baixados = falhas = outros = 0
        for indice, doc in enumerate(pendentes):
            if indice:
                espera(pausa_segundos)  # politeness entre requests ao rad
            try:
                conteudo, tipo = baixar_documento(cliente, doc.link_download, espera)
            except (httpx.HTTPError, PaginaDeErroRad) as excecao:
                falhas += 1
                _registrar_falha(engine, doc.id, doc.protocolo_enet, excecao)
                continue
            if tipo == "outro":
                outros += 1
            _gravar_download(engine, raiz, doc, conteudo, tipo)
            baixados += 1

        execucao.docs_processados = baixados
        anomalias = {"falhas_download": falhas, "conteudo_nao_pdf": outros}
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoDownload(baixados, falhas, outros)


def _pendentes(
    engine: sa.Engine, limite: int | None, reprocessar_falhas: bool
) -> Sequence[sa.Row[tuple[int, int, str, datetime]]]:
    status = ("descoberto", "falha") if reprocessar_falhas else ("descoberto",)
    consulta = (
        sa.select(
            Document.id, Document.protocolo_enet, Document.link_download, Document.data_entrega
        )
        .where(Document.status.in_(status))
        .order_by(Document.data_entrega.desc(), Document.protocolo_enet.desc())
    )
    if limite is not None:
        consulta = consulta.limit(limite)
    with engine.connect() as conn:
        return conn.execute(consulta).all()


def _gravar_download(
    engine: sa.Engine,
    raiz: Path,
    doc: sa.Row[tuple[int, int, str, datetime]],
    conteudo: bytes,
    tipo: TipoConteudo,
) -> None:
    extensao = "pdf" if tipo == "pdf" else "bin"  # bytes nunca são descartados
    # ano no fuso de SP: TIMESTAMPTZ pode voltar em UTC e mudar de ano na virada
    dia_entrega = doc.data_entrega.astimezone(FUSO_SAO_PAULO).date()
    chave = chave_bruta(dia_entrega, doc.protocolo_enet, extensao)
    destino = raiz / chave
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(conteudo)

    agora = datetime.now(tz=UTC)
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(
            sa.update(Document)
            .where(Document.id == doc.id)
            .values(
                raw_path=chave,
                sha256=hashlib.sha256(conteudo).hexdigest(),
                status="baixado",
            )
        )
        sessao.execute(  # sucesso fecha a carta aberta na dlq, se houver
            sa.update(DeadLetter)
            .where(
                DeadLetter.job == JOB_DOWNLOAD_PDFS,
                DeadLetter.referencia == str(doc.protocolo_enet),
                DeadLetter.resolvido_em.is_(None),
            )
            .values(resolvido_em=agora, atualizado_em=agora)
        )


def _registrar_falha(
    engine: sa.Engine, doc_id: int, protocolo_enet: int, excecao: Exception
) -> None:
    agora = datetime.now(tz=UTC)
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(sa.update(Document).where(Document.id == doc_id).values(status="falha"))
        sessao.execute(
            insert(DeadLetter)
            .values(
                job=JOB_DOWNLOAD_PDFS,
                referencia=str(protocolo_enet),
                erro=str(excecao),
                tentativas=1,
                criado_em=agora,
                atualizado_em=agora,
            )
            .on_conflict_do_update(
                index_elements=[DeadLetter.job, DeadLetter.referencia],
                set_={
                    "erro": str(excecao),
                    "tentativas": DeadLetter.tentativas + 1,
                    "atualizado_em": agora,
                    "resolvido_em": None,
                },
            )
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download dos PDFs do rad (Etapa 3)")
    parser.add_argument(
        "--limite", type=int, default=None, help="máximo de documentos nesta execução"
    )
    parser.add_argument(
        "--reprocessar-falhas",
        action="store_true",
        help="inclui documentos em 'falha' (cartas abertas na dlq)",
    )
    parser.add_argument(
        "--pausa",
        type=float,
        default=PAUSA_ENTRE_DOWNLOADS_SEGUNDOS,
        help="segundos entre downloads (politeness com o rad)",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    try:
        with cliente_rad() as cliente:
            resultado = executar_download(
                engine,
                cliente,
                settings.raw_storage_dir,
                limite=args.limite,
                reprocessar_falhas=args.reprocessar_falhas,
                pausa_segundos=args.pausa,
            )
    finally:
        engine.dispose()
    print(
        f"downloads: {resultado.baixados} baixados, {resultado.falhas} falhas (dlq), "
        f"{resultado.outros_formatos} não-PDF preservados"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
