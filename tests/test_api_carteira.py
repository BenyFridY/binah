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


# ---------------------------------------------------------------------------
# CRUD da carteira via API + seed do piloto + auditoria
# ---------------------------------------------------------------------------


def _cliente(banco: sa.Engine) -> object:
    from fastapi.testclient import TestClient

    from api.app import criar_app
    from core.config import Settings

    return TestClient(criar_app(banco, settings=Settings()))


def _codigos(banco: sa.Engine) -> list[int]:
    from core.models import Company

    with Session(banco) as sessao:
        return list(sessao.execute(sa.select(Company.codigo_cvm).order_by(Company.id)).scalars())


def test_seed_piloto_idempotente_cria_org_user_e_carteira(banco: sa.Engine) -> None:
    """Seed do piloto: 1 org + 1 user + 1 carteira default; rodar 2x não duplica."""
    from api.seed_piloto import executar_seed
    from core.models import Org, Portfolio, User

    for _ in range(2):
        executar_seed(banco, email="beny@example.com")
    with Session(banco) as sessao:
        assert sessao.execute(sa.select(sa.func.count()).select_from(Org)).scalar_one() == 1
        assert sessao.execute(sa.select(sa.func.count()).select_from(User)).scalar_one() == 1
        carteira = sessao.execute(sa.select(Portfolio)).scalar_one()
        assert carteira.nome == "default"


def test_carteira_adiciona_posicao_com_audit_log_e_duplicada_e_noop(banco: sa.Engine) -> None:
    from api.seed_piloto import executar_seed
    from core.models import AuditLog

    executar_seed(banco, email="beny@example.com")
    cliente = _cliente(banco)
    codigo = _codigos(banco)[0]
    (carteira,) = cliente.get("/api/carteiras").json()  # type: ignore[attr-defined]

    resposta = cliente.post(  # type: ignore[attr-defined]
        f"/api/carteiras/{carteira['id']}/posicoes", json={"codigo_cvm": codigo}
    )
    assert resposta.status_code == 201
    de_novo = cliente.post(  # type: ignore[attr-defined]
        f"/api/carteiras/{carteira['id']}/posicoes", json={"codigo_cvm": codigo}
    )
    assert de_novo.status_code == 200  # já estava: no-op idempotente

    posicoes = cliente.get(f"/api/carteiras/{carteira['id']}/posicoes").json()  # type: ignore[attr-defined]
    assert [p["codigo_cvm"] for p in posicoes] == [codigo]
    with Session(banco) as sessao:
        acoes = list(sessao.execute(sa.select(AuditLog.o_que)).scalars())
        assert "posicao_adicionada" in acoes

    # empresa fora do universo -> 404, nada gravado
    assert (
        cliente.post(  # type: ignore[attr-defined]
            f"/api/carteiras/{carteira['id']}/posicoes", json={"codigo_cvm": 999999}
        ).status_code
        == 404
    )


def test_carteira_remove_posicao_soft_e_auditada(banco: sa.Engine) -> None:
    from api.seed_piloto import executar_seed
    from core.models import AuditLog, PortfolioPosition

    executar_seed(banco, email="beny@example.com")
    cliente = _cliente(banco)
    codigo = _codigos(banco)[0]
    (carteira,) = cliente.get("/api/carteiras").json()  # type: ignore[attr-defined]
    cliente.post(f"/api/carteiras/{carteira['id']}/posicoes", json={"codigo_cvm": codigo})  # type: ignore[attr-defined]

    resposta = cliente.delete(f"/api/carteiras/{carteira['id']}/posicoes/{codigo}")  # type: ignore[attr-defined]
    assert resposta.status_code == 200
    assert cliente.get(f"/api/carteiras/{carteira['id']}/posicoes").json() == []  # type: ignore[attr-defined]
    with Session(banco) as sessao:
        linha = sessao.execute(sa.select(PortfolioPosition)).scalar_one()
        assert linha.removido_em is not None  # soft: a linha persiste
        acoes = list(sessao.execute(sa.select(AuditLog.o_que)).scalars())
        assert "posicao_removida" in acoes
