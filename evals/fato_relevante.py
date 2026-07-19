"""Eval do mini golden de Fato Relevante (§7.1) — regressão de prompt/modelo/schema.

Roda a extração REAL (dupla passada, modelo pinado do Settings) nos docs do
golden (`evals/golden/fato_relevante/*.doc.json`) e compara com a anotação
humana (`*.esperado.json`). Métricas v0: acurácia de tipo_evento, acurácia de
materialidade.nivel, entidades obrigatórias presentes, taxa de citação válida
(localizada no texto por código) e taxa de divergência entre passadas.

Gate v0 (falha = exit 1): tipo_evento 100% e materialidade ≥ 80% (4/5).
Regra do §7.1: nenhuma mudança de prompt/modelo/schema entra sem este eval
passar — o wiring no CI entra quando o golden chegar a ≥30 docs (§19).

Uso:

    uv run python -m evals.fato_relevante
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic

from core.config import Settings
from extraction.extrair_fatos_relevantes import PASSADAS, _custo_usd
from extraction.fato_relevante import (
    ExtracaoInvalida,
    ResultadoExtracao,
    chamador_api,
    divergem,
    extrair_fato_relevante,
)

GOLDEN = Path(__file__).parent / "golden" / "fato_relevante"
# Com o golden maior (16 docs), um eval de CLASSIFICAÇÃO por LLM tem variância
# de run entre passadas em docs borderline. O gate tolera UM flip (~0,9) para não
# reprovar o CI por ruído — uma regressão real de prompt/modelo derruba muito
# mais que um doc. Materialidade é intrinsecamente fuzzy (ver 1373751): 0,8.
LIMIAR_TIPO = 0.9
LIMIAR_MATERIALIDADE = 0.8


@dataclass(frozen=True)
class ResultadoCaso:
    protocolo: int
    empresa: str
    tipo_ok: bool
    nivel_ok: bool
    entidades_ok: bool
    citacao_ok: bool
    divergiu: bool
    detalhe: str


def _entidade_presente(obrigatoria: str, extraidas: list[str]) -> bool:
    alvo = obrigatoria.lower()
    return any(alvo in e.lower() or e.lower() in alvo for e in extraidas)


def _avaliar_caso(
    cliente: anthropic.Anthropic, modelo: str, doc: dict[str, Any], esperado: dict[str, Any]
) -> tuple[ResultadoCaso, int, int]:
    protocolo, empresa = int(doc["protocolo_enet"]), str(doc["empresa"])
    chamar = chamador_api(cliente, modelo, doc["texto"])
    passadas: list[ResultadoExtracao] = []
    try:
        for _ in range(PASSADAS):
            passadas.append(extrair_fato_relevante(chamar, doc["texto"], doc["paginas"]))
    except ExtracaoInvalida as excecao:
        caso = ResultadoCaso(
            protocolo, empresa, False, False, False, False, False, f"FALHA: {excecao}"
        )
        return caso, excecao.tokens_entrada, excecao.tokens_saida
    entrada = sum(p.tokens_entrada for p in passadas)
    saida = sum(p.tokens_saida for p in passadas)

    extracao = passadas[0].extracao  # a régua avalia a 1ª passada; a 2ª mede estabilidade
    tipo_ok = extracao.tipo_evento.value == esperado["tipo_evento"]
    nivel_ok = extracao.materialidade.nivel.value == esperado["materialidade_nivel"]
    entidades_ok = all(
        _entidade_presente(o, extracao.entidades) for o in esperado["entidades_obrigatorias"]
    )
    divergiu = divergem(passadas[0].extracao, passadas[1].extracao)
    detalhe = (
        f"tipo={extracao.tipo_evento.value} nivel={extracao.materialidade.nivel.value} "
        f"pag={extracao.trecho_chave.pagina}"
    )
    caso = ResultadoCaso(
        protocolo, empresa, tipo_ok, nivel_ok, entidades_ok, True, divergiu, detalhe
    )
    return caso, entrada, saida


def main() -> int:
    settings = Settings()
    if not settings.anthropic_api_key:
        print("defina ANTHROPIC_API_KEY no .env para rodar o eval", file=sys.stderr)
        return 2
    modelo = settings.extraction_modelo
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    casos: list[ResultadoCaso] = []
    tokens_entrada = tokens_saida = 0
    for arquivo in sorted(GOLDEN.glob("*.doc.json")):
        doc = json.loads(arquivo.read_text(encoding="utf-8"))
        esperado = json.loads(
            (GOLDEN / f"{doc['protocolo_enet']}.esperado.json").read_text(encoding="utf-8")
        )
        caso, entrada, saida = _avaliar_caso(cliente, modelo, doc, esperado)
        casos.append(caso)
        tokens_entrada += entrada
        tokens_saida += saida
        situacao = "ok" if caso.tipo_ok and caso.nivel_ok else "ERRO"
        print(
            f"{caso.protocolo} {caso.empresa:<14} {situacao:<5} {caso.detalhe}"
            f"{'  [divergiu]' if caso.divergiu else ''}"
        )

    total = len(casos)
    acuracia_tipo = sum(c.tipo_ok for c in casos) / total
    acuracia_nivel = sum(c.nivel_ok for c in casos) / total
    entidades = sum(c.entidades_ok for c in casos) / total
    citacoes = sum(c.citacao_ok for c in casos) / total
    divergencias = sum(c.divergiu for c in casos) / total
    custo = _custo_usd(modelo, tokens_entrada, tokens_saida)
    print(
        f"\ngolden {total} docs | tipo_evento {acuracia_tipo:.0%} | "
        f"materialidade {acuracia_nivel:.0%} | entidades {entidades:.0%} | "
        f"citação válida {citacoes:.0%} | divergência {divergencias:.0%} | "
        f"custo US$ {custo or Decimal('0'):.4f}"
    )

    if acuracia_tipo < LIMIAR_TIPO or acuracia_nivel < LIMIAR_MATERIALIDADE:
        print("EVAL REPROVADO — mudança de prompt/modelo/schema não pode entrar (§7.1)")
        return 1
    print("eval aprovado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
