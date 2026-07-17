"""Leitura do aluguel de ativos (P4) — funções puras sobre lending_positions.

O sinal é o ESTOQUE de aluguel em aberto (proxy de short interest) e sua
evolução. Derivadas 100% determinísticas (§14):

- variação %: último saldo vs primeiro da janela disponível (a B3 só serve
  ~21 dias retroativos; a série cresce com a carga diária — a janela é a que
  existe, rotulada, nunca extrapolada);
- days-to-cover: saldo em aberto / volume DIÁRIO MEDIANO (a mediana ignora
  o dia atípico; mesmo racional do preco_mais_liquido do P3.1).

Cruzamento futuro (decisão do Beny, taxonomia §13 fechada): short subindo x
tom confiante na call — registrado no roadmap, não implementado aqui.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import median

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import LendingPosition, Price

__all__ = ["PontoAluguel", "SerieAluguel", "days_to_cover", "series_aluguel", "variacao_pct"]

MERCADO_TOTAL = "Total"
_Q_PCT = Decimal("0.1")
_Q_DIAS = Decimal("0.1")
JANELA_VOLUME_DIAS = 21


@dataclass(frozen=True)
class PontoAluguel:
    data: date
    saldo_quantidade: Decimal
    saldo_brl: Decimal | None


@dataclass(frozen=True)
class SerieAluguel:
    ticker: str
    pontos: list[PontoAluguel]  # só a linha 'Total', em ordem de data


def series_aluguel(sessao: Session, company_id: int) -> list[SerieAluguel]:
    linhas = sessao.execute(
        sa.select(LendingPosition)
        .where(
            LendingPosition.company_id == company_id,
            LendingPosition.mercado == MERCADO_TOTAL,
        )
        .order_by(LendingPosition.ticker, LendingPosition.data)
    ).scalars()
    por_ticker: dict[str, list[PontoAluguel]] = {}
    for linha in linhas:
        por_ticker.setdefault(linha.ticker, []).append(
            PontoAluguel(linha.data, linha.saldo_quantidade, linha.saldo_brl)
        )
    return [SerieAluguel(ticker, pontos) for ticker, pontos in sorted(por_ticker.items())]


def variacao_pct(saldos: list[Decimal]) -> Decimal | None:
    """Último sobre o primeiro da janela; base zero ou ponto único não vira número."""
    if len(saldos) < 2 or saldos[0] == 0:
        return None
    return ((saldos[-1] / saldos[0] - 1) * 100).quantize(_Q_PCT)


def days_to_cover(saldo: Decimal, volumes: list[int]) -> Decimal | None:
    """Saldo em aberto / volume diário mediano — quantos pregões para recomprar."""
    if not volumes:
        return None
    tipico = Decimal(median(volumes))
    if tipico <= 0:
        return None
    return (saldo / tipico).quantize(_Q_DIAS)


def volumes_recentes(sessao: Session, simbolo: str, ate: date) -> list[int]:
    """Volumes dos últimos pregões do símbolo (janela de 21 registros até a data)."""
    linhas = sessao.execute(
        sa.select(Price.volume)
        .where(Price.simbolo == simbolo, Price.data <= ate, Price.volume.is_not(None))
        .order_by(Price.data.desc())
        .limit(JANELA_VOLUME_DIAS)
    ).scalars()
    return [int(v) for v in linhas if v is not None]
