"""Descoberta de calls de resultado (Etapa 7): curadoria → media_assets 'descoberto'.

Realidades medidas na Fase 0 (2026-07-12, dado real):
- canais oficiais raramente publicam a call completa: os vídeos de "resultados"
  da WEG são teasers de 2-4 min — SEM o filtro de duração o pipeline
  transcreveria resumo institucional em vez da call (mediana real de call:
  52-80 min);
- lives arquivadas moram na aba /streams (a série 1T21-4T25 da Direcional não
  aparece em /videos) — as abas varridas são curadas por canal;
- PT e EN são vídeos SEPARADOS (§15.10) e o idioma sai do título; formatos
  reais de trimestre: `1T25` (pt), `1Q26` / `Q1 26` / `Q1 2026` (en);
- o flat-playlist não traz data de upload — event_date fica NULL e é
  preenchido no download (metadado por vídeo).

Idempotente por url_origem (identidade natural do asset): re-descobrir nunca
duplica nem toca progresso (status/raw_path são do download). Falha de um
canal vira carta na DLQ e a varredura segue.

    uv run python -m ingestion.descobrir_calls [--ticker DIRR3]
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import MediaAsset
from ingestion.carga_curadoria_ri import carregar_arquivo, resolver_ticker
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao

JOB_DESCOBRIR_CALLS = "descobrir_calls"

# Calibrada com dado real: calls completas têm 33-97 min; teasers têm 2-8 min.
DURACAO_MINIMA_CALL_SEGUNDOS = 1200

_TRIMESTRE_PT = re.compile(r"\b[1-4]T\d{2}\b")
_TRIMESTRE_EN = re.compile(r"\b[1-4]Q\s?\d{2,4}\b|\bQ[1-4]\s?\d{2,4}\b")
_PALAVRAS_PT = re.compile(r"(?i)teleconfer|apresentação|divulgação|resultados do")
_PALAVRAS_EN = re.compile(r"(?i)\bearnings\b|conference call|\bresults\b")

ListarAba = Callable[[str, str], list[dict[str, Any]]]


@dataclass(frozen=True)
class ResultadoDescoberta:
    catalogados: int  # media_assets novos gravados
    ja_existiam: int  # já catalogados (url_origem repetida) — idempotência
    falhas: int  # fontes com carta na DLQ nesta execução


def detectar_idioma(titulo: str) -> str | None:
    """pt/en pelo título real; None quando o título não denuncia o idioma."""
    if _TRIMESTRE_PT.search(titulo):
        return "pt"
    if _TRIMESTRE_EN.search(titulo):
        return "en"
    if _PALAVRAS_PT.search(titulo):
        return "pt"
    if _PALAVRAS_EN.search(titulo):
        return "en"
    return None


def selecionar_calls(
    entries: Sequence[dict[str, Any]],
    filtro_titulo: str,
    duracao_minima: int = DURACAO_MINIMA_CALL_SEGUNDOS,
) -> list[dict[str, Any]]:
    """Entries que são call de verdade: título casa o filtro E dura o bastante."""
    padrao = re.compile(filtro_titulo)
    return [
        e
        for e in entries
        if padrao.search(e.get("title") or "") and (e.get("duration") or 0) >= duracao_minima
    ]


def listar_aba_youtube(canal_url: str, aba: str) -> list[dict[str, Any]]:
    """Flat-playlist real de uma aba do canal (barato: 1 request, sem download)."""
    import yt_dlp  # type: ignore[import-untyped]

    opcoes = {"extract_flat": True, "quiet": True, "no_warnings": True}
    with yt_dlp.YoutubeDL(opcoes) as ydl:
        info = ydl.extract_info(f"{canal_url.rstrip('/')}/{aba}", download=False)
    entries: list[dict[str, Any]] = list(info.get("entries") or [])
    return entries


def _catalogar(sessao: Session, linhas: list[dict[str, Any]]) -> tuple[int, int]:
    """Upsert por url_origem: DO NOTHING preserva progresso (status é do download)."""
    novos = 0
    for linha in linhas:
        inserido = sessao.execute(
            insert(MediaAsset)
            .values(**linha, status="descoberto", criado_em=datetime.now(tz=UTC))
            .on_conflict_do_nothing(index_elements=[MediaAsset.url_origem])
            .returning(MediaAsset.id)  # conflito não devolve linha (rowcount mente no driver)
        ).scalar_one_or_none()
        novos += inserido is not None
    return novos, len(linhas) - novos


def _linhas_youtube(
    company_id: int, fonte: dict[str, Any], listar_aba: ListarAba
) -> list[dict[str, Any]]:
    linhas: list[dict[str, Any]] = []
    for aba in fonte["abas"]:
        for e in selecionar_calls(listar_aba(fonte["canal_url"], aba), fonte["filtro_titulo"]):
            linhas.append(
                {
                    "company_id": company_id,
                    "tipo": "call_video",
                    "fonte": "youtube",
                    "url_origem": e["url"],
                    "titulo": e.get("title"),
                    "duracao_seg": e.get("duration"),
                    "idioma": detectar_idioma(e.get("title") or ""),
                }
            )
    return linhas


def _linhas_ri(company_id: int, fonte: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "company_id": company_id,
            "tipo": "call_audio",
            "fonte": "ri",
            "url_origem": audio["url"],
            "titulo": audio.get("titulo"),
            "duracao_seg": None,  # medida no download (ffprobe/metadado)
            "idioma": audio.get("idioma"),
        }
        for audio in fonte["audios"]
    ]


def descobrir_calls(
    engine: sa.Engine,
    empresas: Sequence[dict[str, Any]],
    listar_aba: ListarAba = listar_aba_youtube,
) -> ResultadoDescoberta:
    with registrar_execucao(engine, JOB_DESCOBRIR_CALLS) as execucao:
        catalogados = ja_existiam = falhas = 0
        for empresa in empresas:
            for fonte in empresa.get("fontes_calls") or []:
                referencia = f"{empresa['ticker']}:{fonte.get('canal_url', fonte['fonte'])}"
                try:
                    with Session(engine) as sessao, sessao.begin():
                        company_id = resolver_ticker(sessao, empresa["ticker"])
                        if company_id is None:
                            raise ValueError(f"ticker sem empresa no banco: {empresa['ticker']}")
                        if fonte["fonte"] == "youtube":
                            linhas = _linhas_youtube(company_id, fonte, listar_aba)
                        elif fonte["fonte"] == "ri":
                            linhas = _linhas_ri(company_id, fonte)
                        else:
                            raise ValueError(f"fonte desconhecida: {fonte['fonte']}")
                        novos, existentes = _catalogar(sessao, linhas)
                    catalogados += novos
                    ja_existiam += existentes
                except Exception as excecao:  # falha de fonte não derruba o job
                    falhas += 1
                    with Session(engine) as sessao, sessao.begin():
                        registrar_carta_dlq(sessao, JOB_DESCOBRIR_CALLS, referencia, str(excecao))
        execucao.docs_processados = catalogados
        anomalias = {"fontes_com_falha": falhas}
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoDescoberta(catalogados, ja_existiam, falhas)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Descoberta de calls (Etapa 7)")
    parser.add_argument("--ticker", default=None, help="restringe a uma empresa da curadoria")
    args = parser.parse_args(argv)

    empresas = carregar_arquivo()
    if args.ticker:
        empresas = [e for e in empresas if e["ticker"] == args.ticker]

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    try:
        resultado = descobrir_calls(engine, empresas)
    finally:
        engine.dispose()
    print(
        f"descoberta: {resultado.catalogados} calls novas, "
        f"{resultado.ja_existiam} já catalogadas, {resultado.falhas} fontes com falha (dlq)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
