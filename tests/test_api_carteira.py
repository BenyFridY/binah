"""Etapa 11, ciclo 11.1 — carteira/org (§12.2) e auditoria (§7.8).

A carteira é segredo comercial da gestora: DELETE é SOFT (removido_em — nada
é deletado, §18) e toda mutação vai ao audit_log. Cifra em repouso/RLS/auth
são pendência pré-deploy registrada (piloto = 127.0.0.1 no laptop).
"""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration


def test_migracao_cria_tabelas_de_carteira(banco: sa.Engine) -> None:
    """As 5 tabelas do §12.2 que faltavam: orgs, users, portfolios,
    portfolio_positions (lente enum com CHECK; UNIQUE parcial de posição
    VIVA — re-adicionar após remoção soft é permitido) e audit_log."""
    inspector = sa.inspect(banco)
    tabelas = set(inspector.get_table_names())
    assert {"orgs", "users", "portfolios", "portfolio_positions", "audit_log"} <= tabelas

    colunas = {c["name"] for c in inspector.get_columns("portfolio_positions")}
    assert {"portfolio_id", "company_id", "lente", "adicionado_em", "removido_em"} <= colunas

    from core.models import Org, Portfolio, PortfolioPosition

    agora = datetime.now(tz=UTC)
    with Session(banco) as sessao, sessao.begin():
        org = Org(nome="piloto", plano="piloto", seats=1, criado_em=agora)
        sessao.add(org)
        sessao.flush()
        carteira = Portfolio(org_id=org.id, nome="default", criado_em=agora)
        sessao.add(carteira)
        sessao.flush()
        sessao.add(
            PortfolioPosition(
                portfolio_id=carteira.id, company_id=1, lente="equity", adicionado_em=agora
            )
        )
        carteira_id = carteira.id

    # lente é enum fechado com CHECK real no banco
    with (
        pytest.raises(sa.exc.IntegrityError, match="ck_portfolio_positions"),
        banco.begin() as conn,
    ):
        conn.execute(
            sa.text(
                "INSERT INTO portfolio_positions (portfolio_id, company_id, lente,"
                " adicionado_em) VALUES (:p, 2, 'divida', now())"
            ),
            {"p": carteira_id},
        )

    # posição VIVA duplicada é barrada pelo UNIQUE parcial…
    with (
        pytest.raises(sa.exc.IntegrityError, match="uq_portfolio_positions_viva"),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(
            PortfolioPosition(
                portfolio_id=carteira_id, company_id=1, lente="equity", adicionado_em=agora
            )
        )

    # …mas após remoção SOFT a mesma empresa pode voltar (histórico preservado)
    with Session(banco) as sessao, sessao.begin():
        viva = sessao.execute(
            sa.select(PortfolioPosition).where(PortfolioPosition.removido_em.is_(None))
        ).scalar_one()
        viva.removido_em = agora
    with Session(banco) as sessao, sessao.begin():
        sessao.add(
            PortfolioPosition(
                portfolio_id=carteira_id, company_id=1, lente="equity", adicionado_em=agora
            )
        )
    with Session(banco) as sessao:
        total = sessao.execute(
            sa.select(sa.func.count()).select_from(PortfolioPosition)
        ).scalar_one()
        assert total == 2  # a removida persiste (nada é deletado)
