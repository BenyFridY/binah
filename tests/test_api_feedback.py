"""Etapa 11 — feedback útil/não útil dos e-mails de alerta (métrica-norte).

Os paths são o CONTRATO que alerts/envio.py já emite nos e-mails:
{base}/alertas/{id}/util|inutil. GET NUNCA muta (scanner de e-mail faz
prefetch de GET e falsificaria a métrica); o POST do botão grava, uma vez só.
"""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.models import Alert, AuditLog

pytestmark = pytest.mark.integration


def _cliente(banco: sa.Engine) -> TestClient:
    from api.app import criar_app
    from core.config import Settings

    return TestClient(criar_app(banco, settings=Settings()))


def _alerta(banco: sa.Engine, status: str = "enviado") -> int:
    with Session(banco) as sessao, sessao.begin():
        alerta = Alert(
            company_id=1,
            tipo="tom_drift",
            severidade="alta",
            titulo="t",
            corpo="c",
            evidencias=[],
            referencia=f"fb-{status}",
            status=status,
            criado_em=datetime.now(tz=UTC),
            enviado_em=datetime.now(tz=UTC) if status == "enviado" else None,
            versao_pipeline="alertas-v1",
        )
        sessao.add(alerta)
        sessao.flush()
        return alerta.id


def _feedback(banco: sa.Engine, alerta_id: int) -> str | None:
    with Session(banco) as sessao:
        alerta = sessao.get(Alert, alerta_id)
        assert alerta is not None
        return alerta.feedback


def test_feedback_get_confirma_sem_mutar_e_post_grava_uma_vez(banco: sa.Engine) -> None:
    alerta_id = _alerta(banco)
    cliente = _cliente(banco)

    resposta = cliente.get(f"/alertas/{alerta_id}/util")
    assert resposta.status_code == 200 and "confirmar" in resposta.text.lower()
    assert _feedback(banco, alerta_id) is None  # GET (prefetch) não gravou nada

    assert cliente.post(f"/alertas/{alerta_id}/util").status_code == 200
    assert _feedback(banco, alerta_id) == "util"

    # segundo clique (ou clique no outro botão) é no-op: o primeiro voto vale
    cliente.post(f"/alertas/{alerta_id}/inutil")
    assert _feedback(banco, alerta_id) == "util"
    with Session(banco) as sessao:
        acoes = list(sessao.execute(sa.select(AuditLog.o_que)).scalars())
        assert acoes.count("feedback_registrado") == 1


def test_feedback_so_vale_para_alerta_enviado_e_voto_conhecido(banco: sa.Engine) -> None:
    pendente = _alerta(banco, status="pendente_revisao")
    cliente = _cliente(banco)
    assert cliente.post(f"/alertas/{pendente}/util").status_code == 409
    assert _feedback(banco, pendente) is None
    enviado = _alerta(banco)
    assert cliente.post(f"/alertas/{enviado}/talvez").status_code == 404
    assert cliente.post("/alertas/99999/util").status_code == 404
