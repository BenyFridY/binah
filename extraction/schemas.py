"""Contratos Pydantic da extração (§14) — Fato Relevante (Etapa 6).

Enums fechados e validação estrita (campo extra proibido): o LLM não inventa
categoria nem campo. `RespostaFR` é o que a API devolve via structured
outputs — o trecho vem SEM página de propósito: a citação é literal e a
página é derivada dos offsets pelo CÓDIGO (LLM nunca faz trabalho que código
faz melhor, §14). `ExtracaoFatoRelevante` é o payload gravado em extractions,
com a citação já localizada e paginada. Mudar qualquer campo daqui é mudar o
schema: incrementar SCHEMA_VERSAO_FR (extraction/fato_relevante.py) e passar
pelos evals (§7.1).
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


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
