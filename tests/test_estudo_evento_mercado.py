"""Placar v1b — estender o estudo de evento a short (P4) e crédito (P5).

O "evento" de mercado é um CRUZAMENTO datado: a alta sobre um lookback de
pregões cruza o limiar de baixo para cima (rising edge), ancorada no dia do
cruzamento (point-in-time — quando o mercado pôde ver o nível elevado). A
matemática do cruzamento é conferida à mão (Decimais simples); a integração
usa linhas REAIS gravadas no banco (o parser do dado externo tem teste próprio
em test_aluguel.py / test_debentures.py) e a série de preços REAL do P1.1.

Régua v0 aprovada pelo Beny (2026-07-19): short +30% na janela, crédito DI+
+50 bps na janela; lookback de 5 pregões (uma semana) para datar o evento.
Medir primeiro, pesar depois — este ciclo NÃO mexe em peso.
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Company, DebentureQuote, LendingPosition

FIXTURES = Path(__file__).parent / "fixtures"
AGORA = datetime(2026, 7, 17, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# núcleo puro: detecção de cruzamento (rising edge com re-arme)
# ---------------------------------------------------------------------------


def test_detectar_cruzamentos_rising_edge_e_rearme() -> None:
    """Dispara uma vez por episódio: sobe e cruza → evento; só re-arma quando a
    medida da janela volta abaixo do limiar; então pode cruzar de novo."""
    from signals.aluguel import variacao_pct
    from signals.estudo_evento import detectar_cruzamentos

    # janela sobe +40% (cruza 30) no índice 5, volta ao normal, sobe de novo no 11
    valores = [Decimal(v) for v in (100, 100, 100, 100, 100, 140, 100, 100, 100, 100, 100, 140)]
    indices = detectar_cruzamentos(valores, medir=variacao_pct, limiar=Decimal(30), lookback=5)
    assert indices == [5, 11]


def test_detectar_cruzamentos_abaixo_do_limiar_nao_dispara() -> None:
    from signals.aluguel import variacao_pct
    from signals.estudo_evento import detectar_cruzamentos

    valores = [Decimal(v) for v in (100, 100, 100, 100, 100, 120)]  # +20% < 30
    assert detectar_cruzamentos(valores, medir=variacao_pct, limiar=Decimal(30), lookback=5) == []


def test_detectar_cruzamentos_bps_do_credito() -> None:
    from signals.debentures import variacao_bps
    from signals.estudo_evento import detectar_cruzamentos

    taxas = [Decimal("2.90")] * 5 + [Decimal("3.45")]  # +55 bps > 50
    indices = detectar_cruzamentos(taxas, medir=variacao_bps, limiar=Decimal(50), lookback=5)
    assert indices == [5]


# ---------------------------------------------------------------------------
# eventos sobre o banco (integração)
# ---------------------------------------------------------------------------

_DATAS_SEMANA = [
    date(2026, 6, 17),
    date(2026, 6, 18),
    date(2026, 6, 19),
    date(2026, 6, 22),
    date(2026, 6, 23),
    date(2026, 6, 26),
]


def _petro(sessao: Session) -> Company:
    empresa = (
        sessao.execute(sa.select(Company).where(Company.nome_pregao.ilike("%PETRO%")))
        .scalars()
        .first()
    )
    assert empresa is not None
    return empresa


@pytest.mark.integration
def test_eventos_spread_widening_ancora_e_ignora_outra_familia(banco: sa.Engine) -> None:
    from signals.estudo_evento import eventos_spread_widening

    with Session(banco) as sessao, sessao.begin():
        empresa = _petro(sessao)
        # papel DI+: spread estável e depois +55 bps → evento no dia do cruzamento
        for dia, taxa in zip(_DATAS_SEMANA, ["2.90"] * 5 + ["3.45"], strict=True):
            sessao.add(
                DebentureQuote(
                    company_id=empresa.id,
                    codigo="PETR26",
                    data=dia,
                    emissor="PETROBRAS",
                    indice="DI + 2,9%",
                    taxa_indicativa=Decimal(taxa),
                    criado_em=AGORA,
                )
            )
        # papel IPCA+ que TAMBÉM abre — deve ser ignorado (taxa real, não spread)
        for dia, taxa in zip(_DATAS_SEMANA, ["6.00"] * 5 + ["7.00"], strict=True):
            sessao.add(
                DebentureQuote(
                    company_id=empresa.id,
                    codigo="PETR_IPCA",
                    data=dia,
                    emissor="PETROBRAS",
                    indice="IPCA + 6%",
                    taxa_indicativa=Decimal(taxa),
                    criado_em=AGORA,
                )
            )

    with Session(banco) as sessao:
        eventos, _excluidos = eventos_spread_widening(sessao)
    assert len(eventos) == 1
    evento = eventos[0]
    assert evento.ancora == date(2026, 6, 26)
    assert evento.referencia == "PETR26"
    assert evento.magnitude == Decimal(55)
    assert evento.codigo_cvm == _petro_codigo(banco)


@pytest.mark.integration
def test_eventos_short_spike_ancora_e_so_linha_total(banco: sa.Engine) -> None:
    from signals.estudo_evento import eventos_short_spike

    with Session(banco) as sessao, sessao.begin():
        empresa = _petro(sessao)
        for dia, saldo in zip(_DATAS_SEMANA, [100, 100, 100, 100, 100, 140], strict=True):
            sessao.add(
                LendingPosition(
                    company_id=empresa.id,
                    ticker="PETR4",
                    data=dia,
                    mercado="Total",
                    saldo_quantidade=Decimal(saldo) * 1_000_000,
                    preco_medio=None,
                    saldo_brl=None,
                    criado_em=AGORA,
                )
            )
            # linha por mercado NÃO conta (a régua olha só o Total)
            sessao.add(
                LendingPosition(
                    company_id=empresa.id,
                    ticker="PETR4",
                    data=dia,
                    mercado="Registro",
                    saldo_quantidade=Decimal(1),
                    preco_medio=None,
                    saldo_brl=None,
                    criado_em=AGORA,
                )
            )

    with Session(banco) as sessao:
        eventos, _excluidos = eventos_short_spike(sessao)
    assert len(eventos) == 1
    evento = eventos[0]
    assert evento.ancora == date(2026, 6, 26)
    assert evento.referencia == "PETR4"
    assert evento.magnitude == Decimal("40.0")


def _petro_codigo(banco: sa.Engine) -> int:
    with Session(banco) as sessao:
        return _petro(sessao).codigo_cvm


# ---------------------------------------------------------------------------
# estudo ponta a ponta: o evento de crédito entra e ganha janelas de CAR
# ---------------------------------------------------------------------------


def _payload_precos() -> dict[str, Any]:
    corpo: dict[str, Any] = json.loads(
        (FIXTURES / "yahoo_chart_dirr3.json").read_text(encoding="utf-8")
    )
    return corpo


@pytest.mark.integration
def test_estudo_integra_credito_com_series_reais(banco: sa.Engine) -> None:
    """Spread DI+ da Petrobras abre +55 bps ancorado em 26/06, com a série real
    de preços (DIRR3 rotulada PETR4, como no teste de FR): o estudo emite a
    linha de crédito com janelas de CAR mensuráveis."""
    from ingestion.carga_precos import executar_carga_precos
    from signals.estudo_evento import executar_estudo

    payload = _payload_precos()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    executar_carga_precos(
        banco,
        cliente=httpx.Client(transport=httpx.MockTransport(handler)),
        simbolos=["PETR4", "^BVSP"],
        pausa_seg=0.0,
    )
    with Session(banco) as sessao, sessao.begin():
        empresa = _petro(sessao)
        for dia, taxa in zip(_DATAS_SEMANA, ["2.90"] * 5 + ["3.45"], strict=True):
            sessao.add(
                DebentureQuote(
                    company_id=empresa.id,
                    codigo="PETR26",
                    data=dia,
                    emissor="PETROBRAS",
                    indice="DI + 2,9%",
                    taxa_indicativa=Decimal(taxa),
                    criado_em=AGORA,
                )
            )

    relatorio = executar_estudo(banco)
    linhas_credito = [li for li in relatorio.linhas if li.tipo == "spread_credito_abertura"]
    assert len(linhas_credito) == 1
    linha = linhas_credito[0]
    assert linha.ancora == date(2026, 6, 26)
    assert linha.simbolo == "PETR4"
    curta = linha.janelas["+1..+5"]
    assert curta is not None  # há pregões após 26/06 na fixture (até 06/07)


def test_relatorio_conta_empresas_distintas_por_grupo() -> None:
    """N clusteriza por emissor (crédito: vários papéis de uma mesma empresa) —
    o cabeçalho mostra as empresas distintas para o N não ser lido como
    situações independentes."""
    from signals.estudo_evento import LinhaEstudo, Relatorio, render_relatorio

    linhas = [
        LinhaEstudo(
            "spread_credito_abertura",
            "regua-v0",
            9512,
            "PETROBRAS",
            "PETR4",
            date(2026, 6, 26),
            {},
            None,
        ),
        LinhaEstudo(
            "spread_credito_abertura",
            "regua-v0",
            9512,
            "PETROBRAS",
            "PETR4",
            date(2026, 6, 29),
            {},
            None,
        ),
    ]
    texto = render_relatorio(Relatorio(linhas=linhas, excluidos={}))
    assert "(N=2 · 1 empresa)" in texto
