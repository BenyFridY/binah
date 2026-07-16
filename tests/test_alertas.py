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


# ---------------------------------------------------------------------------
# Textos §16.2 (puros — título de 1 linha com direção; corpo de 2-3 frases
# com o contexto longitudinal). O LLM não escreve alerta: é tudo template.
# ---------------------------------------------------------------------------


def _frases(corpo: str) -> int:
    return len([f for f in corpo.split(". ") if f.strip()])


def test_textos_seguem_formato_16_2() -> None:
    from alerts.textos import (
        texto_fato_relevante,
        texto_promessa_abandonada,
        texto_red_flag_nova,
        texto_tom_drift,
        DriftSpeaker,
    )

    # TOM_DRIFT — valores no formato real da série (tone_drifts da Etapa 9).
    titulo, corpo = texto_tom_drift(
        empresa="DIRECIONAL ENGENHARIA S.A.",
        periodo="2026T1",
        dimensao="hedging",
        speakers=[
            DriftSpeaker(
                speaker="Paulo Sousa",
                cargo="Diretor Presidente",
                nota=4,
                media_baseline=2.1,
                sigma=0.6,
                n_baseline=8,
                tier_baseline="mesmo_tipo",
                z=3.2,
                periodo_anterior="2025T4",
                degradado=False,
            )
        ],
    )
    assert "\n" not in titulo and len(titulo) < 140
    assert "em alta" in titulo  # direção: hedging piora SUBINDO
    assert "2026T1" in titulo
    assert 2 <= _frases(corpo) <= 4
    for pedaco in ("Paulo Sousa", "2,1", "0,6", "8 eventos", "3,2σ", "2025T4"):
        assert pedaco in corpo, pedaco
    assert "degradada" not in corpo

    # fonte degradada e dimensão que piora CAINDO mudam direção e adicionam aviso
    titulo2, corpo2 = texto_tom_drift(
        empresa="VALE S.A.",
        periodo="2025T2",
        dimensao="confianca",
        speakers=[
            DriftSpeaker(
                speaker="Gustavo Pimenta",
                cargo=None,
                nota=2,
                media_baseline=4.0,
                sigma=0.5,
                n_baseline=6,
                tier_baseline="todos",
                z=4.0,
                periodo_anterior="2025T1",
                degradado=True,
            )
        ],
    )
    assert "em queda" in titulo2
    assert "degradada" in corpo2

    # PROMESSA_ABANDONADA — contexto longitudinal completo no corpo.
    titulo3, corpo3 = texto_promessa_abandonada(
        empresa="DIRECIONAL ENGENHARIA S.A.",
        metrica="entregas",
        texto_original="devemos entregar 12 mil unidades no ano",
        periodo_origem="2024T2",
        periodos_citados=4,
        ausencias=2,
        ultima_citacao="2025T3",
    )
    assert "\n" not in titulo3 and "entregas" in titulo3
    assert 2 <= _frases(corpo3) <= 4
    for pedaco in ("4 períodos", "2 calls", "2025T3", "2024T2"):
        assert pedaco in corpo3, pedaco

    # RED_FLAG_NOVA (mudanca_fator_risco) — anos extraídos da referência.
    titulo4, corpo4 = texto_red_flag_nova(
        empresa="WEG S.A.",
        tipo_flag="mudanca_fator_risco",
        periodo_abertura="2023",
        referencia_flag="2022->2023:a1b2c3d4e5f60718",
    )
    assert "FRE" in titulo4 and "\n" not in titulo4
    assert "2022" in corpo4 and "2023" in corpo4
    assert 2 <= _frases(corpo4) <= 4

    # FATO_RELEVANTE_MATERIAL — resumo truncado no título; divergência declarada.
    resumo = (
        "A Petróleo Brasileiro S.A. comunica a assinatura de contrato de compra e "
        "venda para aquisição da totalidade das ações de refino da unidade X por "
        "US$ 1,8 bilhão, sujeita às condições precedentes usuais."
    )
    titulo5, corpo5 = texto_fato_relevante(
        empresa="PETRÓLEO BRASILEIRO S.A.",
        tipo_evento="ma",
        resumo=resumo,
        justificativa_materialidade="aquisição relevante frente ao porte da companhia",
        divergencia=False,
        data_entrega="2026-07-15",
    )
    assert "\n" not in titulo5 and len(titulo5) <= 160
    assert "M&A" in titulo5
    assert "divergem" not in corpo5

    _, corpo6 = texto_fato_relevante(
        empresa="PETRÓLEO BRASILEIRO S.A.",
        tipo_evento="rj",
        resumo="Pedido de recuperação judicial da controlada.",
        justificativa_materialidade="evento de crédito",
        divergencia=True,
        data_entrega="2026-07-15",
    )
    assert "divergem" in corpo6  # §7.1: divergência entre passadas é declarada
