"""Worker de transcrição WhisperX — roda FORA do venv do projeto, sem banco.

Padrão da Etapa 5 (RunPod burst, memória runpod-burst-parsing): o worker só vê
arquivos — lê `manifest.json` + áudios num diretório de entrada e grava um
`{media_asset_id}.json.gz` por item no diretório de saída ({media_asset_id,
modelo, resultado} em sucesso; {media_asset_id, erro} em falha). O laptop
importa com `uv run python -m parsing.transcrever_calls --importar DIR` — a
senha do Postgres nunca sai da máquina.

O ambiente é isolado porque o whisperx pina torch ~2.8 e o venv do projeto usa
torch 2.13/cu130 (RTX 5080, Docling) — versões incompatíveis por design, cada
motor com o seu env:

    uv run --no-project --with whisperx==3.8.6 python infra/worker_transcricao.py \
        --entrada DIR --saida DIR [--device cuda] [--hf-token TOK] [--limite N]

Os modelos são carregados UMA vez e reusados (itens agrupados por idioma):
carregar large-v3 + alinhador + pyannote a cada item fragmentava a VRAM e
estourou OOM na 4ª call com diarização em GPU de 16 GB (visto em 2026-07-13).
Retomável: itens com saída já gravada são pulados (re-rodar não repete GPU).
Diarização (pyannote community-1) só com --hf-token; sem ele diarizado=false e
a passada diarizada futura convive como versao_pipeline nova (§7.4).
"""

from __future__ import annotations

import argparse
import gzip
import json
import time
import traceback
from pathlib import Path
from typing import Any

MODELO_PADRAO = "large-v3"  # pinado (§7.4) — o mesmo do parsing/transcrever_calls.py
# Pinado explícito (§7.4), nunca o default silencioso do whisperx: o pyannote 4
# aposentou o 3.1 e o redireciona p/ community-1 — a régua (+pyannote-community-1)
# nomeia o modelo realmente usado.
MODELO_DIARIZACAO = "pyannote/speaker-diarization-community-1"


class Motores:
    """Modelos carregados uma vez por (device, idioma) e reusados item a item."""

    def __init__(self, modelo: str, device: str, compute_type: str, hf_token: str | None):
        import whisperx  # type: ignore[import-not-found]  # só existe no env do worker

        self._wx = whisperx
        self._modelo = modelo
        self._device = device
        self._compute_type = compute_type
        self._idioma: str | None = None
        self._asr: Any = None
        self._alinhador: Any = None
        self._metadados: Any = None
        self._diarizador: Any = None
        if hf_token:
            # whisperx 3.8.6: submódulo fora do __init__ e argumento `token`
            # (a API antiga use_auth_token morreu — visto em 2026-07-13)
            from whisperx import diarize

            self._assign = diarize.assign_word_speakers
            self._diarizador = diarize.DiarizationPipeline(
                model_name=MODELO_DIARIZACAO, token=hf_token, device=device
            )

    def preparar_idioma(self, idioma: str) -> None:
        """Troca de idioma recarrega ASR+alinhador (itens vêm agrupados p/ isso ser raro)."""
        if idioma == self._idioma:
            return
        self._asr = self._alinhador = self._metadados = None
        self._liberar_vram()
        self._asr = self._wx.load_model(
            self._modelo, self._device, compute_type=self._compute_type, language=idioma
        )
        self._alinhador, self._metadados = self._wx.load_align_model(
            language_code=idioma, device=self._device
        )
        self._idioma = idioma

    def transcrever(self, caminho: Path, batch_size: int) -> dict[str, Any]:
        audio = self._wx.load_audio(str(caminho))
        resultado: dict[str, Any] = self._asr.transcribe(audio, batch_size=batch_size)
        resultado = self._wx.align(
            resultado["segments"],
            self._alinhador,
            self._metadados,
            audio,
            self._device,
            return_char_alignments=False,
        )
        if self._diarizador is not None:
            resultado = self._assign(self._diarizador(audio), resultado)
        del audio
        self._liberar_vram()
        return resultado

    def _liberar_vram(self) -> None:
        import gc

        import torch

        gc.collect()
        if self._device == "cuda":
            torch.cuda.empty_cache()


def main() -> int:
    parser = argparse.ArgumentParser(description="Worker de transcrição (sem banco)")
    parser.add_argument("--entrada", required=True, type=Path)
    parser.add_argument("--saida", required=True, type=Path)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--compute-type", default=None, help="padrão: float16 em cuda, int8 em cpu")
    parser.add_argument("--hf-token", default=None)
    parser.add_argument("--limite", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=8)
    args = parser.parse_args()

    compute_type = args.compute_type or ("float16" if args.device == "cuda" else "int8")
    manifesto = json.loads((args.entrada / "manifest.json").read_text(encoding="utf-8"))
    modelo = manifesto.get("modelo", MODELO_PADRAO)
    args.saida.mkdir(parents=True, exist_ok=True)

    # agrupados por idioma: trocar ASR/alinhador é caro (recarga de modelo na VRAM)
    itens = sorted(manifesto["itens"], key=lambda i: i.get("idioma") or "pt")
    itens = itens[: args.limite]
    motores = Motores(modelo, args.device, compute_type, args.hf_token)
    feitos = pulados = falhas = 0
    for item in itens:
        destino = args.saida / f"{item['media_asset_id']}.json.gz"
        if destino.exists():  # retomável: nunca repete GPU já paga
            pulados += 1
            continue
        inicio = time.time()
        try:
            motores.preparar_idioma(item.get("idioma") or "pt")
            resultado = motores.transcrever(args.entrada / item["arquivo"], args.batch_size)
            corpo = {
                "media_asset_id": item["media_asset_id"],
                "modelo": modelo,
                "resultado": resultado,
            }
            feitos += 1
        except Exception:
            corpo = {"media_asset_id": item["media_asset_id"], "erro": traceback.format_exc()}
            falhas += 1
        with gzip.open(destino, "wt", encoding="utf-8") as f:
            json.dump(corpo, f, ensure_ascii=False)
        print(
            f"[{feitos + pulados + falhas}/{len(itens)}] {item['arquivo']} "
            f"({time.time() - inicio:.0f}s){' ERRO' if 'erro' in corpo else ''}",
            flush=True,
        )
    print(f"worker: {feitos} transcritos, {pulados} pulados, {falhas} falhas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
