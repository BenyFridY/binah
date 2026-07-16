"""Feedback útil/não útil dos e-mails de alerta — a métrica-norte (§16.2).

Os paths são o contrato que alerts/envio.py emite: {base}/alertas/{id}/util.
GET NUNCA muta — scanner de e-mail faz prefetch de GET e falsificaria a
métrica; a página de confirmação faz o POST. O voto vale UMA vez (UPDATE
condicional: só feedback NULL e status 'enviado') e vai ao audit_log.
"""

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from api.carteira import _auditar
from core.models import Alert

_VOTOS = {"util": "útil", "inutil": "não útil"}

_PAGINA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<title>Feedback de alerta — Analista B3</title></head>
<body style="font-family: system-ui; max-width: 32rem; margin: 4rem auto">
{corpo}
</body></html>"""


def rotas_feedback(engine: sa.Engine, *, revisor: str) -> APIRouter:
    rotas = APIRouter(prefix="/alertas")

    def _validar(alerta_id: int, voto: str, sessao: Session) -> Alert:
        if voto not in _VOTOS:
            raise HTTPException(status_code=404, detail="voto desconhecido")
        alerta = sessao.get(Alert, alerta_id)
        if alerta is None:
            raise HTTPException(status_code=404, detail="alerta inexistente")
        return alerta

    @rotas.get("/{alerta_id}/{voto}", response_class=HTMLResponse)
    def confirmar(alerta_id: int, voto: str) -> HTMLResponse:
        with Session(engine) as sessao:
            alerta = _validar(alerta_id, voto, sessao)
            corpo = (
                f"<p>Confirmar que o alerta <strong>{alerta.id}</strong> foi "
                f"<strong>{_VOTOS[voto]}</strong>?</p>"
                f'<form method="post" action="/alertas/{alerta.id}/{voto}">'
                f"<button>confirmar</button></form>"
            )
            return HTMLResponse(_PAGINA.format(corpo=corpo))

    @rotas.post("/{alerta_id}/{voto}", response_class=HTMLResponse)
    def votar(alerta_id: int, voto: str) -> HTMLResponse:
        with Session(engine) as sessao, sessao.begin():
            alerta = _validar(alerta_id, voto, sessao)
            if alerta.status != "enviado":
                raise HTTPException(status_code=409, detail="feedback só vale para alerta enviado")
            resultado = sessao.execute(
                sa.update(Alert)
                .where(
                    Alert.id == alerta_id,
                    Alert.status == "enviado",
                    Alert.feedback.is_(None),  # o primeiro voto vale; repetido = no-op
                )
                .values(feedback=voto)
                .returning(Alert.id)  # decide gravou vs no-op (precedente Etapa 10)
            )
            if resultado.scalar_one_or_none() is not None:
                _auditar(
                    sessao,
                    revisor,
                    "feedback_registrado",
                    {"alerta_id": alerta_id, "voto": voto},
                )
                corpo = "<p>Obrigado — feedback registrado.</p>"
            else:
                corpo = "<p>Este alerta já tinha feedback registrado.</p>"
            return HTMLResponse(_PAGINA.format(corpo=corpo))

    return rotas
