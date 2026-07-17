"""Read-model do aluguel de ativos (P4) — monta a resposta do dossiê.

Junta a série de posições (signals/aluguel, linha 'Total' da B3) com o volume
da série de preços (P1) para o days-to-cover. Nada é recomputado de sinal;
tudo é aritmética rotulada sobre tabelas persistidas.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from api import esquemas
from core.models import Company
from signals.aluguel import days_to_cover, series_aluguel, variacao_pct, volumes_recentes

NOTA_ALUGUEL = (
    "Posições em aberto de empréstimo de ativos (fonte: B3, dado público do "
    "boletim diário) — o estoque alugado é o teto do short em aberto no papel. "
    "A B3 publica só ~21 dias retroativos: a série cresce daqui para frente com "
    "a carga diária. Days-to-cover = saldo / volume diário mediano (21 pregões)."
)


def montar_aluguel(sessao: Session, company: Company) -> esquemas.AluguelResposta:
    series = []
    for serie in series_aluguel(sessao, company.id):
        ultimo = serie.pontos[-1]
        volumes = volumes_recentes(sessao, serie.ticker, ultimo.data)
        cobertura = days_to_cover(ultimo.saldo_quantidade, volumes)
        variacao = variacao_pct([p.saldo_quantidade for p in serie.pontos])
        series.append(
            esquemas.SerieAluguel(
                ticker=serie.ticker,
                pontos=[
                    esquemas.PontoAluguel(
                        data=p.data.isoformat(),
                        saldo_quantidade=float(p.saldo_quantidade),
                        saldo_brl=None if p.saldo_brl is None else float(p.saldo_brl),
                    )
                    for p in serie.pontos
                ],
                saldo_atual_brl=None if ultimo.saldo_brl is None else float(ultimo.saldo_brl),
                variacao_pct=None if variacao is None else float(variacao),
                days_to_cover=None if cobertura is None else float(cobertura),
            )
        )
    return esquemas.AluguelResposta(series=series, nota=NOTA_ALUGUEL)
