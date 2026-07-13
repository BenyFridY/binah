"""Download do áudio das calls (Etapa 7): media_assets 'descoberto' → arquivo bruto.

Molde do download_pdfs (Etapa 3): transação por asset, carta na DLQ em falha
terminal, pipeline_runs, --limite/--reprocessar-falhas, politeness. Duas fontes:
- youtube: yt-dlp bestaudio SEM re-encode (o áudio original é a prova de
  proveniência §6.2); o metadado por vídeo traz upload_date → event_date e a
  duração precisa (o flat-playlist da descoberta não tem data — achado da Fase 0);
- ri: httpx com retry (ingestion/http). O conteúdo é classificado por MAGIC
  BYTES, nunca por content-type (lição do rad §15): página HTML de erro com
  HTTP 200 vira falha, não "áudio" corrompido no corpus. No caso real da
  Iguatemi o content-disposition carrega a data da call (…20231108….mp3) →
  event_date.

Chave do bruto: calls/{ano}/{media_asset_id}.{ext} sob RAW_STORAGE_DIR — a
mesma chave que valerá no bucket no deploy (decisão 2026-07-07).

    uv run python -m ingestion.download_audio [--limite N] [--reprocessar-falhas]
"""

from __future__ import annotations

import argparse
import hashlib
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import MediaAsset
from ingestion.download_pdfs import USER_AGENT_NAVEGADOR
from ingestion.http import get_com_retry
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_DOWNLOAD_AUDIO = "download_audio"
PAUSA_ENTRE_DOWNLOADS_SEGUNDOS = 2.0  # politeness com YouTube/RI (arquivos grandes)

FormatoAudio = Literal["mp3", "m4a", "wav", "webm", "ogg"]

# data embutida no nome do arquivo do RI (caso real Iguatemi: 694865820231108080306.mp3)
_DATA_NO_NOME = re.compile(r"(20\d{2})(\d{2})(\d{2})")


class ConteudoNaoAudio(Exception):
    """O servidor devolveu algo que não é áudio (ex.: página HTML de erro com 200)."""


@dataclass(frozen=True)
class InfoDownload:
    """O que um baixador devolve: arquivo no disco + metadados que só ele conhece."""

    caminho: Path
    duracao_seg: int | None
    event_date: date | None


Baixador = Callable[[str, Path], InfoDownload]


@dataclass(frozen=True)
class ResultadoDownloadAudio:
    baixados: int
    falhas: int


def classificar_audio(conteudo: bytes) -> FormatoAudio:
    """Magic bytes, nunca content-type (o rad nos ensinou; o RI pode mentir igual)."""
    if (
        conteudo.startswith(b"ID3")
        or conteudo.startswith(b"\xff\xfb")
        or conteudo.startswith(b"\xff\xf3")
    ):
        return "mp3"
    if conteudo[4:8] == b"ftyp":
        return "m4a"
    if conteudo.startswith(b"RIFF"):
        return "wav"
    if conteudo.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    if conteudo.startswith(b"OggS"):
        return "ogg"
    raise ConteudoNaoAudio(f"conteúdo não é áudio (primeiros bytes: {conteudo[:16]!r})")


def baixar_youtube(url: str, destino_sem_ext: Path) -> InfoDownload:
    """bestaudio sem re-encode; o metadado por vídeo traz data e duração precisas."""
    import yt_dlp  # type: ignore[import-untyped]

    settings = Settings()
    opcoes: dict[str, Any] = {
        "format": "bestaudio",
        "outtmpl": f"{destino_sem_ext}.%(ext)s",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
    }
    if settings.ffmpeg_dir is not None:
        opcoes["ffmpeg_location"] = str(settings.ffmpeg_dir)
    with yt_dlp.YoutubeDL(opcoes) as ydl:
        info = ydl.extract_info(url, download=True)
    caminho = destino_sem_ext.with_suffix(f".{info['ext']}")
    upload = info.get("upload_date")  # 'AAAAMMDD'
    event_date = date(int(upload[:4]), int(upload[4:6]), int(upload[6:8])) if upload else None
    duracao = info.get("duration")
    return InfoDownload(
        caminho=caminho,
        duracao_seg=int(duracao) if duracao else None,
        event_date=event_date,
    )


def baixar_ri(url: str, destino_sem_ext: Path) -> InfoDownload:
    """GET com retry; classifica por magic bytes e extrai a data do filename."""
    with httpx.Client(
        timeout=120.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT_NAVEGADOR},
    ) as cliente:
        resposta = get_com_retry(cliente, url, time.sleep)
        resposta.raise_for_status()
    formato = classificar_audio(resposta.content)
    caminho = destino_sem_ext.with_suffix(f".{formato}")
    caminho.write_bytes(resposta.content)
    nome = resposta.headers.get("content-disposition", "")
    achado = _DATA_NO_NOME.search(nome)
    event_date = None
    if achado:
        ano, mes, dia = (int(g) for g in achado.groups())
        if 1 <= mes <= 12 and 1 <= dia <= 31:
            event_date = date(ano, mes, dia)
    return InfoDownload(caminho=caminho, duracao_seg=None, event_date=event_date)


BAIXADORES_PADRAO: Mapping[str, Baixador] = {"youtube": baixar_youtube, "ri": baixar_ri}


def executar_download_audio(
    engine: sa.Engine,
    raiz: Path,
    *,
    baixadores: Mapping[str, Baixador] = BAIXADORES_PADRAO,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
    pausa_segundos: float = 0.0,
    espera: Callable[[float], None] = time.sleep,
) -> ResultadoDownloadAudio:
    """Baixa os pendentes; cada asset é uma transação própria (interrupção não perde nada)."""
    with registrar_execucao(engine, JOB_DOWNLOAD_AUDIO) as execucao:
        pendentes = _pendentes(engine, limite, reprocessar_falhas)
        baixados = falhas = 0
        for indice, asset in enumerate(pendentes):
            if indice:
                espera(pausa_segundos)
            destino_temporario = raiz / "calls" / "_baixando" / str(asset.id)
            destino_temporario.parent.mkdir(parents=True, exist_ok=True)
            try:
                info = baixadores[asset.fonte](asset.url_origem, destino_temporario)
                _gravar(engine, raiz, asset.id, info)
                baixados += 1
            except Exception as excecao:  # falha de um asset não derruba o lote
                falhas += 1
                _registrar_falha(engine, asset.id, excecao)
        execucao.docs_processados = baixados
        anomalias = {"falhas_download": falhas}
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoDownloadAudio(baixados, falhas)


def _pendentes(
    engine: sa.Engine, limite: int | None, reprocessar_falhas: bool
) -> Sequence[sa.Row[tuple[int, str, str]]]:
    status = ("descoberto", "falha") if reprocessar_falhas else ("descoberto",)
    consulta = (
        sa.select(MediaAsset.id, MediaAsset.fonte, MediaAsset.url_origem)
        .where(MediaAsset.status.in_(status))
        .order_by(MediaAsset.id.desc())
    )
    if limite is not None:
        consulta = consulta.limit(limite)
    with engine.connect() as conn:
        return conn.execute(consulta).all()


def _gravar(engine: sa.Engine, raiz: Path, asset_id: int, info: InfoDownload) -> None:
    conteudo = info.caminho.read_bytes()
    ano = (info.event_date or datetime.now(tz=UTC).date()).year
    chave = f"calls/{ano}/{asset_id}{info.caminho.suffix}"
    destino = raiz / chave
    destino.parent.mkdir(parents=True, exist_ok=True)
    info.caminho.replace(destino)

    valores: dict[str, Any] = {
        "raw_path": chave,
        "sha256": hashlib.sha256(conteudo).hexdigest(),
        "status": "baixado",
    }
    if info.duracao_seg is not None:
        valores["duracao_seg"] = info.duracao_seg
    if info.event_date is not None:
        valores["event_date"] = info.event_date
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(sa.update(MediaAsset).where(MediaAsset.id == asset_id).values(**valores))
        resolver_carta_dlq(sessao, JOB_DOWNLOAD_AUDIO, str(asset_id))


def _registrar_falha(engine: sa.Engine, asset_id: int, excecao: Exception) -> None:
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(
            sa.update(MediaAsset).where(MediaAsset.id == asset_id).values(status="falha")
        )
        registrar_carta_dlq(sessao, JOB_DOWNLOAD_AUDIO, str(asset_id), str(excecao))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download do áudio das calls (Etapa 7)")
    parser.add_argument("--limite", type=int, default=None)
    parser.add_argument("--reprocessar-falhas", action="store_true")
    parser.add_argument("--pausa", type=float, default=PAUSA_ENTRE_DOWNLOADS_SEGUNDOS)
    args = parser.parse_args(argv)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    try:
        resultado = executar_download_audio(
            engine,
            settings.raw_storage_dir,
            limite=args.limite,
            reprocessar_falhas=args.reprocessar_falhas,
            pausa_segundos=args.pausa,
        )
    finally:
        engine.dispose()
    print(f"áudio: {resultado.baixados} baixados, {resultado.falhas} falhas (dlq)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
