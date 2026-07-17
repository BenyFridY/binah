"""Read-model do crédito no secundário (P5) — monta a resposta do dossiê.

Séries de taxa indicativa por papel (signals/debentures), ordenadas pela maior
variação absoluta — o papel que mais abriu conta a história primeiro. Nada é
recomputado de sinal; tudo é aritmética rotulada sobre tabelas persistidas.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from api import esquemas
from core.models import Company
from signals.debentures import familia_do_indice, series_debentures, variacao_bps

NOTA_DEBENTURES = (
    "Taxa indicativa ANBIMA do mercado secundário de debêntures. Para papéis "
    "DI + X%, a taxa É o spread de crédito sobre o DI — abertura = mercado "
    "cobrando mais pelo risco do emissor. Para IPCA +, é taxa real (move "
    "também com o juro longo). % do PU par abaixo de 100 = papel negociando "
    "com desconto. A ANBIMA serve ~100 pregões: a série cresce com a carga "
    "diária."
)


def montar_debentures(sessao: Session, company: Company) -> esquemas.DebenturesResposta:
    series = []
    for serie in series_debentures(sessao, company.id):
        taxas = [p.taxa for p in serie.pontos]
        variacao = variacao_bps(taxas)
        series.append(
            esquemas.SerieDebenture(
                codigo=serie.codigo,
                indice=serie.indice,
                familia=familia_do_indice(serie.indice),
                vencimento=None if serie.vencimento is None else serie.vencimento.isoformat(),
                pontos=[
                    esquemas.PontoDebenture(data=p.data.isoformat(), taxa=float(p.taxa))
                    for p in serie.pontos
                ],
                taxa_atual=None if not taxas else float(taxas[-1]),
                variacao_bps=None if variacao is None else float(variacao),
                percentual_pu_par=(
                    None if serie.percentual_pu_par is None else float(serie.percentual_pu_par)
                ),
            )
        )
    series.sort(key=lambda s: (s.variacao_bps is None, -abs(s.variacao_bps or 0), s.codigo))
    return esquemas.DebenturesResposta(series=series, nota=NOTA_DEBENTURES)
