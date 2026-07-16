"""Etapa 10, ciclo 10.2 — envio de e-mail dos alertas aprovados (§16.2).

Zero rede: EnviadorConsole nos testes de job; o EnviadorResend é provado com
httpx.MockTransport (request montado por inteiro, sem tocar a API).
"""

from datetime import UTC, datetime

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Alert

pytestmark = pytest.mark.integration


def _alerta(**kwargs: object) -> Alert:
    base: dict[str, object] = {
        "company_id": 1,
        "tipo": "tom_drift",
        "severidade": "alta",
        "titulo": "Hedging em alta pela 2ª call seguida — teste",
        "corpo": "Corpo com contexto longitudinal do drift.",
        "evidencias": [
            {
                "rotulo": "Call 2026T1 — Guido Oliveira",
                "trecho": "esperamos, <b>se as condições permitirem</b>",
                "link": "https://www.youtube.com/watch?v=abc&t=734s",
                "pagina": None,
                "timestamp_inicio_seg": 734.0,
            }
        ],
        "referencia": "2026T1:hedging",
        "status": "aprovado",
        "detalhe": None,
        "data_evento": None,
        "criado_em": datetime.now(tz=UTC),
        "revisado_por": "beny",
        "revisado_em": datetime.now(tz=UTC),
        "versao_pipeline": "alertas-v1",
    }
    base.update(kwargs)
    return Alert(**base)


def test_render_email_formato_16_2_escapa_html_e_omite_botoes_sem_base_url() -> None:
    """§16.2: assunto = título de 1 linha; corpo com contexto + citação curta +
    link. Trecho de fonte externa ESCAPADO no HTML; botões útil/não útil só
    aparecem com base URL configurada (sem ela: omitidos — Etapa 11)."""
    from alerts.envio import render_email

    alerta = _alerta()
    alerta.id = 42
    email = render_email(alerta, nome_empresa="IGUATEMI S.A", feedback_base_url=None)
    assert email.assunto.startswith("[Binah]")  # marca decidida pelo Beny 2026-07-16
    assert "Hedging em alta" in email.assunto and "\n" not in email.assunto
    assert "Corpo com contexto longitudinal" in email.texto
    assert "https://www.youtube.com/watch?v=abc&t=734s" in email.texto
    assert "IGUATEMI S.A" in email.html
    assert "&lt;b&gt;se as condições permitirem&lt;/b&gt;" in email.html
    assert "<b>se as condições" not in email.html
    assert "útil" not in email.html  # sem feedback_base_url não há botões
    assert email.idempotency_key == "alerta-42"

    com_botoes = render_email(
        alerta, nome_empresa="IGUATEMI S.A", feedback_base_url="https://app.exemplo/f"
    )
    assert "https://app.exemplo/f/alertas/42/util" in com_botoes.html
    assert "https://app.exemplo/f/alertas/42/inutil" in com_botoes.html


def test_enviar_alertas_marca_enviado_e_e_idempotente(banco: sa.Engine) -> None:
    """Só aprovado é enviado (pendente/morto ficam); enviado ganha enviado_em;
    re-run não re-envia (idempotência do job)."""
    from alerts.enviar_alertas import executar_envio
    from alerts.envio import EnviadorConsole

    with Session(banco) as sessao, sessao.begin():
        sessao.add(_alerta(referencia="ok"))
        sessao.add(_alerta(referencia="pendente", status="pendente_revisao"))
        sessao.add(_alerta(referencia="morto", status="morto"))

    enviador = EnviadorConsole()
    resultado = executar_envio(
        banco, enviador, de="onboarding@resend.dev", para=["beny@example.com"]
    )
    assert resultado.enviados == 1
    assert len(enviador.emails) == 1
    assert enviador.emails[0].para == ["beny@example.com"]
    with Session(banco) as sessao:
        enviado = sessao.execute(
            sa.select(Alert).where(Alert.referencia == "ok")
        ).scalar_one()
        assert enviado.status == "enviado" and enviado.enviado_em is not None
        assert (
            sessao.execute(
                sa.select(sa.func.count()).select_from(Alert).where(Alert.status == "enviado")
            ).scalar_one()
            == 1
        )

    de_novo = executar_envio(banco, enviador, de="onboarding@resend.dev", para=["b@example.com"])
    assert de_novo.enviados == 0
    assert len(enviador.emails) == 1


def test_falha_de_envio_vira_carta_e_mantem_aprovado(banco: sa.Engine) -> None:
    """Falha do provedor: alerta CONTINUA aprovado (re-run reenvia) e a carta
    fica na DLQ; conserto → re-run envia e resolve a carta."""
    from alerts.enviar_alertas import JOB_ENVIO, executar_envio
    from alerts.envio import EnviadorConsole
    from core.models import DeadLetter

    with Session(banco) as sessao, sessao.begin():
        alerta = _alerta(referencia="falha")
        sessao.add(alerta)
        sessao.flush()
        alerta_id = alerta.id

    class EnviadorQuebrado:
        def enviar(self, email: object) -> str:
            raise RuntimeError("provedor fora do ar")

    resultado = executar_envio(
        banco, EnviadorQuebrado(), de="x@resend.dev", para=["b@example.com"]
    )
    assert resultado.enviados == 0 and resultado.falhas == 1
    with Session(banco) as sessao:
        recarregado = sessao.get(Alert, alerta_id)
        assert recarregado is not None and recarregado.status == "aprovado"
        carta = sessao.execute(
            sa.select(DeadLetter).where(DeadLetter.job == JOB_ENVIO)
        ).scalar_one()
        assert carta.referencia == f"alerta-{alerta_id}" and carta.resolvido_em is None

    resultado2 = executar_envio(
        banco, EnviadorConsole(), de="x@resend.dev", para=["b@example.com"]
    )
    assert resultado2.enviados == 1
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.select(DeadLetter).where(DeadLetter.job == JOB_ENVIO)
        ).scalar_one()
        assert carta.resolvido_em is not None


def test_enviador_resend_monta_request_com_idempotency_key() -> None:
    """Request do Resend por inteiro (URL, Bearer, Idempotency-Key, corpo) via
    MockTransport — zero rede. A Idempotency-Key fecha o risco de e-mail
    duplicado em crash entre aceite do provedor e commit."""
    from alerts.envio import EmailAlerta, EnviadorResend

    capturado: dict[str, object] = {}

    def responder(request: httpx.Request) -> httpx.Response:
        capturado["url"] = str(request.url)
        capturado["auth"] = request.headers.get("authorization")
        capturado["idem"] = request.headers.get("idempotency-key")
        import json

        capturado["corpo"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "re_email_123"})

    cliente = httpx.Client(transport=httpx.MockTransport(responder))
    enviador = EnviadorResend(api_key="re_teste", cliente=cliente)
    email = EmailAlerta(
        para=["beny@example.com"],
        de="onboarding@resend.dev",
        assunto="[Analista B3] Teste",
        texto="corpo texto",
        html="<p>corpo html</p>",
        idempotency_key="alerta-7",
    )
    assert enviador.enviar(email) == "re_email_123"
    assert capturado["url"] == "https://api.resend.com/emails"
    assert capturado["auth"] == "Bearer re_teste"
    assert capturado["idem"] == "alerta-7"
    corpo = capturado["corpo"]
    assert corpo == {
        "from": "onboarding@resend.dev",
        "to": ["beny@example.com"],
        "subject": "[Analista B3] Teste",
        "text": "corpo texto",
        "html": "<p>corpo html</p>",
    }
