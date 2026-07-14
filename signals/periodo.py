"""Período (ano, trimestre) derivado do TÍTULO da call — Etapa 9.

O título é a chave de período confiável da série de calls: 21/120 tone_scores
não têm `data_evento` (áudio de RI sem data no nome) e data de upload MENTE em
re-upload (caso real Direcional 3T20 "datado" 2022 — achados da Fase 0 das
Etapas 8/9). Formatos reais no corpus: `1T25` (pt) e `1Q26` / `Q1 26` /
`Q1 2026` (en). Título sem trimestre → None (quarentena explícita, nunca
chute); quando título E data existem, a coerência é auditável por
`discrepancia_titulo_data`.
"""

import re
from dataclasses import dataclass
from datetime import date

# Pivot de século documentado: ano de 2 dígitos é sempre 20xx (o corpus de
# calls começa em 2020; não existe call de 19xx no universo).
_TRIMESTRE_TITULO = re.compile(
    r"\b([1-4])T(\d{2}|\d{4})\b"  # 1T25 / 1T2025 (pt)
    r"|\b([1-4])Q\s?(\d{2}|\d{4})\b"  # 1Q26 / 4Q 25 (en)
    r"|\bQ([1-4])\s?'?(\d{2}|\d{4})\b",  # Q1 26 / Q1 2026 (en)
    re.IGNORECASE,
)

# A call de resultados acontece DEPOIS do fecho do período: 0 a 2 trimestres
# à frente é o intervalo natural (4T25 → call em fev-mar/2026). Fora disso —
# data ANTES do período ou anos depois (re-upload) — é discrepância auditável.
_TOLERANCIA_TRIMESTRES = 2


@dataclass(frozen=True, order=True)
class Periodo:
    """Trimestre calendário de um evento da série longitudinal."""

    ano: int
    trimestre: int

    @property
    def ordinal(self) -> int:
        """Posição total na linha do tempo (2025T4 < 2026T1)."""
        return self.ano * 4 + (self.trimestre - 1)

    @property
    def label(self) -> str:
        return f"{self.ano}T{self.trimestre}"


def periodo_da_call(titulo: str | None) -> Periodo | None:
    """Extrai (ano, trimestre) do título; None quando não há trimestre."""
    if not titulo:
        return None
    m = _TRIMESTRE_TITULO.search(titulo)
    if m is None:
        return None
    grupos = [g for g in m.groups() if g is not None]
    trimestre, ano_bruto = int(grupos[0]), grupos[1]
    ano = int(ano_bruto) if len(ano_bruto) == 4 else 2000 + int(ano_bruto)
    return Periodo(ano=ano, trimestre=trimestre)


def periodo_da_data(data: date) -> Periodo:
    """Fallback quando o título não tem trimestre: trimestre calendário da data."""
    return Periodo(ano=data.year, trimestre=(data.month - 1) // 3 + 1)


def discrepancia_titulo_data(periodo: Periodo, data: date | None) -> bool:
    """True quando a data do asset não é compatível com o período do título."""
    if data is None:
        return False
    delta = periodo_da_data(data).ordinal - periodo.ordinal
    return not 0 <= delta <= _TOLERANCIA_TRIMESTRES
