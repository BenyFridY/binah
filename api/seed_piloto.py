"""Seed do piloto (Etapa 11): 1 org + 1 user (founder) + carteira default.

Idempotente: rodar de novo não duplica nada. A carteira default nasce com as
empresas-teste que existirem no universo (as 5 da Etapa 7+).

Uso: uv run python -m api.seed_piloto
"""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, Org, Portfolio, PortfolioPosition, User
from ingestion.carga_fre import EMPRESAS_TESTE_CVM
from ingestion.pipeline import registrar_execucao

JOB_SEED = "seed_piloto"
ORG_PILOTO = "piloto"
CARTEIRA_PADRAO = "default"


def executar_seed(engine: sa.Engine, *, email: str) -> None:
    with registrar_execucao(engine, JOB_SEED) as execucao:
        agora = datetime.now(tz=UTC)
        with Session(engine) as sessao, sessao.begin():
            org = sessao.execute(sa.select(Org).where(Org.nome == ORG_PILOTO)).scalar_one_or_none()
            if org is None:
                org = Org(nome=ORG_PILOTO, plano="piloto", seats=1, criado_em=agora)
                sessao.add(org)
                sessao.flush()
            user = sessao.execute(sa.select(User).where(User.email == email)).scalar_one_or_none()
            if user is None:
                sessao.add(User(org_id=org.id, email=email, role="founder", criado_em=agora))
            carteira = sessao.execute(
                sa.select(Portfolio).where(
                    Portfolio.org_id == org.id, Portfolio.nome == CARTEIRA_PADRAO
                )
            ).scalar_one_or_none()
            if carteira is None:
                carteira = Portfolio(org_id=org.id, nome=CARTEIRA_PADRAO, criado_em=agora)
                sessao.add(carteira)
                sessao.flush()

            adicionadas = 0
            for codigo in EMPRESAS_TESTE_CVM:
                company = sessao.execute(
                    sa.select(Company).where(Company.codigo_cvm == codigo)
                ).scalar_one_or_none()
                if company is None:
                    continue
                viva = sessao.execute(
                    sa.select(PortfolioPosition).where(
                        PortfolioPosition.portfolio_id == carteira.id,
                        PortfolioPosition.company_id == company.id,
                        PortfolioPosition.removido_em.is_(None),
                    )
                ).scalar_one_or_none()
                if viva is None:
                    sessao.add(
                        PortfolioPosition(
                            portfolio_id=carteira.id,
                            company_id=company.id,
                            lente="equity",
                            adicionado_em=agora,
                        )
                    )
                    adicionadas += 1
            execucao.docs_processados = adicionadas


def main() -> int:
    settings = Settings()
    email = settings.alerts_email_para
    if not email:
        raise SystemExit("ALERTS_EMAIL_PARA ausente no .env — o user do piloto precisa de e-mail")
    executar_seed(sa.create_engine(settings.database_url), email=email)
    print("seed_piloto: org/user/carteira garantidos")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
