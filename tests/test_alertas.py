"""Etapa 10 — alertas: migração, motor de regras §13.2, fila de revisão.

Fixtures seguem o formato REAL dos payloads de produção (extractions de call
e de fato relevante, sinais da Etapa 9) — nunca dado inventado que "parece"
o formato (CLAUDE.md). O motor é 100% determinístico (§14): estes testes
não tocam LLM nem rede.
"""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration


def _alerta(**kwargs: object) -> object:
    """Linha válida de alerts; kwargs sobrescrevem campos."""
    from core.models import Alert

    base: dict[str, object] = {
        "company_id": 1,
        "tipo": "red_flag_nova",
        "severidade": "media_alta",
        "titulo": "Novo fator de risco no FRE 2025 da Petrobras",
        "corpo": "O FRE 2025 traz um fator de risco que não existia em 2024.",
        "evidencias": [
            {
                "rotulo": "FRE 2025, seção 4.1",
                "trecho": "riscos cibernéticos podem afetar as operações",
                "link": "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?x=1",
                "pagina": None,
            }
        ],
        "referencia": "mudanca_fator_risco:2024->2025:abcd1234efgh5678",
        "status": "pendente_revisao",
        "detalhe": {"red_flag_id": 1},
        "data_evento": None,
        "criado_em": datetime.now(tz=UTC),
        "versao_pipeline": "alertas-v1",
    }
    base.update(kwargs)
    return Alert(**base)


def test_migracao_cria_tabela_alerts(banco: sa.Engine) -> None:
    """Tabela alerts (§12.2 + desvios registrados): colunas, CHECKs REAIS de
    enum no banco (tipo §13.2, severidade própria, status da fila, feedback),
    e a UNIQUE (company_id, tipo, referencia) SEM versao_pipeline — recompute
    com régua nova NÃO re-alerta (ledger point-in-time)."""
    inspector = sa.inspect(banco)
    colunas = {c["name"] for c in inspector.get_columns("alerts")}
    assert {
        "company_id",
        "tipo",
        "severidade",
        "titulo",
        "corpo",
        "evidencias",
        "referencia",
        "status",
        "detalhe",
        "data_evento",
        "criado_em",
        "revisado_por",
        "revisado_em",
        "enviado_em",
        "feedback",
        "versao_pipeline",
    } <= colunas

    with Session(banco) as sessao, sessao.begin():
        sessao.add(_alerta())

    # CHECK de enum é DO BANCO (não só do ORM): INSERT cru com valor fora da
    # taxonomia é barrado — camada 2 do padrão da Etapa 9.
    for coluna, lixo in (("tipo", "tipo_inventado"), ("severidade", "urgente"), ("status", "ok")):
        params: dict[str, object] = {
            "tipo": "tom_drift",
            "severidade": "alta",
            "status": "pendente_revisao",
            coluna: lixo,
        }
        with (
            pytest.raises(sa.exc.IntegrityError, match=f"ck_alerts_alert_{coluna}"),
            banco.begin() as conn,
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO alerts (company_id, tipo, severidade, titulo, corpo,"
                    " evidencias, referencia, status, criado_em, versao_pipeline)"
                    " VALUES (1, :tipo, :severidade, 't', 'c', '[]'::jsonb, 'ref-cru',"
                    " :status, now(), 'alertas-v1')"
                ),
                params,
            )

    # UNIQUE (company_id, tipo, referencia): mesmo alerta sob OUTRA
    # versao_pipeline colide — a chave deliberadamente não inclui a versão.
    with (
        pytest.raises(sa.exc.IntegrityError, match="uq_alerts_company_id"),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(_alerta(versao_pipeline="alertas-v2"))

    # feedback é enum com CHECK e nasce NULL (botões útil/não útil, Etapa 11).
    with (
        pytest.raises(sa.exc.IntegrityError, match="ck_alerts_alert_feedback"),
        banco.begin() as conn,
    ):
        conn.execute(
            sa.text(
                "INSERT INTO alerts (company_id, tipo, severidade, titulo, corpo,"
                " evidencias, referencia, status, criado_em, versao_pipeline, feedback)"
                " VALUES (1, 'tom_drift', 'alta', 't', 'c', '[]'::jsonb, 'ref-fb',"
                " 'pendente_revisao', now(), 'alertas-v1', 'talvez')"
            )
        )
