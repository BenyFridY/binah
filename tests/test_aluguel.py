"""P4 — short/aluguel de ativos B3 (BTBLendingOpenPosition, roadmap item 3).

Fixture REAL capturada em 2026-07-17 do endpoint público do BDI
(tests/fixtures/b3_btb_lending_open_position_2026-07-15.json): posições em
aberto de 2026-07-15 reduzidas às 6 empresas-alvo, envelope intacto. Números
conferidos à mão: DIRR3 Total = 34.522.983 ações / R$ 458.549.732,13; PETR4
tem 4 linhas (D+0, D+1, Registro, Total). O parser resolve as colunas POR NOME
(a ordem do array `values` não é contrato) e layout desconhecido é falha
explícita, nunca leitura torta.
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.models import Company, LendingPosition, Price
from ingestion.carga_aluguel import (
    JOB_ALUGUEL,
    LayoutInesperado,
    baixador_producao,
    executar_carga,
    parse_pagina,
)
from signals.aluguel import days_to_cover, variacao_pct

FIXTURES = Path(__file__).parent / "fixtures"
PAYLOAD = json.loads(
    (FIXTURES / "b3_btb_lending_open_position_2026-07-15.json").read_text(encoding="utf-8")
)
DIA = date(2026, 7, 15)


# ---------------------------------------------------------------------------
# parser (puro, sobre o envelope real)
# ---------------------------------------------------------------------------


def test_parser_resolve_colunas_por_nome_com_dado_real() -> None:
    linhas, page_count = parse_pagina(PAYLOAD)
    assert page_count == 4  # take=1000 no dia real
    assert len(linhas) == 23
    total_dirr = next(li for li in linhas if li.ticker == "DIRR3" and li.mercado == "Total")
    assert total_dirr.data == DIA
    assert total_dirr.saldo_quantidade == Decimal("34522983")
    assert total_dirr.saldo_brl == Decimal("458549732.13")
    assert total_dirr.preco_medio is None  # linha Total não tem preço médio
    assert total_dirr.empresa == "DIRECIONAL ENGENHARIA S.A."
    registro = next(li for li in linhas if li.ticker == "DIRR3" and li.mercado == "Registro")
    assert registro.preco_medio == Decimal("13.323849")


def test_parser_recusa_layout_desconhecido() -> None:
    quebrado = json.loads(json.dumps(PAYLOAD))
    for coluna in quebrado["table"]["columns"]:
        if coluna["name"] == "TckrSymb":
            coluna["name"] = "OutroNome"
    with pytest.raises(LayoutInesperado, match="TckrSymb"):
        parse_pagina(quebrado)


# ---------------------------------------------------------------------------
# carga (integração): universo filtrado, idempotência, dia sem pregão, DLQ
# ---------------------------------------------------------------------------


def _baixar_fixture(dia: date, pagina: int) -> dict[str, "Any"]:
    """Dublê: o dia real da fixture tem 1 página com as linhas-alvo; os demais, vazio."""
    if dia != DIA or pagina > 1:
        vazio: dict[str, Any] = json.loads(json.dumps(PAYLOAD))
        vazio["table"]["values"] = []
        vazio["table"]["pageCount"] = 1
        return vazio
    pronto: dict[str, Any] = json.loads(json.dumps(PAYLOAD))
    pronto["table"]["pageCount"] = 1  # a fixture consolida as linhas-alvo numa página
    return pronto


@pytest.mark.integration
def test_carga_grava_universo_e_ignora_fora(banco: sa.Engine) -> None:
    resultado = executar_carga(banco, baixar=_baixar_fixture, de=DIA, ate=DIA)
    # universo de teste = Petrobras + Bradesco → só as 4 linhas de PETR4 entram
    assert resultado.gravadas == 4
    assert resultado.ignoradas == 19
    with Session(banco) as sessao:
        linhas = sessao.execute(sa.select(LendingPosition)).scalars().all()
        assert {li.ticker for li in linhas} == {"PETR4"}
        assert {li.mercado for li in linhas} == {
            "Neg. Eletrônica D+0",
            "Neg. Eletrônica D+1",
            "Registro",
            "Total",
        }
        total = next(li for li in linhas if li.mercado == "Total")
        assert total.saldo_quantidade == Decimal("175619646")
        petrobras = sessao.get(Company, total.company_id)
        assert petrobras is not None and "PETROBRAS" in petrobras.nome_pregao.upper()

    # idempotente: rodar de novo não duplica nem falha
    de_novo = executar_carga(banco, baixar=_baixar_fixture, de=DIA, ate=DIA)
    assert de_novo.gravadas == 0
    with Session(banco) as sessao:
        assert sessao.execute(sa.select(sa.func.count(LendingPosition.id))).scalar_one() == 4


@pytest.mark.integration
def test_dia_sem_pregao_conta_e_nao_vira_falha(banco: sa.Engine) -> None:
    sabado = date(2026, 7, 11)
    domingo_util = date(2026, 7, 13)  # segunda sem dado no dublê → sem_pregao
    resultado = executar_carga(banco, baixar=_baixar_fixture, de=sabado, ate=domingo_util)
    assert resultado.gravadas == 0
    assert resultado.falhas == 0
    assert resultado.sem_pregao == 1  # só a segunda consulta a B3; fds nem é consultado


@pytest.mark.integration
def test_falha_de_um_dia_vira_carta_dlq_e_nao_derruba_o_lote(banco: sa.Engine) -> None:
    def baixar_quebrando(dia: date, pagina: int) -> dict[str, Any]:
        if dia == date(2026, 7, 14):
            raise RuntimeError("HTTP 500 da B3")
        return _baixar_fixture(dia, pagina)

    resultado = executar_carga(banco, baixar=baixar_quebrando, de=date(2026, 7, 14), ate=DIA)
    assert resultado.falhas == 1
    assert resultado.gravadas == 4  # o dia bom entrou mesmo com o dia ruim quebrado
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.text("SELECT referencia FROM dlq WHERE job = :j AND resolvido_em IS NULL"),
            {"j": JOB_ALUGUEL},
        ).scalar_one()
        assert carta == "2026-07-14"


@pytest.mark.integration
def test_paginacao_com_pagecount_divergente_vira_dlq_nao_trunca(banco: sa.Engine) -> None:
    """ingest-mkt-1: o total de páginas é fixado pela PRIMEIRA página; se uma
    página posterior devolve pageCount diferente, o dia vira carta DLQ (anomalia),
    nunca truncamento silencioso do dia."""

    def baixar_encolhe(dia: date, pagina: int) -> dict[str, Any]:
        env: dict[str, Any] = json.loads(json.dumps(PAYLOAD))
        env["table"]["values"] = env["table"]["values"][:1]
        env["table"]["pageCount"] = 3 if pagina == 1 else 1  # pág 2 "encolhe" o total
        return env

    resultado = executar_carga(banco, baixar=baixar_encolhe, de=DIA, ate=DIA)
    assert resultado.falhas == 1  # dia isolado na DLQ, não truncado em silêncio
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.text("SELECT referencia FROM dlq WHERE job = :j AND resolvido_em IS NULL"),
            {"j": JOB_ALUGUEL},
        ).scalar_one()
        assert carta == DIA.isoformat()


def test_baixador_producao_retry_no_transiente_b3() -> None:
    """gap-1-1: o baixador de produção do aluguel (POST próprio, cópia do retry)
    trata 429/408 como transiente — um throttle da B3 sofre backoff em vez de
    derrubar o dia para a DLQ no primeiro 429."""
    import httpx

    n = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        return httpx.Response(200, json=PAYLOAD) if n >= 2 else httpx.Response(429)

    esperas: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as cliente:
        baixar = baixador_producao(cliente, espera=esperas.append)
        corpo = baixar(DIA, 1)
    assert corpo == PAYLOAD
    assert esperas == [1.0]  # 1 retry após o 429 (antes: DLQ no primeiro 429)


# ---------------------------------------------------------------------------
# leitura (funções puras + endpoint)
# ---------------------------------------------------------------------------


def test_variacao_pct_ultimo_sobre_primeiro() -> None:
    assert variacao_pct([Decimal(100), Decimal(105), Decimal(110)]) == Decimal("10.0")
    assert variacao_pct([Decimal(0), Decimal(10)]) is None  # base zero não vira número
    assert variacao_pct([Decimal(100)]) is None  # um ponto só não é variação


def test_days_to_cover_usa_volume_mediano() -> None:
    # saldo 175.619.646 (PETR4 real) / volume mediano 35.000.000 ≈ 5,0 dias
    volumes = [30_000_000, 35_000_000, 40_000_000]
    assert days_to_cover(Decimal("175619646"), volumes) == Decimal("5.0")
    assert days_to_cover(Decimal("100"), []) is None
    assert days_to_cover(Decimal("100"), [0]) is None


@pytest.mark.integration
def test_endpoint_aluguel_series_e_derivadas(banco: sa.Engine) -> None:
    from api.app import criar_app
    from core.config import Settings

    agora = datetime(2026, 7, 17, 12, 0, tzinfo=UTC)
    with Session(banco) as sessao, sessao.begin():
        empresa = (
            sessao.execute(sa.select(Company).where(Company.nome_pregao.ilike("%PETRO%")))
            .scalars()
            .first()
        )
        assert empresa is not None
        codigo = empresa.codigo_cvm
        for dia, saldo, brl in (
            (date(2026, 7, 14), "170000000", "6600000000"),
            (DIA, "175619646", "6901793933.13"),
        ):
            sessao.add(
                LendingPosition(
                    company_id=empresa.id,
                    ticker="PETR4",
                    data=dia,
                    mercado="Total",
                    saldo_quantidade=Decimal(saldo),
                    preco_medio=None,
                    saldo_brl=Decimal(brl),
                    criado_em=agora,
                )
            )
            # linha por mercado NÃO deve contaminar a série (leitura usa Total)
            sessao.add(
                LendingPosition(
                    company_id=empresa.id,
                    ticker="PETR4",
                    data=dia,
                    mercado="Registro",
                    saldo_quantidade=Decimal("1"),
                    preco_medio=None,
                    saldo_brl=None,
                    criado_em=agora,
                )
            )
        for i, volume in enumerate((30_000_000, 35_000_000, 40_000_000)):
            sessao.add(
                Price(
                    company_id=empresa.id,
                    simbolo="PETR4",
                    data=date(2026, 7, 10 + i),
                    fonte="yahoo",
                    fechamento=Decimal("39.0"),
                    fechamento_ajustado=Decimal("39.0"),
                    volume=volume,
                    atualizado_em=agora,
                )
            )

    cliente = TestClient(criar_app(banco, settings=Settings()))
    corpo = cliente.get(f"/api/empresas/{codigo}/aluguel").json()
    assert len(corpo["series"]) == 1
    serie = corpo["series"][0]
    assert serie["ticker"] == "PETR4"
    assert [p["saldo_quantidade"] for p in serie["pontos"]] == [170000000.0, 175619646.0]
    assert serie["saldo_atual_brl"] == 6901793933.13
    assert serie["variacao_pct"] == 3.3  # 175.619.646/170.000.000 - 1 = 3,3% (1 casa)
    assert serie["days_to_cover"] == 5.0
    assert corpo["nota"]
