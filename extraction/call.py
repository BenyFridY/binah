"""Extração de call transcrita (Etapa 8) — a parte que é CÓDIGO, não LLM.

Tudo aqui é determinístico (§14: LLM nunca faz trabalho que código faz
melhor): tipo do evento vem do TÍTULO, fonte degradada vem da DIARIZAÇÃO,
timestamp da citação vem dos SEGMENTS, e a divergência entre passadas é
comparação de campos. O prompt com a rubrica ancorada (§7.2) entra neste
módulo quando o Beny aprovar a rubrica v1 — `versao_pipeline` nomeia
prompt+modelo (§7.4) e muda junto com ela.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pydantic

from extraction.citacao import TrechoNaoEncontrado, localizar_span
from extraction.fato_relevante import TENTATIVAS, ExtracaoInvalida
from extraction.schemas import (
    ExtracaoCall,
    GuidanceCallLocalizado,
    ParQALocalizado,
    RedFlagCandidataLocalizada,
    RespostaCall,
    TomSpeakerLocalizado,
    TrechoCall,
)

SCHEMA_TYPE_CALL = "call"
SCHEMA_VERSAO_CALL = 1
VERSAO_PROMPT_CALL = "call-v1"

# Call de resultados tem operador + ≥2 executivos + analistas: nas 50 calls
# limpas do corpus a diarização acha 8-16 vozes. Menos de 6 é faixa de
# tradução simultânea (Vale: 2-3 vozes de intérprete cobrem CEO+CFO+VPs) ou
# diarização colapsada (Iguatemi 4T24: 1 voz com ~98% da fala) — o tom medido
# não seria do executivo. Achado real da Fase 0 de 2026-07-13.
MINIMO_VOZES_CALL = 6

# §7.2 self-consistency: |Δdim| ≥ 2 é leitura instável da régua (Δ=1 é ruído
# esperado de escala ordinal); ≥1/3 dos pares de Q&A mudando de tipo idem.
DELTA_DIM_INCERTO = 2
FRACAO_QA_INCERTO = 1 / 3

# Os 4 formatos reais de trimestre em título (§15.10): 1T25, 3T24 (pt);
# Q1 2026, 1Q26, Q4 25 (en). 4º trimestre cobre o ano fechado → call anual
# (§7.3: comparar tom preferencialmente com o mesmo tipo de evento).
_TRIMESTRE_TITULO = re.compile(r"\b([1-4])T\d{2}\b|\b([1-4])Q\s?\d{2,4}\b|\bQ([1-4])\s?\d{2,4}\b")


def derivar_event_type(titulo: str | None) -> str:
    """tri | anual | extraordinaria — do título, por código (§12.2)."""
    encontrado = _TRIMESTRE_TITULO.search(titulo or "")
    if encontrado is None:
        return "extraordinaria"
    trimestre = next(g for g in encontrado.groups() if g)
    return "anual" if trimestre == "4" else "tri"


def tom_fonte_degradada(segments: list[dict[str, Any]]) -> bool:
    """Menos de MINIMO_VOZES_CALL vozes distintas na diarização → tom degradado."""
    vozes = {s.get("speaker") for s in segments if s.get("speaker")}
    return len(vozes) < MINIMO_VOZES_CALL


def localizar_trecho_call(texto: str, segments: list[dict[str, Any]], citacao: str) -> TrechoCall:
    """Citação literal → span no texto do transcript → timestamp do segment.

    O texto do transcript é "\\n".join dos segments não-vazios (contrato de
    parsing.transcrever_calls.importar_resultado); o timestamp vem do segment
    onde o span COMEÇA, por offsets acumulados. Citação que atravessa a
    fronteira de segments ancora no primeiro — é onde a fala começa no áudio.
    """
    inicio, fim = localizar_span(texto, citacao)
    acumulado = 0
    for segmento in segments:
        parte = segmento["texto"]
        if not parte:
            continue  # segment vazio não entra no texto (mesmo filtro do import)
        if inicio < acumulado + len(parte):
            return TrechoCall(
                texto=texto[inicio:fim], timestamp_inicio_seg=float(segmento["inicio"])
            )
        acumulado += len(parte) + 1  # +1 do "\n" separador
    raise AssertionError("span localizado fora dos segments — texto e segments divergem")


def montar_extracao_call(
    resposta: RespostaCall, texto: str, segments: list[dict[str, Any]]
) -> ExtracaoCall:
    """Valida TODA citação da resposta contra o transcript e deriva timestamps.

    Qualquer trecho inventado levanta TrechoNaoEncontrado — quem chama trata
    como falha de validação (§14: retry 1x → DLQ).
    """

    def achar(citacao: str) -> TrechoCall:
        return localizar_trecho_call(texto, segments, citacao)

    return ExtracaoCall(
        participantes=resposta.participantes,
        guidances=[
            GuidanceCallLocalizado(
                metrica=g.metrica, valor=g.valor, prazo=g.prazo, trecho=achar(g.trecho)
            )
            for g in resposta.guidances
        ],
        qa=[
            ParQALocalizado(
                pergunta=q.pergunta,
                tema=q.tema,
                resposta_tipo=q.resposta_tipo,
                trecho=achar(q.trecho),
            )
            for q in resposta.qa
        ],
        tom_por_speaker=[
            TomSpeakerLocalizado(
                speaker_label=t.speaker_label,
                dim_confianca=t.dim_confianca,
                dim_hedging=t.dim_hedging,
                dim_evasao=t.dim_evasao,
                dim_especificidade=t.dim_especificidade,
                justificativa=t.justificativa,
                trecho=achar(t.trecho),
            )
            for t in resposta.tom_por_speaker
        ],
        mencoes_alavancagem=[achar(m) for m in resposta.mencoes_alavancagem],
        red_flags_candidatas=[
            RedFlagCandidataLocalizada(
                tipo=r.tipo, justificativa=r.justificativa, trecho=achar(r.trecho)
            )
            for r in resposta.red_flags_candidatas
        ],
    )


@dataclass(frozen=True)
class DivergenciaTom:
    """Resultado da self-consistency entre as duas passadas (§7.2)."""

    divergente: bool
    speakers_incertos: frozenset[str]
    qa_divergente: bool  # a LEITURA do Q&A mudou → todo score da call é incerto


def divergem_call(a: RespostaCall, b: RespostaCall) -> DivergenciaTom:
    """Leituras instáveis entre passadas, por CÓDIGO: |Δdim| ≥ 2 em qualquer
    dimensão do speaker OU resposta_tipo diferente em ≥1/3 dos pares de Q&A.
    Speaker/par presente numa passada só também é instabilidade."""
    dims_a = {t.speaker_label: t for t in a.tom_por_speaker}
    dims_b = {t.speaker_label: t for t in b.tom_por_speaker}
    incertos = set(dims_a.keys() ^ dims_b.keys())
    for speaker in dims_a.keys() & dims_b.keys():
        tom_a, tom_b = dims_a[speaker], dims_b[speaker]
        deltas = (
            abs(tom_a.dim_confianca - tom_b.dim_confianca),
            abs(tom_a.dim_hedging - tom_b.dim_hedging),
            abs(tom_a.dim_evasao - tom_b.dim_evasao),
            abs(tom_a.dim_especificidade - tom_b.dim_especificidade),
        )
        if max(deltas) >= DELTA_DIM_INCERTO:
            incertos.add(speaker)

    qa_divergente = False
    total_pares = max(len(a.qa), len(b.qa))
    if total_pares:
        diferentes = abs(len(a.qa) - len(b.qa)) + sum(
            1
            for par_a, par_b in zip(a.qa, b.qa, strict=False)
            if par_a.resposta_tipo != par_b.resposta_tipo
        )
        qa_divergente = diferentes / total_pares >= FRACAO_QA_INCERTO

    return DivergenciaTom(
        divergente=bool(incertos) or qa_divergente,
        speakers_incertos=frozenset(incertos),
        qa_divergente=qa_divergente,
    )


def versao_pipeline_call(modelo: str) -> str:
    """§7.4: prompt nomeado + modelo fixado — nada muda de régua sem trocar isto."""
    return f"{VERSAO_PROMPT_CALL}/{modelo}"


def formatar_transcript_prompt(segments: list[dict[str, Any]]) -> str:
    """O transcript como o LLM vê: `[h:mm:ss] SPEAKER_XX: fala` por segment.

    O prefixo é navegação (o prompt manda citar só a FALA, verbatim); a
    validação da citação roda contra o texto CRU do transcript, nunca contra
    esta visão formatada.
    """

    def hms(segundos: float) -> str:
        minutos, seg = divmod(int(segundos), 60)
        horas, minutos = divmod(minutos, 60)
        return f"{horas}:{minutos:02d}:{seg:02d}" if horas else f"{minutos:02d}:{seg:02d}"

    return "\n".join(
        f"[{hms(s['inicio'])}] {s.get('speaker') or '???'}: {s['texto']}"
        for s in segments
        if s["texto"]
    )


@dataclass(frozen=True)
class RespostaCallComUso:
    resposta: RespostaCall
    tokens_entrada: int
    tokens_saida: int


@dataclass(frozen=True)
class ResultadoExtracaoCall:
    """Uma passada validada: a resposta crua (p/ divergência) e o payload
    localizado (p/ gravação), com o custo real de todas as tentativas."""

    resposta: RespostaCall
    extracao: ExtracaoCall
    tokens_entrada: int
    tokens_saida: int


def extrair_call(
    chamar: Callable[[], RespostaCallComUso],
    texto: str,
    segments: list[dict[str, Any]],
) -> ResultadoExtracaoCall:
    """Uma passada com retry 1x (§14); os testes injetam `chamar`, o job usa a API."""
    entrada = saida = 0
    ultima_falha: Exception | None = None
    for _ in range(TENTATIVAS):
        try:
            resposta = chamar()
        except pydantic.ValidationError as excecao:
            ultima_falha = excecao
            continue
        entrada += resposta.tokens_entrada
        saida += resposta.tokens_saida
        try:
            extracao = montar_extracao_call(resposta.resposta, texto, segments)
        except TrechoNaoEncontrado as excecao:
            ultima_falha = excecao
            continue
        return ResultadoExtracaoCall(resposta.resposta, extracao, entrada, saida)
    raise ExtracaoInvalida(
        str(ultima_falha), tokens_entrada=entrada, tokens_saida=saida
    ) from ultima_falha


@dataclass(frozen=True)
class ToneScoreDerivado:
    """Uma linha de tone_scores derivada POR CÓDIGO da passada 1 (§12.2)."""

    speaker: str  # nome mapeado via participantes; senão o rótulo da diarização
    speaker_label: str
    dim_confianca: int
    dim_hedging: int
    dim_evasao: int
    dim_especificidade: int
    incerto: bool


def derivar_tone_scores(
    extracao_p1: ExtracaoCall, divergencia: DivergenciaTom
) -> list[ToneScoreDerivado]:
    """Dims da PASSADA 1; `incerto` marca a instabilidade entre passadas (§7.2):
    o speaker cujas dims oscilaram ≥2 OU a call inteira quando a leitura do
    Q&A mudou. Rótulo duplicado no tom_por_speaker: o primeiro vence (unique
    do banco protege de resto)."""
    nomes = {p.speaker_label: p.nome for p in extracao_p1.participantes if p.speaker_label}
    derivados: list[ToneScoreDerivado] = []
    vistos: set[str] = set()
    for tom in extracao_p1.tom_por_speaker:
        if tom.speaker_label in vistos:
            continue
        vistos.add(tom.speaker_label)
        derivados.append(
            ToneScoreDerivado(
                speaker=nomes.get(tom.speaker_label) or tom.speaker_label,
                speaker_label=tom.speaker_label,
                dim_confianca=tom.dim_confianca,
                dim_hedging=tom.dim_hedging,
                dim_evasao=tom.dim_evasao,
                dim_especificidade=tom.dim_especificidade,
                incerto=tom.speaker_label in divergencia.speakers_incertos
                or divergencia.qa_divergente,
            )
        )
    return derivados
