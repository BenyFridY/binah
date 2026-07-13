"""Eval do mini golden de calls (§7.1) — regressão de prompt/modelo/schema (Etapa 8).

Roda a extração REAL (dupla passada, modelo pinado do Settings) nas calls do
golden (`evals/golden/calls/*.call.json`, auto-contidas) e compara com a
anotação humana (`*.esperado.json`). Métricas v0: concordância de tom
humano x máquina (% de notas dentro de ±1, por dimensão x speaker anotado),
acurácia de resposta_tipo em pares ancorados, participantes mapeados e taxa
de citação válida (por construção: extração que valida é 100% citada).

Gate v0 (falha = exit 1): tom ≥ 80% dentro de ±1 E citação 100% (as duas
passadas de toda call extraem válido). Regra do §7.1: nenhuma mudança de
prompt/modelo/schema entra sem este eval passar.

Uso:

    uv run python -m evals.call
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anthropic

from core.config import Settings
from extraction.call import (
    ResultadoExtracaoCall,
    chamador_api_call,
    divergem_call,
    extrair_call,
    formatar_transcript_prompt,
)
from extraction.extrair_calls import PASSADAS, _custo_usd
from extraction.fato_relevante import ExtracaoInvalida
from extraction.schemas import ExtracaoCall, ParQALocalizado, Participante, TomSpeakerLocalizado

GOLDEN = Path(__file__).parent / "golden" / "calls"
LIMIAR_TOM = 0.8  # §7.2: concordância humano x máquina dentro de ±1
DELTA_TOM_OK = 1  # ±1 numa escala ordinal de 5 pontos é concordância


@dataclass(frozen=True)
class ResultadoCasoCall:
    transcript_id: int
    empresa: str
    tom_acertos: int
    tom_total: int
    qa_acertos: int
    qa_total: int
    participantes_ok: int
    participantes_total: int
    citacao_ok: bool
    divergiu: bool
    detalhes: list[str]


def comparar_tom(
    esperado: dict[str, dict[str, int]], tom_modelo: list[TomSpeakerLocalizado]
) -> tuple[int, int, list[str]]:
    """Nota do modelo dentro de ±1 da humana, por dimensão x speaker anotado.
    Speaker anotado ausente na saída do modelo reprova as 4 dimensões dele."""
    por_label = {t.speaker_label: t for t in tom_modelo}
    acertos = total = 0
    detalhes: list[str] = []
    for label, dims in esperado.items():
        avaliado = por_label.get(label)
        for dimensao, nota_humana in dims.items():
            total += 1
            nota_modelo = getattr(avaliado, dimensao).nota if avaliado else None
            ok = nota_modelo is not None and abs(nota_modelo - nota_humana) <= DELTA_TOM_OK
            acertos += int(ok)
            detalhes.append(
                f"tom {label}.{dimensao}: humano={nota_humana} modelo={nota_modelo}"
                f"{'' if ok else '  <-- FORA de ±1'}"
            )
    return acertos, total, detalhes


def casar_qa(
    esperados: list[dict[str, Any]], qa_modelo: list[ParQALocalizado]
) -> tuple[int, int, list[str]]:
    """Cada par anotado procura o primeiro par do modelo cuja pergunta+tema+
    trecho contém alguma âncora (casefold). Par não encontrado conta como erro."""
    usados: set[int] = set()
    acertos = 0
    detalhes: list[str] = []
    for esperado in esperados:
        ancoras = [a.casefold() for a in esperado["ancoras"]]
        casado: tuple[int, ParQALocalizado] | None = None
        for indice, par in enumerate(qa_modelo):
            if indice in usados:
                continue
            campo = f"{par.pergunta} {par.tema} {par.trecho.texto}".casefold()
            if any(ancora in campo for ancora in ancoras):
                casado = (indice, par)
                break
        if casado is None:
            detalhes.append(f"qa {esperado['ancoras'][0]!r}: par NÃO encontrado na saída")
            continue
        usados.add(casado[0])
        tipo_modelo = casado[1].resposta_tipo.value
        ok = tipo_modelo == esperado["resposta_tipo"]
        acertos += int(ok)
        detalhes.append(
            f"qa {esperado['ancoras'][0]!r}: humano={esperado['resposta_tipo']} "
            f"modelo={tipo_modelo}{'' if ok else '  <-- DIVERGE'}"
        )
    return acertos, len(esperados), detalhes


def conferir_participantes(
    esperados: list[dict[str, str]], participantes: list[Participante]
) -> tuple[int, int, list[str]]:
    acertos = 0
    detalhes: list[str] = []
    for esperado in esperados:
        achado = next(
            (p for p in participantes if p.speaker_label == esperado["speaker_label"]), None
        )
        ok = (
            achado is not None
            and esperado["nome_contem"].casefold() in achado.nome.casefold()
            and esperado["cargo_contem"].casefold() in (achado.cargo or "").casefold()
        )
        acertos += int(ok)
        rotulo = f"{achado.nome} — {achado.cargo}" if achado else "AUSENTE"
        detalhes.append(
            f"participante {esperado['speaker_label']}: esperado ~{esperado['nome_contem']}"
            f"/{esperado['cargo_contem']}, modelo: {rotulo}{'' if ok else '  <-- FALHOU'}"
        )
    return acertos, len(esperados), detalhes


def avaliar_caso(
    doc: dict[str, Any], esperado: dict[str, Any], extracao_p1: ExtracaoCall, divergiu: bool
) -> ResultadoCasoCall:
    tom_acertos, tom_total, detalhes_tom = comparar_tom(
        esperado["tom_esperado"], extracao_p1.tom_por_speaker
    )
    qa_acertos, qa_total, detalhes_qa = casar_qa(esperado["qa_esperado"], extracao_p1.qa)
    p_ok, p_total, detalhes_p = conferir_participantes(
        esperado["participantes_esperados"], extracao_p1.participantes
    )
    return ResultadoCasoCall(
        transcript_id=doc["transcript_id"],
        empresa=doc["empresa"],
        tom_acertos=tom_acertos,
        tom_total=tom_total,
        qa_acertos=qa_acertos,
        qa_total=qa_total,
        participantes_ok=p_ok,
        participantes_total=p_total,
        citacao_ok=True,  # chegar aqui = as 2 passadas validaram toda citação
        divergiu=divergiu,
        detalhes=detalhes_tom + detalhes_qa + detalhes_p,
    )


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Eval do golden de calls (§7.1)")
    parser.add_argument(
        "--apenas",
        type=int,
        default=None,
        help="roda um único transcript_id (re-medição sem re-pagar o resto)",
    )
    argumentos = parser.parse_args()

    settings = Settings()
    if not settings.anthropic_api_key:
        print("defina ANTHROPIC_API_KEY no .env")
        return 2
    modelo = settings.extraction_modelo
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    saidas = GOLDEN / "saidas"  # respostas brutas p/ diagnóstico offline (gitignored)
    saidas.mkdir(exist_ok=True)

    casos: list[ResultadoCasoCall] = []
    tokens_entrada = tokens_saida = 0
    falhas_citacao = 0
    for arquivo in sorted(GOLDEN.glob("*.call.json")):
        doc = json.loads(arquivo.read_text(encoding="utf-8"))
        if argumentos.apenas is not None and doc["transcript_id"] != argumentos.apenas:
            continue
        esperado = json.loads(
            (GOLDEN / f"t{doc['transcript_id']}.esperado.json").read_text(encoding="utf-8")
        )
        chamar = chamador_api_call(cliente, modelo, formatar_transcript_prompt(doc["segments"]))
        passadas: list[ResultadoExtracaoCall] = []
        try:
            for _ in range(PASSADAS):
                passadas.append(extrair_call(chamar, doc["texto"], doc["segments"]))
        except ExtracaoInvalida as excecao:
            tokens_entrada += excecao.tokens_entrada
            tokens_saida += excecao.tokens_saida
            falhas_citacao += 1
            print(f"t{doc['transcript_id']} {doc['empresa']}: EXTRAÇÃO INVÁLIDA — {excecao}")
            continue
        for numero, passada in enumerate(passadas, start=1):
            (saidas / f"t{doc['transcript_id']}.p{numero}.json").write_text(
                json.dumps(passada.resposta.model_dump(mode="json"), ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
        tokens_entrada += sum(p.tokens_entrada for p in passadas)
        tokens_saida += sum(p.tokens_saida for p in passadas)
        divergiu = divergem_call(passadas[0].resposta, passadas[1].resposta).divergente
        caso = avaliar_caso(doc, esperado, passadas[0].extracao, divergiu)
        casos.append(caso)
        print(f"\n=== t{caso.transcript_id} {caso.empresa} (divergiu={caso.divergiu}) ===")
        for linha in caso.detalhes:
            print(f"  {linha}")

    tom_acertos = sum(c.tom_acertos for c in casos)
    tom_total = sum(c.tom_total for c in casos)
    qa_acertos = sum(c.qa_acertos for c in casos)
    qa_total = sum(c.qa_total for c in casos)
    p_ok = sum(c.participantes_ok for c in casos)
    p_total = sum(c.participantes_total for c in casos)
    custo = _custo_usd(modelo, tokens_entrada, tokens_saida)

    taxa_tom = tom_acertos / tom_total if tom_total else 0.0
    citacao_100 = falhas_citacao == 0 and bool(casos)
    print("\n================ RESUMO ================")
    print(
        f"tom dentro de ±1 : {tom_acertos}/{tom_total} = {taxa_tom:.0%} (gate ≥ {LIMIAR_TOM:.0%})"
    )
    print(f"resposta_tipo    : {qa_acertos}/{qa_total}")
    print(f"participantes    : {p_ok}/{p_total}")
    print(f"citação válida   : {'100%' if citacao_100 else f'FALHOU em {falhas_citacao} call(s)'}")
    print(f"divergência entre passadas: {sum(c.divergiu for c in casos)}/{len(casos)} calls")
    print(f"custo: US$ {custo:.4f} ({tokens_entrada} in / {tokens_saida} out)")

    aprovado = taxa_tom >= LIMIAR_TOM and citacao_100
    print(f"\nGATE: {'APROVADO' if aprovado else 'REPROVADO'}")
    return 0 if aprovado else 1


if __name__ == "__main__":
    sys.exit(main())
