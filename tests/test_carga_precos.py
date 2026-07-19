"""P1.1 pós-§17 — carga de preços (Yahoo) para o estudo de evento preço vs sinais.

Fixtures REAIS: recorte de 15 pregões de DIRR3 (jun-jul/2026) e o corpo de
erro 404 genuíno do Yahoo. `fechamento_ajustado` é ATUALIZÁVEL por upsert —
proventos reajustam a série inteira retroativamente na fonte (desvio do
"nada é deletado" registrado no docstring do modelo).
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Company, CompanyAlias, DeadLetter, Price

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).parent / "fixtures"


def _payload(nome: str) -> dict[str, Any]:
    corpo: dict[str, Any] = json.loads((FIXTURES / nome).read_text(encoding="utf-8"))
    return corpo


def _cliente(respostas: dict[str, tuple[int, dict[str, Any]]]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        simbolo = unquote(request.url.path.rsplit("/", 1)[-1])
        status, corpo = respostas[simbolo]
        return httpx.Response(status, json=corpo)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parser_do_payload_real_do_yahoo() -> None:
    from ingestion.carga_precos import linhas_do_payload

    linhas, puladas = linhas_do_payload(_payload("yahoo_chart_dirr3.json"))
    assert puladas == 0
    assert len(linhas) == 15
    assert linhas[0].data == date(2026, 6, 16)  # ts do pregão em America/Sao_Paulo
    assert linhas[0].fechamento == Decimal("13.44")  # float do Yahoo normalizado
    assert linhas[0].fechamento_ajustado == Decimal("13.44")
    assert linhas[0].volume == 4353500
    assert linhas[-1].data == date(2026, 7, 6)


def test_pregao_sem_negocio_e_pulado_e_contado() -> None:
    from ingestion.carga_precos import linhas_do_payload

    payload = _payload("yahoo_chart_dirr3.json")
    # null real acontece em dia de halt/leilão — simulado sobre a base real
    payload["chart"]["result"][0]["indicators"]["quote"][0]["close"][2] = None
    linhas, puladas = linhas_do_payload(payload)
    assert puladas == 1
    assert len(linhas) == 14


def test_carga_grava_universo_e_benchmark_sem_company_id(banco: sa.Engine) -> None:
    from ingestion.carga_precos import BENCHMARK, executar_carga_precos

    payload = _payload("yahoo_chart_dirr3.json")
    with Session(banco) as sessao:
        tickers = list(
            sessao.execute(
                sa.select(CompanyAlias.valor).where(
                    CompanyAlias.tipo == "ticker", CompanyAlias.vigente_ate.is_(None)
                )
            ).scalars()
        )
    assert "PETR4" in tickers and "BBDC4" in tickers
    respostas = {f"{t}.SA": (200, payload) for t in tickers} | {BENCHMARK: (200, payload)}
    resultado = executar_carga_precos(
        banco, cliente=_cliente(respostas), pausa_seg=0.0
    )  # simbolos=None deriva do universo (aliases ticker) + benchmark
    assert resultado.simbolos == len(tickers) + 1
    assert resultado.falhas == 0

    with Session(banco) as sessao:
        assert (
            sessao.execute(sa.select(sa.func.count()).select_from(Price)).scalar_one()
            == (len(tickers) + 1) * 15
        )
        petrobras = sessao.execute(
            sa.select(Price).where(Price.simbolo == "PETR4").limit(1)
        ).scalar_one()
        assert petrobras.company_id is not None
        assert sessao.get(Company, petrobras.company_id) is not None
        ibov = sessao.execute(
            sa.select(Price).where(Price.simbolo == BENCHMARK).limit(1)
        ).scalar_one()
        assert ibov.company_id is None
        assert ibov.fonte == "yahoo"


def test_upsert_idempotente_e_adjclose_atualiza(banco: sa.Engine) -> None:
    from ingestion.carga_precos import executar_carga_precos

    payload = _payload("yahoo_chart_dirr3.json")
    cliente = _cliente({"PETR4.SA": (200, payload)})
    executar_carga_precos(banco, cliente=cliente, simbolos=["PETR4"], pausa_seg=0.0)
    executar_carga_precos(banco, cliente=cliente, simbolos=["PETR4"], pausa_seg=0.0)
    with Session(banco) as sessao:
        assert sessao.execute(sa.select(sa.func.count()).select_from(Price)).scalar_one() == 15

    # provento reajusta a série retroativamente: adjclose novo ATUALIZA a linha
    ajustado = json.loads(json.dumps(payload))
    ajustado["chart"]["result"][0]["indicators"]["adjclose"][0]["adjclose"][0] = 12.90
    executar_carga_precos(
        banco, cliente=_cliente({"PETR4.SA": (200, ajustado)}), simbolos=["PETR4"], pausa_seg=0.0
    )
    with Session(banco) as sessao:
        assert sessao.execute(sa.select(sa.func.count()).select_from(Price)).scalar_one() == 15
        linha = sessao.execute(
            sa.select(Price).where(Price.simbolo == "PETR4", Price.data == date(2026, 6, 16))
        ).scalar_one()
        assert linha.fechamento_ajustado == Decimal("12.9")
        assert linha.fechamento == Decimal("13.44")  # close cru intocado


def test_falha_de_um_simbolo_vira_dlq_sem_derrubar_o_lote(banco: sa.Engine) -> None:
    from ingestion.carga_precos import JOB_PRECOS, executar_carga_precos

    respostas = {
        "PETR4.SA": (404, _payload("yahoo_chart_erro.json")),
        "BBDC4.SA": (200, _payload("yahoo_chart_dirr3.json")),
    }
    resultado = executar_carga_precos(
        banco, cliente=_cliente(respostas), simbolos=["PETR4", "BBDC4"], pausa_seg=0.0
    )
    assert resultado.falhas == 1

    with Session(banco) as sessao:
        assert (
            sessao.execute(
                sa.select(sa.func.count()).select_from(Price).where(Price.simbolo == "BBDC4")
            ).scalar_one()
            == 15
        )
        carta = sessao.execute(
            sa.select(DeadLetter).where(
                DeadLetter.job == JOB_PRECOS, DeadLetter.referencia == "PETR4"
            )
        ).scalar_one()
        assert carta.resolvido_em is None and "404" in carta.erro

    # símbolo volta a funcionar → carta resolvida
    executar_carga_precos(
        banco,
        cliente=_cliente({"PETR4.SA": (200, _payload("yahoo_chart_dirr3.json"))}),
        simbolos=["PETR4"],
        pausa_seg=0.0,
    )
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.select(DeadLetter).where(
                DeadLetter.job == JOB_PRECOS, DeadLetter.referencia == "PETR4"
            )
        ).scalar_one()
        assert carta.resolvido_em is not None
