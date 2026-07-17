"""Leitura do crédito no secundário (P5) — funções puras sobre debenture_quotes.

O sinal é a TAXA INDICATIVA de cada papel e sua evolução. A leitura separa por
família de índice e nunca mistura (§14, honestidade do método):

- "DI + X%": a taxa indicativa É o spread de crédito sobre o DI — abertura
  = mercado cobrando mais pelo risco do emissor;
- "IPCA + X%": taxa REAL — move com o juro longo além do crédito (a nota da
  API avisa);
- variação em bps: última taxa - primeira da janela disponível (a ANBIMA só
  serve ~100 pregões; a janela é a que existe, rotulada, nunca extrapolada).

Cruzamento futuro (taxonomia §13 fechada, decisão do Beny): spread abrindo x
tom confiante na call — registrado no roadmap, não implementado aqui.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import DebentureQuote

__all__ = [
    "PontoDebenture",
    "SerieDebenture",
    "familia_do_indice",
    "series_debentures",
    "variacao_bps",
]

_Q_BPS = Decimal("1")


@dataclass(frozen=True)
class PontoDebenture:
    data: date
    taxa: Decimal


@dataclass(frozen=True)
class SerieDebenture:
    codigo: str
    indice: str
    vencimento: date | None
    pontos: list[PontoDebenture]  # só dias COM taxa indicativa, em ordem de data
    percentual_pu_par: Decimal | None  # do último dia com cotação
    pu: Decimal | None


def familia_do_indice(indice: str) -> str:
    """Família do indexador, do texto real da ANBIMA ("DI + 1,6%", "112% do DI")."""
    if indice.startswith("DI + "):
        return "DI+"
    if indice.startswith("IPCA + "):
        return "IPCA+"
    if indice.startswith("PREFIXADO"):
        return "PREFIXADO"
    if "% do DI" in indice:
        return "%DI"
    return "OUTRO"


def series_debentures(sessao: Session, company_id: int) -> list[SerieDebenture]:
    linhas = sessao.execute(
        sa.select(DebentureQuote)
        .where(DebentureQuote.company_id == company_id)
        .order_by(DebentureQuote.codigo, DebentureQuote.data)
    ).scalars()
    por_codigo: dict[str, list[DebentureQuote]] = {}
    for linha in linhas:
        por_codigo.setdefault(linha.codigo, []).append(linha)
    series = []
    for codigo, cotacoes in sorted(por_codigo.items()):
        ultima = cotacoes[-1]
        series.append(
            SerieDebenture(
                codigo=codigo,
                indice=ultima.indice,
                vencimento=ultima.vencimento,
                pontos=[
                    PontoDebenture(c.data, c.taxa_indicativa)
                    for c in cotacoes
                    if c.taxa_indicativa is not None
                ],
                percentual_pu_par=ultima.percentual_pu_par,
                pu=ultima.pu,
            )
        )
    return series


def variacao_bps(taxas: list[Decimal]) -> Decimal | None:
    """Última taxa - primeira da janela, em pontos-base; ponto único não é variação."""
    if len(taxas) < 2:
        return None
    return ((taxas[-1] - taxas[0]) * 100).quantize(_Q_BPS)
