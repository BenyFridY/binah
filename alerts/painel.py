"""Painel admin mínimo da fila de revisão (§7.6) — Etapa 10, ciclo 10.2.

Piloto: roda LOCAL (uvicorn em 127.0.0.1, sem auth — registrado como desvio
consciente; o produto multiusuário é a Etapa 11 em `api/`). O painel e o job
de envio são os ÚNICOS mutadores de status de alerta; transição válida é só
pendente_revisao → {aprovado, morto}, aplicada com UPDATE condicional — duplo
clique e corrida são no-ops. A revisão humana É a checagem final: o revisor
clica o link da evidência antes de aprovar (§7.6).

Uso: uv run python -m alerts.painel  (abre em http://127.0.0.1:8010)
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import sqlalchemy as sa
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Alert, Company

_TRANSICOES = {"aprovar": "aprovado", "matar": "morto"}


def _transicionar(engine: sa.Engine, alerta_id: int, novo_status: str, revisor: str) -> None:
    """UPDATE condicional: só sai de pendente_revisao (corrida/duplo clique = no-op)."""
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(
            sa.update(Alert)
            .where(Alert.id == alerta_id, Alert.status == "pendente_revisao")
            .values(
                status=novo_status,
                revisado_por=revisor,
                revisado_em=datetime.now(tz=UTC),
            )
        )


def criar_painel(engine: sa.Engine, *, revisor: str) -> FastAPI:
    app = FastAPI(title="Analista B3 — fila de revisão de alertas (piloto)")
    templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

    @app.get("/", response_class=HTMLResponse)
    def fila(request: Request, historico: int = 0) -> HTMLResponse:
        with Session(engine) as sessao:
            linhas = sessao.execute(
                sa.select(Alert, Company.nome_pregao)
                .join(Company, Alert.company_id == Company.id)
                .where(Alert.status == "pendente_revisao")
                .order_by(Alert.severidade, Alert.criado_em.desc(), Alert.id)
            ).all()
            # filtro do lote histórico (--desde) em Python: volume de piloto
            itens = [
                (alerta, nome)
                for alerta, nome in linhas
                if bool((alerta.detalhe or {}).get("historico")) == bool(historico)
            ]
            return templates.TemplateResponse(
                request,
                "painel.html",
                {"itens": itens, "historico": historico, "revisor": revisor},
            )

    @app.post("/alertas/{alerta_id}/aprovar")
    def aprovar(alerta_id: int, request: Request) -> RedirectResponse:
        _transicionar(engine, alerta_id, "aprovado", revisor)
        return RedirectResponse(request.headers.get("referer") or "/", status_code=303)

    @app.post("/alertas/{alerta_id}/matar")
    def matar(alerta_id: int, request: Request) -> RedirectResponse:
        _transicionar(engine, alerta_id, "morto", revisor)
        return RedirectResponse(request.headers.get("referer") or "/", status_code=303)

    @app.post("/alertas/lote")
    def lote(
        request: Request,
        acao: Annotated[str, Form()],
        ids: Annotated[list[int], Form()] = [],  # noqa: B006 — Form default do FastAPI
    ) -> RedirectResponse:
        novo_status = _TRANSICOES.get(acao)
        if novo_status is not None:
            for alerta_id in ids:
                _transicionar(engine, alerta_id, novo_status, revisor)
        return RedirectResponse(request.headers.get("referer") or "/", status_code=303)

    return app


def main() -> int:
    import uvicorn

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    app = criar_painel(engine, revisor=settings.alerts_revisor)
    # 127.0.0.1 de propósito: painel sem auth NUNCA sai do laptop no piloto.
    uvicorn.run(app, host="127.0.0.1", port=8010)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
