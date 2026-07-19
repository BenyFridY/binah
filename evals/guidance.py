"""Eval do golden de guidance (§7.1) — regressão de prompt/modelo/schema (P3.3a).

Roda a estruturação REAL (dupla passada, modelo pinado do Settings) nas promessas
do golden (`evals/golden/guidance/*.promessa.json`, auto-contidas) e compara com a
baseline validada (`*.esperado.json`, snapshot da produção via construir_golden).
O foco é a ESTRUTURAÇÃO (trabalho do LLM); o confronto com o realizado é código
determinístico e tem testes próprios (signals/guidance.py).

Métricas: acurácia de conta_mapeavel (taxonomia fechada §13), acurácia da
estrutura completa (direcao+unidade+valores+periodo) nos mapeáveis, e taxa de
divergência entre passadas.

Gate v0 (falha = exit 1): conta_mapeavel 100% (errar a conta é regressão) e
estrutura ≥ 90% nos mapeáveis. Regra do §7.1: nenhuma mudança de prompt/modelo/
schema entra sem este eval passar.

Uso:

    uv run python -m evals.guidance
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
from extraction.estruturar_promessas import PASSADAS, _custo_usd
from extraction.fato_relevante import ExtracaoInvalida
from extraction.guidance import (
    RespostaGuidance,
    chamador_api,
    divergem,
    estruturar_promessa,
    montar_conteudo,
)

GOLDEN = Path(__file__).parent / "golden" / "guidance"
LIMIAR_CONTA = 1.0  # taxonomia fechada: errar a conta num caso validado é regressão
LIMIAR_ESTRUTURA = 0.9  # direcao+unidade+valores+periodo nos mapeáveis
_TOL_VALOR = 1e-6


@dataclass(frozen=True)
class ResultadoCasoGuidance:
    promise_id: int
    empresa: str
    conta_ok: bool
    mapeavel: bool
    estrutura_ok: bool
    divergiu: bool
    detalhe: str


def _valores_ok(resposta: RespostaGuidance, esperado: dict[str, Any]) -> bool:
    def igual(a: float | None, b: float | None) -> bool:
        if a is None or b is None:
            return a is b or (a is None and b is None)
        return abs(a - b) <= _TOL_VALOR

    return (
        igual(resposta.valor_alvo, esperado.get("valor_alvo"))
        and igual(resposta.valor_min, esperado.get("valor_min"))
        and igual(resposta.valor_max, esperado.get("valor_max"))
    )


def _avaliar_caso(
    cliente: anthropic.Anthropic, modelo: str, promessa: dict[str, Any], esperado: dict[str, Any]
) -> tuple[ResultadoCasoGuidance, int, int]:
    promise_id, empresa = int(promessa["promise_id"]), str(promessa["empresa"])
    mapeavel = esperado["conta_mapeavel"] != "nao_mapeavel"
    conteudo = montar_conteudo(
        metrica=promessa["metrica"],
        texto_original=promessa["texto_original"],
        prazo_declarado=promessa.get("prazo_declarado"),
        periodo_origem=promessa["periodo_origem"],
    )
    chamar = chamador_api(cliente, modelo, conteudo)
    entrada = saida = 0
    passadas: list[RespostaGuidance] = []
    try:
        for _ in range(PASSADAS):
            resultado = estruturar_promessa(chamar)
            entrada += resultado.tokens_entrada
            saida += resultado.tokens_saida
            passadas.append(resultado.resposta)
    except ExtracaoInvalida as excecao:
        caso = ResultadoCasoGuidance(
            promise_id, empresa, False, mapeavel, False, False, f"FALHA: {excecao}"
        )
        return caso, entrada + excecao.tokens_entrada, saida + excecao.tokens_saida

    resposta = passadas[0]  # a régua avalia a 1ª passada; a 2ª mede estabilidade
    conta_ok = resposta.conta_mapeavel == esperado["conta_mapeavel"]
    estrutura_ok = conta_ok and (
        not mapeavel
        or (
            resposta.direcao == esperado.get("direcao")
            and resposta.unidade == esperado.get("unidade")
            and resposta.periodo_alvo == esperado.get("periodo_alvo")
            and _valores_ok(resposta, esperado)
        )
    )
    divergiu = divergem(passadas[0], passadas[1])
    detalhe = f"conta={resposta.conta_mapeavel} dir={resposta.direcao} un={resposta.unidade}"
    caso = ResultadoCasoGuidance(
        promise_id, empresa, conta_ok, mapeavel, estrutura_ok, divergiu, detalhe
    )
    return caso, entrada, saida


def main() -> int:
    settings = Settings()
    if not settings.anthropic_api_key:
        print("defina ANTHROPIC_API_KEY no .env para rodar o eval", file=sys.stderr)
        return 2
    modelo = settings.extraction_modelo
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    casos: list[ResultadoCasoGuidance] = []
    tokens_entrada = tokens_saida = 0
    for arquivo in sorted(GOLDEN.glob("*.promessa.json")):
        promessa = json.loads(arquivo.read_text(encoding="utf-8"))
        esperado = json.loads(
            (GOLDEN / f"{promessa['promise_id']}.esperado.json").read_text(encoding="utf-8")
        )
        caso, entrada, saida = _avaliar_caso(cliente, modelo, promessa, esperado)
        casos.append(caso)
        tokens_entrada += entrada
        tokens_saida += saida
        situacao = "ok" if caso.estrutura_ok else "ERRO"
        print(
            f"#{caso.promise_id} {caso.empresa:<14} {situacao:<5} {caso.detalhe}"
            f"{'  [divergiu]' if caso.divergiu else ''}"
        )

    total = len(casos)
    mapeaveis = [c for c in casos if c.mapeavel]
    acuracia_conta = sum(c.conta_ok for c in casos) / total
    acuracia_estrutura = (
        sum(c.estrutura_ok for c in mapeaveis) / len(mapeaveis) if mapeaveis else 1.0
    )
    divergencias = sum(c.divergiu for c in casos) / total
    custo = _custo_usd(modelo, tokens_entrada, tokens_saida)
    print(
        f"\ngolden {total} promessas ({len(mapeaveis)} mapeáveis) | conta {acuracia_conta:.0%} | "
        f"estrutura {acuracia_estrutura:.0%} | divergência {divergencias:.0%} | "
        f"custo US$ {custo or Decimal('0'):.4f}"
    )

    if acuracia_conta < LIMIAR_CONTA or acuracia_estrutura < LIMIAR_ESTRUTURA:
        print("EVAL REPROVADO — mudança de prompt/modelo/schema não pode entrar (§7.1)")
        return 1
    print("eval aprovado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
