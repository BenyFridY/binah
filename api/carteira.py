"""CRUD de carteira (§12.2) — a posição é segredo comercial (§7.8).

Toda mutação vai ao audit_log (`quem` = revisor do piloto). DELETE é soft
(removido_em) — a linha persiste como histórico auditável.
"""

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.models import AuditLog, Company, Portfolio, PortfolioPosition


class CarteiraResumo(BaseModel):
    id: int
    nome: str
    org_id: int


class PosicaoResumo(BaseModel):
    codigo_cvm: int
    nome_pregao: str
    adicionado_em: str


class PosicaoNova(BaseModel):
    codigo_cvm: int


def _auditar(sessao: Session, quem: str, o_que: str, detalhe: dict[str, Any]) -> None:
    sessao.add(AuditLog(quem=quem, o_que=o_que, quando=datetime.now(tz=UTC), detalhe=detalhe))


def rotas_carteira(engine: sa.Engine, *, revisor: str) -> APIRouter:
    rotas = APIRouter(prefix="/api/carteiras")

    def _carteira(carteira_id: int, sessao: Session) -> Portfolio:
        carteira = sessao.get(Portfolio, carteira_id)
        if carteira is None:
            raise HTTPException(status_code=404, detail="carteira inexistente")
        return carteira

    @rotas.get("")
    def listar() -> list[CarteiraResumo]:
        with Session(engine) as sessao:
            return [
                CarteiraResumo(id=c.id, nome=c.nome, org_id=c.org_id)
                for c in sessao.execute(sa.select(Portfolio).order_by(Portfolio.id)).scalars()
            ]

    @rotas.get("/{carteira_id}/posicoes")
    def posicoes(carteira_id: int) -> list[PosicaoResumo]:
        with Session(engine) as sessao:
            _carteira(carteira_id, sessao)
            linhas = sessao.execute(
                sa.select(PortfolioPosition, Company)
                .join(Company, PortfolioPosition.company_id == Company.id)
                .where(
                    PortfolioPosition.portfolio_id == carteira_id,
                    PortfolioPosition.removido_em.is_(None),
                )
                .order_by(Company.nome_pregao)
            ).all()
            return [
                PosicaoResumo(
                    codigo_cvm=company.codigo_cvm,
                    nome_pregao=company.nome_pregao,
                    adicionado_em=posicao.adicionado_em.isoformat(),
                )
                for posicao, company in linhas
            ]

    @rotas.post("/{carteira_id}/posicoes")
    def adicionar(carteira_id: int, corpo: PosicaoNova, resposta: Response) -> dict[str, str]:
        with Session(engine) as sessao, sessao.begin():
            _carteira(carteira_id, sessao)
            company = sessao.execute(
                sa.select(Company).where(Company.codigo_cvm == corpo.codigo_cvm)
            ).scalar_one_or_none()
            if company is None:
                raise HTTPException(status_code=404, detail="empresa fora do universo")
            viva = sessao.execute(
                sa.select(PortfolioPosition).where(
                    PortfolioPosition.portfolio_id == carteira_id,
                    PortfolioPosition.company_id == company.id,
                    PortfolioPosition.removido_em.is_(None),
                )
            ).scalar_one_or_none()
            if viva is not None:
                resposta.status_code = 200  # já está: no-op idempotente
                return {"status": "ja_na_carteira"}
            sessao.add(
                PortfolioPosition(
                    portfolio_id=carteira_id,
                    company_id=company.id,
                    lente="equity",
                    adicionado_em=datetime.now(tz=UTC),
                )
            )
            _auditar(
                sessao,
                revisor,
                "posicao_adicionada",
                {"carteira_id": carteira_id, "codigo_cvm": corpo.codigo_cvm},
            )
            resposta.status_code = 201
            return {"status": "adicionada"}

    @rotas.delete("/{carteira_id}/posicoes/{codigo_cvm}")
    def remover(carteira_id: int, codigo_cvm: int) -> dict[str, str]:
        with Session(engine) as sessao, sessao.begin():
            _carteira(carteira_id, sessao)
            viva = sessao.execute(
                sa.select(PortfolioPosition)
                .join(Company, PortfolioPosition.company_id == Company.id)
                .where(
                    PortfolioPosition.portfolio_id == carteira_id,
                    Company.codigo_cvm == codigo_cvm,
                    PortfolioPosition.removido_em.is_(None),
                )
            ).scalar_one_or_none()
            if viva is None:
                raise HTTPException(status_code=404, detail="posição não está na carteira")
            viva.removido_em = datetime.now(tz=UTC)  # soft: histórico preservado
            _auditar(
                sessao,
                revisor,
                "posicao_removida",
                {"carteira_id": carteira_id, "codigo_cvm": codigo_cvm},
            )
            return {"status": "removida"}

    return rotas
