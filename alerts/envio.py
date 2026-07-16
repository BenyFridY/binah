"""Render e envio de e-mail de alerta (§16.2) — Etapa 10, ciclo 10.2.

Formato fixo do §16.2: assunto = título de 1 linha; corpo = contexto
longitudinal → evidência com citação curta e link → botões útil/não útil
(OMITIDOS sem `alerts_feedback_base_url` — desvio registrado; o feedback
chega com o app da Etapa 11). Todo trecho citado vem de documento EXTERNO
(CVM/RI/call) e é escapado no HTML — injeção real, não teórica.

`Enviador` é Protocol: EnviadorConsole (testes/dry-run, sem chave) e
EnviadorResend (httpx; `Idempotency-Key` fecha o risco de e-mail duplicado
num crash entre o aceite do provedor e o commit do status).
"""

import html
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from core.models import Alert
from core.textos import DISCLAIMER

_RESEND_URL = "https://api.resend.com/emails"


@dataclass(frozen=True)
class EmailAlerta:
    para: list[str]
    de: str
    assunto: str
    texto: str
    html: str
    idempotency_key: str


class Enviador(Protocol):
    def enviar(self, email: EmailAlerta) -> str:
        """Envia e devolve o identificador do provedor (auditoria)."""
        ...


def render_email(
    alerta: Alert, *, nome_empresa: str, feedback_base_url: str | None
) -> EmailAlerta:
    """Monta o e-mail §16.2 a partir do alerta (determinístico, sem banco)."""
    assunto = f"[Binah] {alerta.titulo}"

    linhas_texto = [alerta.corpo, ""]
    blocos_html = [
        # marca (direção A): ponto âmbar + wordmark serifado
        "<p style='font-family:Georgia,serif;font-size:14px;color:#1a1d21'>"
        "<span style='color:#e08a00'>&#9679;</span> <strong>binah</strong>"
        " <span style='color:#8a93a0'>&middot; an&aacute;lise de disclosure B3</span></p>",
        f"<h2>{html.escape(alerta.titulo)}</h2>",
        f"<p><strong>{html.escape(nome_empresa)}</strong>"
        f" · severidade {html.escape(alerta.severidade)}</p>",
        f"<p>{html.escape(alerta.corpo)}</p>",
    ]
    for ev in alerta.evidencias:
        rotulo, trecho, link = ev.get("rotulo", ""), ev.get("trecho", ""), ev.get("link", "")
        pagina = ev.get("pagina")
        onde = f" (pág. {pagina})" if pagina else ""
        linhas_texto += [f"{rotulo}{onde}:", f'  "{trecho}"', f"  {link}", ""]
        blocos_html.append(
            "<blockquote>"
            f"<p>{html.escape(rotulo)}{html.escape(onde)}</p>"
            f"<p><em>“{html.escape(trecho)}”</em></p>"
            f'<p><a href="{html.escape(link, quote=True)}">abrir fonte original</a></p>'
            "</blockquote>"
        )
    if feedback_base_url:
        base = feedback_base_url.rstrip("/")
        url_util = f"{base}/alertas/{alerta.id}/util"
        url_inutil = f"{base}/alertas/{alerta.id}/inutil"
        linhas_texto += [f"Este alerta foi útil? sim: {url_util} | não: {url_inutil}"]
        blocos_html.append(
            f'<p><a href="{html.escape(url_util, quote=True)}">útil</a> · '
            f'<a href="{html.escape(url_inutil, quote=True)}">não útil</a></p>'
        )
    blocos_html.append(f"<p style='color:#777;font-size:12px'>{html.escape(DISCLAIMER)}</p>")
    linhas_texto.append(DISCLAIMER)

    return EmailAlerta(
        para=[],  # preenchido pelo job (destinatários são config, não conteúdo)
        de="",
        assunto=assunto,
        texto="\n".join(linhas_texto),
        html="\n".join(blocos_html),
        idempotency_key=f"alerta-{alerta.id}",
    )


@dataclass
class EnviadorConsole:
    """Dry-run: imprime e guarda (espião dos testes). Sem chave = este."""

    emails: list[EmailAlerta] = field(default_factory=list)

    def enviar(self, email: EmailAlerta) -> str:
        self.emails.append(email)
        print(f"[console] {email.assunto} -> {', '.join(email.para)}")
        return "console"


class EnviadorResend:
    """Envio real via Resend (decisão do Beny, 2026-07-14; §6.7)."""

    def __init__(self, api_key: str, cliente: httpx.Client | None = None) -> None:
        self._api_key = api_key
        self._cliente = cliente or httpx.Client(timeout=30)

    def enviar(self, email: EmailAlerta) -> str:
        resposta = self._cliente.post(
            _RESEND_URL,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Idempotency-Key": email.idempotency_key,
            },
            json={
                "from": email.de,
                "to": email.para,
                "subject": email.assunto,
                "text": email.texto,
                "html": email.html,
            },
        )
        if resposta.is_error:
            # o corpo do Resend explica o motivo (ex.: free tier só envia ao
            # dono da conta) — sem ele a carta DLQ vira só "403"
            raise RuntimeError(f"resend {resposta.status_code}: {resposta.text[:300]}")
        return str(resposta.json()["id"])
