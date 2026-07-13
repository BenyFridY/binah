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

Retomável: itens com saída já gravada são pulados (re-rodar não repete GPU).
Diarização (pyannote 3.1) só com --hf-token; sem ele diarizado=false e a
passada diarizada futura convive como versao_pipeline nova (§7.4).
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


def transcrever(
    caminho: Path,
    modelo: str,
    device: str,
    compute_type: str,
    hf_token: str | None,
    idioma: str,
) -> dict[str, Any]:
    import whisperx  # type: ignore[import-not-found]  # só existe no env do worker

    audio = whisperx.load_audio(str(caminho))
    asr = whisperx.load_model(modelo, device, compute_type=compute_type, language=idioma)
    resultado: dict[str, Any] = asr.transcribe(audio, batch_size=8)
    alinhador, metadados = whisperx.load_align_model(language_code=idioma, device=device)
    resultado = whisperx.align(
        resultado["segments"], alinhador, metadados, audio, device, return_char_alignments=False
    )
    if hf_token:
        # whisperx 3.8.6: o submódulo não é importado no __init__ e o argumento
        # chama-se `token` (a API antiga `use_auth_token` morreu — visto em 2026-07-13)
        from whisperx import diarize

        diarizador = diarize.DiarizationPipeline(
            model_name=MODELO_DIARIZACAO, token=hf_token, device=device
        )
        resultado = diarize.assign_word_speakers(diarizador(audio), resultado)
    return resultado


def main() -> int:
    parser = argparse.ArgumentParser(description="Worker de transcrição (sem banco)")
    parser.add_argument("--entrada", required=True, type=Path)
    parser.add_argument("--saida", required=True, type=Path)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--compute-type", default=None, help="padrão: float16 em cuda, int8 em cpu")
    parser.add_argument("--hf-token", default=None)
    parser.add_argument("--limite", type=int, default=None)
    args = parser.parse_args()

    compute_type = args.compute_type or ("float16" if args.device == "cuda" else "int8")
    manifesto = json.loads((args.entrada / "manifest.json").read_text(encoding="utf-8"))
    modelo = manifesto.get("modelo", MODELO_PADRAO)
    args.saida.mkdir(parents=True, exist_ok=True)

    itens = manifesto["itens"][: args.limite]
    feitos = pulados = falhas = 0
    for item in itens:
        destino = args.saida / f"{item['media_asset_id']}.json.gz"
        if destino.exists():  # retomável: nunca repete GPU já paga
            pulados += 1
            continue
        inicio = time.time()
        try:
            resultado = transcrever(
                args.entrada / item["arquivo"],
                modelo=modelo,
                device=args.device,
                compute_type=compute_type,
                hf_token=args.hf_token,
                idioma=item.get("idioma") or "pt",
            )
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
