"""Contratos Pydantic da extração (§14) — Fato Relevante (Etapa 6) e Call (Etapa 8).

Enums fechados e validação estrita (campo extra proibido): o LLM não inventa
categoria nem campo. Os `Resposta*` são o que a API devolve via structured
outputs — trechos vêm SEM página/timestamp de propósito: a citação é literal
e o endereço da prova (página no FR, timestamp na call) é derivado dos
offsets pelo CÓDIGO (LLM nunca faz trabalho que código faz melhor, §14). Os
`Extracao*` são o payload gravado em extractions, com a citação localizada e
endereçada. Mudar qualquer campo daqui é mudar o schema: incrementar o
SCHEMA_VERSAO correspondente e passar pelos evals (§7.1).
"""

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class TipoEventoFR(StrEnum):
    """Taxonomia fechada do §14, validada contra o corpus real em 2026-07-11.

    O universo IBrX-100 concentra ~65% dos FRs em `outro` (recompra,
    dividendos/JCP, debêntures, formador de mercado) — é o rotineiro que a
    materialidade baixa filtra; os buckets nomeados são os que disparam o
    alerta FATO_RELEVANTE_MATERIAL (§13.2).
    """

    MA = "ma"
    GUIDANCE = "guidance"
    RJ = "rj"
    EXECUTIVO = "executivo"
    AUDITOR = "auditor"
    INVESTIGACAO = "investigacao"
    OUTRO = "outro"


class NivelMaterialidade(StrEnum):
    ALTA = "alta"
    MEDIA = "media"
    BAIXA = "baixa"


class _Contrato(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClassificacaoMudanca(StrEnum):
    """Ciclo 9.2 (§14): o LLM só CLASSIFICA a mudança que o diff já detectou."""

    MATERIAL = "material"
    REDACIONAL = "redacional"


class ClassificacaoMudancaFator(_Contrato):
    """Veredito sobre UM fator alterado (hunks calculados por código)."""

    classificacao: ClassificacaoMudanca
    justificativa: str


class Materialidade(_Contrato):
    nivel: NivelMaterialidade
    justificativa: str


class RespostaFR(_Contrato):
    """O que o modelo devolve (structured outputs) — citação ainda sem página."""

    tipo_evento: TipoEventoFR
    resumo: str
    materialidade: Materialidade
    entidades: list[str]
    trecho_chave: str


class Trecho(_Contrato):
    """Citação verificada: texto localizado no documento + página derivada."""

    texto: str
    pagina: int


class ExtracaoFatoRelevante(_Contrato):
    """Payload gravado em extractions.payload — todo item citável (§14)."""

    tipo_evento: TipoEventoFR
    resumo: str
    materialidade: Materialidade
    entidades: list[str]
    trecho_chave: Trecho


# ------------------------------------------------------------ Call (Etapa 8)

# score da rubrica ancorada §7.2 — o CHECK do banco espelha esta faixa
Dim = Annotated[int, Field(ge=1, le=5)]


class RespostaTipoQA(StrEnum):
    """§14: a pergunta foi respondida, respondida em parte ou desviada."""

    DIRETA = "direta"
    PARCIAL = "parcial"
    EVASIVA = "evasiva"


class TipoRedFlagCall(StrEnum):
    """Taxonomia fechada §13.1 — candidatas que uma call consegue evidenciar.

    A detecção formal de cada red flag tem dono próprio (diff de FRE, rastreador
    de promessas, expected_documents...); aqui o LLM apenas APONTA candidatas com
    trecho, e as transversais (ex.: atraso de balanço) nunca nascem de call.
    """

    TROCA_AUDITOR = "troca_auditor"
    RESSALVA_AUDITOR = "ressalva_auditor"
    SAIDA_EXECUTIVO = "saida_executivo"
    REAPRESENTACAO = "reapresentacao"
    GUIDANCE_RETIRADO = "guidance_retirado"
    PROMESSA_ABANDONADA = "promessa_abandonada"
    EVASAO_QA_RECORRENTE = "evasao_qa_recorrente"
    LINGUAGEM_ALAVANCAGEM = "linguagem_alavancagem"
    MUDANCA_FATOR_RISCO = "mudanca_fator_risco"
    PARTES_RELACIONADAS = "partes_relacionadas"
    MUDANCA_POLITICA_CONTABIL = "mudanca_politica_contabil"


class Participante(_Contrato):
    """Quem fala pela empresa — mapeado da abertura da call ("estão presentes
    o senhor Ciro Neto, diretor-presidente...") e das trocas de palavra."""

    nome: str
    cargo: str | None
    speaker_label: str | None  # SPEAKER_XX da diarização, quando identificável


class GuidanceCall(_Contrato):
    metrica: str
    valor: str  # valor ou faixa COMO DITO ("550 milhões", "crescer dois dígitos")
    prazo: str | None
    trecho: str


class ParQA(_Contrato):
    pergunta: str
    tema: str
    resposta_tipo: RespostaTipoQA
    trecho: str


class AvaliacaoDimensao(_Contrato):
    """UMA dimensão da rubrica, avaliada de forma independente (anti-halo,
    rubrica v1.1): justificativa + citação + nota PRÓPRIAS.

    A ORDEM dos campos é deliberada (rationale-before-score): structured
    outputs geram na ordem do schema, e justificar ANTES de cravar a nota
    eleva a concordância juiz-humano de κ≈0,55 para ≈0,75 na literatura de
    LLM-as-judge (pesquisa de 2026-07-13).
    """

    justificativa: str
    trecho: str  # a citação que sustenta ESTA dimensão — validada contra o transcript
    nota: Dim


class TomSpeaker(_Contrato):
    """4 dimensões da rubrica §7.2 para UM porta-voz da empresa, na call inteira.

    Cada dimensão carrega evidência própria (rubrica v1.1, validada pelo Beny
    em 2026-07-13): o efeito halo — nota de uma dimensão contaminando a outra —
    é o maior viés documentado em avaliação multi-critério com LLM.
    """

    speaker_label: str
    confianca: AvaliacaoDimensao
    hedging: AvaliacaoDimensao
    evasao: AvaliacaoDimensao
    especificidade: AvaliacaoDimensao


class RedFlagCandidata(_Contrato):
    tipo: TipoRedFlagCall
    justificativa: str
    trecho: str


class RespostaCall(_Contrato):
    """O que o modelo devolve (structured outputs) — trechos ainda sem timestamp."""

    participantes: list[Participante]
    guidances: list[GuidanceCall]
    qa: list[ParQA]
    tom_por_speaker: list[TomSpeaker]
    mencoes_alavancagem: list[str]  # trechos literais (§14: list[Trecho])
    red_flags_candidatas: list[RedFlagCandidata]


class TrechoCall(_Contrato):
    """Citação verificada: texto localizado no transcript + timestamp derivado."""

    texto: str
    timestamp_inicio_seg: float


class GuidanceCallLocalizado(_Contrato):
    metrica: str
    valor: str
    prazo: str | None
    trecho: TrechoCall


class ParQALocalizado(_Contrato):
    pergunta: str
    tema: str
    resposta_tipo: RespostaTipoQA
    trecho: TrechoCall


class AvaliacaoDimensaoLocalizada(_Contrato):
    justificativa: str
    trecho: TrechoCall
    nota: Dim


class TomSpeakerLocalizado(_Contrato):
    speaker_label: str
    confianca: AvaliacaoDimensaoLocalizada
    hedging: AvaliacaoDimensaoLocalizada
    evasao: AvaliacaoDimensaoLocalizada
    especificidade: AvaliacaoDimensaoLocalizada


class RedFlagCandidataLocalizada(_Contrato):
    tipo: TipoRedFlagCall
    justificativa: str
    trecho: TrechoCall


class ExtracaoCall(_Contrato):
    """Payload gravado em extractions.payload — citações com timestamp (§14)."""

    participantes: list[Participante]
    guidances: list[GuidanceCallLocalizado]
    qa: list[ParQALocalizado]
    tom_por_speaker: list[TomSpeakerLocalizado]
    mencoes_alavancagem: list[TrechoCall]
    red_flags_candidatas: list[RedFlagCandidataLocalizada]
