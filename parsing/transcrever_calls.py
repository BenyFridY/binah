"""Transcrição das calls (Etapa 7): media_assets 'baixado' → transcripts.

Motor: WhisperX (faster-whisper large-v3 PINADO + alinhamento por palavra +
diarização pyannote 3.1 quando houver HUGGINGFACE_TOKEN). Decisão de 2026-07-12
(delegada pelo Beny) contra a API gpt-4o-transcribe da §6.4: o sinal de tom
exige transcrição verbatim e FONTE UNIFORME reprodutível (§7.4/§4.4.1) — peso
aberto pinado não muda por baixo de nós; e o §14 exige timestamp por citação.
Sem o token HF o job transcreve com diarizado=false e a passada diarizada
posterior CONVIVE como versao_pipeline nova (nada é deletado).

O motor roda SEMPRE em ambiente isolado (infra/worker_transcricao.py, sem
banco): o whisperx pina torch ~2.8 e o venv do projeto usa torch 2.13/cu130
(RTX 5080, Docling) — incompatíveis por design, cada motor no seu env (mesmo
desenho do worker RunPod da Etapa 5; a senha do Postgres nunca sai da máquina).
Este módulo só exporta manifesto, dispara o worker (--local) e importa .json.gz.

    uv run python -m parsing.transcrever_calls --exportar-manifesto DIR
    uv run python -m parsing.transcrever_calls --importar DIR
    uv run python -m parsing.transcrever_calls --local [--limite N] [--device cuda]
"""

from __future__ import annotations

import argparse
import gzip
import json
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import DeadLetter, MediaAsset, Transcript
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_TRANSCREVER_CALLS = "transcrever_calls"

PREFIXO_VERSAO = "wx-v1"
MODELO_PINADO = "large-v3"  # §7.4: upgrade é deliberado, nunca automático
# O pyannote 4 (dependência do whisperx pinado) aposentou o pipeline 3.1 e o
# redireciona para o sucessor community-1 (visto em 2026-07-13, erro real 403).
# A régua foi renomeada ANTES da primeira linha diarizada existir no banco.
SUFIXO_DIARIZACAO = "+pyannote-community-1"
WHISPERX_PINADO = "whisperx==3.8.6"  # env isolado do worker — pinado como o modelo

_RAIZ = Path(__file__).resolve().parent.parent
WORKER = _RAIZ / "infra" / "worker_transcricao.py"


@dataclass(frozen=True)
class ResultadoTranscricao:
    transcritos: int
    ja_existiam: int
    falhas: int


def versao_pipeline(modelo: str, diarizado: bool) -> str:
    base = f"{PREFIXO_VERSAO}/{modelo}"
    return base + SUFIXO_DIARIZACAO if diarizado else base


def montar_segments(resultado: dict[str, Any]) -> list[dict[str, Any]]:
    """Segments do WhisperX → shape do banco: inicio/fim/texto (+speaker se houver)."""
    segments: list[dict[str, Any]] = []
    for s in resultado["segments"]:
        segmento: dict[str, Any] = {
            "inicio": float(s["start"]),
            "fim": float(s["end"]),
            "texto": str(s["text"]).strip(),
        }
        if "speaker" in s:
            segmento["speaker"] = s["speaker"]
        segments.append(segmento)
    return segments


def importar_resultado(
    engine: sa.Engine, media_asset_id: int, resultado: dict[str, Any], modelo: str
) -> bool:
    """Grava a transcrição (idempotente por versão) e marca o asset transcrito.

    Devolve True quando a linha é nova; False quando aquela versão já existia.
    """
    segments = montar_segments(resultado)
    diarizado = any("speaker" in s for s in segments)
    texto = "\n".join(s["texto"] for s in segments if s["texto"])
    with Session(engine) as sessao, sessao.begin():
        inserido = sessao.execute(
            insert(Transcript)
            .values(
                media_asset_id=media_asset_id,
                document_id=None,
                origem="propria",
                modelo_transcricao=modelo,
                versao_pipeline=versao_pipeline(modelo, diarizado),
                texto=texto,
                segments=segments,
                diarizado=diarizado,
                fonte_degradada=False,
                criado_em=datetime.now(tz=UTC),
            )
            .on_conflict_do_nothing(
                index_elements=[Transcript.media_asset_id, Transcript.versao_pipeline]
            )
            .returning(Transcript.id)
        ).scalar_one_or_none()
        sessao.execute(
            sa.update(MediaAsset).where(MediaAsset.id == media_asset_id).values(status="transcrito")
        )
        resolver_carta_dlq(sessao, JOB_TRANSCREVER_CALLS, str(media_asset_id))
    return inserido is not None


def registrar_falha_transcricao(engine: sa.Engine, media_asset_id: int, erro: Exception) -> None:
    """Falha vira carta; o status do asset fica 'baixado' (a falha é da transcrição)."""
    with Session(engine) as sessao, sessao.begin():
        registrar_carta_dlq(sessao, JOB_TRANSCREVER_CALLS, str(media_asset_id), str(erro))


def pendentes_transcricao(
    engine: sa.Engine, versao_vigente: str, *, reprocessar_falhas: bool = False
) -> Sequence[sa.Row[tuple[int, str | None, str | None]]]:
    """Assets baixados sem transcript na versão vigente e sem carta aberta.

    A versão diarizada conta como vigente também: quem já foi transcrito com
    diarização não volta para a fila da versão sem speakers.
    """
    ja_transcritos = sa.select(Transcript.media_asset_id).where(
        Transcript.versao_pipeline.in_([versao_vigente, versao_vigente + SUFIXO_DIARIZACAO])
    )
    com_carta = sa.select(sa.cast(DeadLetter.referencia, sa.Integer)).where(
        DeadLetter.job == JOB_TRANSCREVER_CALLS, DeadLetter.resolvido_em.is_(None)
    )
    consulta = (
        sa.select(MediaAsset.id, MediaAsset.raw_path, MediaAsset.idioma)
        .where(
            MediaAsset.status.in_(("baixado", "transcrito")),
            MediaAsset.raw_path.is_not(None),
            MediaAsset.id.not_in(ja_transcritos),
        )
        .order_by(MediaAsset.id)
    )
    if not reprocessar_falhas:
        consulta = consulta.where(MediaAsset.id.not_in(com_carta))
    with engine.connect() as conn:
        return conn.execute(consulta).all()


def exportar_manifesto(
    engine: sa.Engine, raiz: Path, destino: Path, *, limite: int | None = None
) -> int:
    """Copia os áudios pendentes + manifest.json para o worker (que roda sem banco)."""
    destino.mkdir(parents=True, exist_ok=True)
    pendentes = pendentes_transcricao(engine, versao_pipeline(MODELO_PINADO, False))
    if limite is not None:
        pendentes = pendentes[:limite]
    manifesto = []
    for asset in pendentes:
        origem = raiz / str(asset.raw_path)
        shutil.copy2(origem, destino / origem.name)
        manifesto.append(
            {
                "media_asset_id": asset.id,
                "arquivo": origem.name,
                "idioma": asset.idioma or "pt",
            }
        )
    (destino / "manifest.json").write_text(
        json.dumps({"modelo": MODELO_PINADO, "itens": manifesto}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return len(manifesto)


def importar_diretorio(engine: sa.Engine, origem: Path) -> ResultadoTranscricao:
    """Importa os .json.gz do worker: {media_asset_id, modelo, resultado} | {erro}."""
    with registrar_execucao(engine, JOB_TRANSCREVER_CALLS) as execucao:
        transcritos = ja_existiam = falhas = 0
        for arquivo in sorted(origem.glob("*.json.gz")):
            with gzip.open(arquivo, "rt", encoding="utf-8") as f:
                dados = json.load(f)
            asset_id = int(dados["media_asset_id"])
            if dados.get("erro"):
                falhas += 1
                registrar_falha_transcricao(engine, asset_id, RuntimeError(dados["erro"]))
                continue
            if importar_resultado(engine, asset_id, dados["resultado"], dados["modelo"]):
                transcritos += 1
            else:
                ja_existiam += 1
        execucao.docs_processados = transcritos
        anomalias = {"falhas_transcricao": falhas}
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoTranscricao(transcritos, ja_existiam, falhas)


def rodar_worker(
    entrada: Path, saida: Path, *, device: str, hf_token: str | None, ffmpeg_dir: Path | None
) -> None:
    """Dispara o worker no env isolado (uv resolve o torch ~2.8 que o whisperx pina)."""
    import os
    import sys

    comando = [
        "uv",
        "run",
        "--no-project",
        "--with",
        WHISPERX_PINADO,
    ]
    if device == "cuda" and sys.platform == "win32":
        # wheels do PyPI no Windows são CPU-only; a RTX 5080 (validada 2026-07-13)
        # exige as builds cu128 do index da PyTorch
        comando += [
            "--with",
            "torch==2.8.0+cu128",
            "--with",
            "torchaudio==2.8.0+cu128",
            "--with",
            "torchvision==0.23.0+cu128",
            "--index",
            "https://download.pytorch.org/whl/cu128",
            "--index-strategy",
            "unsafe-best-match",
        ]
    comando += [
        "python",
        str(WORKER),
        "--entrada",
        str(entrada),
        "--saida",
        str(saida),
        "--device",
        device,
    ]
    if hf_token:
        comando += ["--hf-token", hf_token]
    ambiente = dict(os.environ)
    ambiente["HF_HUB_DISABLE_SYMLINKS"] = "1"  # Windows sem Developer Mode (achado da Fase 0)
    ambiente["PYTHONIOENCODING"] = "utf-8"
    if ffmpeg_dir is not None:
        ambiente["PATH"] = f"{ffmpeg_dir}{os.pathsep}{ambiente['PATH']}"
    subprocess.run(comando, check=True, env=ambiente)


def transcrever_localmente(
    engine: sa.Engine,
    raiz: Path,
    *,
    limite: int | None,
    device: str,
    settings: Settings,
) -> ResultadoTranscricao:
    """Exporta pendentes → worker local (GPU/CPU) → importa. Tudo numa chamada."""
    with tempfile.TemporaryDirectory(prefix="transcricao_") as tmp:
        entrada = Path(tmp) / "entrada"
        saida = Path(tmp) / "saida"
        n = exportar_manifesto(engine, raiz, entrada, limite=limite)
        if not n:
            return ResultadoTranscricao(0, 0, 0)
        rodar_worker(
            entrada,
            saida,
            device=device,
            hf_token=settings.huggingface_token,
            ffmpeg_dir=settings.ffmpeg_dir,
        )
        return importar_diretorio(engine, saida)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Transcrição de calls (Etapa 7)")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--exportar-manifesto", metavar="DIR")
    grupo.add_argument("--importar", metavar="DIR")
    grupo.add_argument("--local", action="store_true")
    parser.add_argument("--limite", type=int, default=None)
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args(argv)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    try:
        if args.exportar_manifesto:
            n = exportar_manifesto(
                engine,
                settings.raw_storage_dir,
                Path(args.exportar_manifesto),
                limite=args.limite,
            )
            print(f"manifesto: {n} áudios pendentes exportados para {args.exportar_manifesto}")
        elif args.importar:
            r = importar_diretorio(engine, Path(args.importar))
            print(
                f"import: {r.transcritos} transcritos, {r.ja_existiam} já existiam, "
                f"{r.falhas} falhas (dlq)"
            )
        else:
            r = transcrever_localmente(
                engine,
                settings.raw_storage_dir,
                limite=args.limite,
                device=args.device,
                settings=settings,
            )
            print(
                f"local: {r.transcritos} transcritos, {r.ja_existiam} já existiam, "
                f"{r.falhas} falhas (dlq)"
            )
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
