"""P3.1a — read-model dos números fundamentais (api/numeros.py).

Os seeds usam os VALORES REAIS da Direcional (código CVM 21350), copiados do
banco de produção em 2026-07-16 (metodologia: fixture real, nunca número
inventado que "parece" CVM). O company_id do seed é o primeiro do universo de
teste — a identidade da empresa é irrelevante para a aritmética.

O que o dado real ensinou (validação de 2026-07-16, antes deste código):
- cd_conta sozinho NÃO identifica conta: 3.05 é EBIT em 88 empresas, mas é
  "Resultado Antes dos Tributos sobre o Lucro" nos bancos → guarda de ds_conta;
- o LPA mora no FILHO com ds_conta='ON' (3.99.01.01 na maioria, mas não sempre);
  o pai 3.99.01 vale zero na Petrobras e na Direcional;
- a DRE do ITR tem tri isolado (dt_fim - dt_ini de 89-91 dias) e acumulado;
- o DFC só existe acumulado → tri por diferença de acumulados consecutivos;
  o 4T (DRE e DFC) vem pronto de financials_derived (§15.5).
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Company, Financial, FinancialDerived

pytestmark = pytest.mark.integration

_ENTREGA = datetime(2026, 5, 15, 3, 0, tzinfo=UTC)


def _empresa(sessao: Session) -> int:
    empresa = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
    assert empresa is not None
    return empresa.id


def _fin(
    sessao: Session,
    company_id: int,
    *,
    demonstracao: str,
    cd_conta: str,
    ds_conta: str,
    vl_conta: str,
    dt_refer: date,
    dt_ini: date | None,
    dt_fim: date,
    doc_type: str = "ITR",
    versao: int = 1,
    consolidado: bool = True,
) -> None:
    sessao.add(
        Financial(
            company_id=company_id,
            doc_type=doc_type,
            dt_refer=dt_refer,
            dt_entrega=_ENTREGA,
            versao=versao,
            consolidado=consolidado,
            demonstracao=demonstracao,
            moeda="REAL",
            escala_aplicada=True,
            dt_ini_exerc=dt_ini,
            dt_fim_exerc=dt_fim,
            coluna_df=None,
            cd_conta=cd_conta,
            ds_conta=ds_conta,
            vl_conta=Decimal(vl_conta),
        )
    )


def _derivada(
    sessao: Session,
    company_id: int,
    *,
    periodo: str,
    demonstracao: str,
    cd_conta: str,
    ds_conta: str,
    valor: str,
) -> None:
    sessao.add(
        FinancialDerived(
            company_id=company_id,
            periodo=periodo,
            metrica=None,
            demonstracao=demonstracao,
            cd_conta=cd_conta,
            ds_conta=ds_conta,
            consolidado=True,
            valor=Decimal(valor),
            metodo="derivado_4t",
            versao_pipeline="4t-v1",
        )
    )


# Trimestres isolados REAIS da DRE da Direcional: (dt_refer, ini, fim, conta, valor)
_DRE_DIRECIONAL = [
    (date(2025, 3, 31), date(2025, 1, 1), date(2025, 3, 31), "3.01", "894132000"),
    (date(2025, 3, 31), date(2025, 1, 1), date(2025, 3, 31), "3.03", "345281000"),
    (date(2025, 3, 31), date(2025, 1, 1), date(2025, 3, 31), "3.05", "196450000"),
    (date(2025, 3, 31), date(2025, 1, 1), date(2025, 3, 31), "3.11", "191452000"),
    (date(2025, 6, 30), date(2025, 4, 1), date(2025, 6, 30), "3.01", "1065210000"),
    (date(2025, 6, 30), date(2025, 4, 1), date(2025, 6, 30), "3.03", "414228000"),
    (date(2025, 6, 30), date(2025, 4, 1), date(2025, 6, 30), "3.05", "225012000"),
    (date(2025, 6, 30), date(2025, 4, 1), date(2025, 6, 30), "3.11", "220643000"),
    (date(2025, 9, 30), date(2025, 7, 1), date(2025, 9, 30), "3.01", "1157823000"),
    (date(2025, 9, 30), date(2025, 7, 1), date(2025, 9, 30), "3.03", "463800000"),
    (date(2025, 9, 30), date(2025, 7, 1), date(2025, 9, 30), "3.05", "283078000"),
    (date(2025, 9, 30), date(2025, 7, 1), date(2025, 9, 30), "3.11", "282974000"),
    (date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31), "3.01", "1164527000"),
    (date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31), "3.03", "473412000"),
    (date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31), "3.05", "292634000"),
    (date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31), "3.11", "267534000"),
]
_DS_CONTA = {
    "3.01": "Receita de Venda de Bens e/ou Serviços",
    "3.03": "Resultado Bruto",
    "3.05": "Resultado Antes do Resultado Financeiro e dos Tributos",
    "3.11": "Lucro/Prejuízo Consolidado do Período",
}
# 4T REAL derivado (financials_derived, metodo=derivado_4t)
_DERIVADAS_2025T4 = [
    ("DRE", "3.01", "Receita de Venda de Bens e/ou Serviços", "1225843000"),
    ("DRE", "3.03", "Resultado Bruto", "499108000"),
    ("DRE", "3.05", "Resultado Antes do Resultado Financeiro e dos Tributos", "298595000"),
    ("DRE", "3.11", "Lucro/Prejuízo Consolidado do Período", "284623000"),
    ("DFC_MI", "6.01", "Caixa Líquido Atividades Operacionais", "129643000"),
]
# DFC acumulado REAL (6.01): T1=97132; 6M=118052; 9M=268780; 1T26=131269 (mil)
_DFC_ACUMULADOS = [
    (date(2025, 3, 31), date(2025, 1, 1), date(2025, 3, 31), "97132000"),
    (date(2025, 6, 30), date(2025, 1, 1), date(2025, 6, 30), "118052000"),
    (date(2025, 9, 30), date(2025, 1, 1), date(2025, 9, 30), "268780000"),
    (date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31), "131269000"),
]


def _semear_dre(sessao: Session, company_id: int) -> None:
    for dt_refer, ini, fim, conta, valor in _DRE_DIRECIONAL:
        _fin(
            sessao,
            company_id,
            demonstracao="DRE",
            cd_conta=conta,
            ds_conta=_DS_CONTA[conta],
            vl_conta=valor,
            dt_refer=dt_refer,
            dt_ini=ini,
            dt_fim=fim,
        )
        # o ITR real traz TAMBÉM o acumulado da mesma conta (272d) — deve ser ignorado
        if dt_refer == date(2025, 9, 30):
            _fin(
                sessao,
                company_id,
                demonstracao="DRE",
                cd_conta=conta,
                ds_conta=_DS_CONTA[conta],
                vl_conta="3117165000",
                dt_refer=dt_refer,
                dt_ini=date(2025, 1, 1),
                dt_fim=fim,
            )
    for demonstracao, conta, ds, valor in _DERIVADAS_2025T4:
        _derivada(
            sessao,
            company_id,
            periodo="2025T4",
            demonstracao=demonstracao,
            cd_conta=conta,
            ds_conta=ds,
            valor=valor,
        )


def test_serie_receita_junta_tris_isolados_e_4t_derivado(banco: sa.Engine) -> None:
    from api.numeros import coletar_series

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_dre(sessao, company_id)
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    assert series["receita"] == {
        (2025, 1): Decimal("894132000"),
        (2025, 2): Decimal("1065210000"),
        (2025, 3): Decimal("1157823000"),
        (2025, 4): Decimal("1225843000"),
        (2026, 1): Decimal("1164527000"),
    }


def test_leitura_usa_ultima_versao_reapresentada(banco: sa.Engine) -> None:
    from api.numeros import coletar_series

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        for versao, valor in ((1, "894132000"), (2, "900000000")):
            _fin(
                sessao,
                company_id,
                demonstracao="DRE",
                cd_conta="3.01",
                ds_conta=_DS_CONTA["3.01"],
                vl_conta=valor,
                dt_refer=date(2025, 3, 31),
                dt_ini=date(2025, 1, 1),
                dt_fim=date(2025, 3, 31),
                versao=versao,
            )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    assert series["receita"] == {(2025, 1): Decimal("900000000")}


def test_dfc_tri_por_diferenca_de_acumulados(banco: sa.Engine) -> None:
    from api.numeros import coletar_series

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        for dt_refer, ini, fim, valor in _DFC_ACUMULADOS:
            _fin(
                sessao,
                company_id,
                demonstracao="DFC_MI",
                cd_conta="6.01",
                ds_conta="Caixa Líquido Atividades Operacionais",
                vl_conta=valor,
                dt_refer=dt_refer,
                dt_ini=ini,
                dt_fim=fim,
            )
        # a DFP anual acumulada NÃO pode virar "tri" por diferença aqui: o 4T
        # canônico vem de financials_derived (§15.5)
        _fin(
            sessao,
            company_id,
            demonstracao="DFC_MI",
            cd_conta="6.01",
            ds_conta="Caixa Líquido Atividades Operacionais",
            vl_conta="398423000",
            dt_refer=date(2025, 12, 31),
            dt_ini=date(2025, 1, 1),
            dt_fim=date(2025, 12, 31),
            doc_type="DFP",
        )
        _derivada(
            sessao,
            company_id,
            periodo="2025T4",
            demonstracao="DFC_MI",
            cd_conta="6.01",
            ds_conta="Caixa Líquido Atividades Operacionais",
            valor="129643000",
        )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    assert series["ocf"] == {
        (2025, 1): Decimal("97132000"),
        (2025, 2): Decimal("20920000"),  # 118052 - 97132
        (2025, 3): Decimal("150728000"),  # 268780 - 118052
        (2025, 4): Decimal("129643000"),  # derivado_4t
        (2026, 1): Decimal("131269000"),
    }


def test_dfc_nao_deriva_tri_sobre_buraco_de_acumulado(banco: sa.Engine) -> None:
    """Sem o acumulado 6M, 9M - 3M NÃO pode virar 'T3' (seria número errado)."""
    from api.numeros import coletar_series

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        for dt_refer, ini, fim, valor in _DFC_ACUMULADOS:
            if dt_refer == date(2025, 6, 30):
                continue  # buraco no 6M
            _fin(
                sessao,
                company_id,
                demonstracao="DFC_MI",
                cd_conta="6.01",
                ds_conta="Caixa Líquido Atividades Operacionais",
                vl_conta=valor,
                dt_refer=dt_refer,
                dt_ini=ini,
                dt_fim=fim,
            )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    assert series["ocf"] == {
        (2025, 1): Decimal("97132000"),
        (2026, 1): Decimal("131269000"),
    }


def test_lpa_vem_do_filho_on(banco: sa.Engine) -> None:
    """O pai 3.99.01 vale ZERO no dado real; o valor mora no filho ds_conta='ON'."""
    from api.numeros import coletar_series

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        tri = (date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31))
        for conta, ds, valor in (
            ("3.99.01", "Lucro Básico por Ação", "0"),
            ("3.99.01.01", "ON", "0.41"),
            ("3.99.01.02", "PN", "0.45"),
            ("3.99.02", "Lucro Diluído por Ação", "0"),
            ("3.99.02.01", "ON", "0.40"),
        ):
            _fin(
                sessao,
                company_id,
                demonstracao="DRE",
                cd_conta=conta,
                ds_conta=ds,
                vl_conta=valor,
                dt_refer=tri[0],
                dt_ini=tri[1],
                dt_fim=tri[2],
            )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    assert series["lpa_basico"] == {(2026, 1): Decimal("0.41")}
    assert series["lpa_diluido"] == {(2026, 1): Decimal("0.40")}


def test_ebit_de_banco_nao_casa_ds_conta(banco: sa.Engine) -> None:
    """3.05 de banco é 'Resultado Antes dos Tributos' (real do Bradesco) — NÃO é EBIT."""
    from api.numeros import coletar_series, indicadores_tier1

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _fin(
            sessao,
            company_id,
            demonstracao="DRE",
            cd_conta="3.05",
            ds_conta="Resultado Antes dos Tributos sobre o Lucro",
            vl_conta="123000000",
            dt_refer=date(2026, 3, 31),
            dt_ini=date(2026, 1, 1),
            dt_fim=date(2026, 3, 31),
        )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    assert "ebit" not in series
    indicadores = indicadores_tier1(series)
    assert indicadores["ebit_ltm"].valor is None
    assert indicadores["ebit_ltm"].motivo_nd is not None


def test_bp_divida_liquida_e_liquidez(banco: sa.Engine) -> None:
    """BP REAL da Direcional em 2026-03-31 (posição, sem dt_ini)."""
    from api.numeros import coletar_series, indicadores_tier1

    bp = [
        ("BPA", "1", "Ativo Total", "13916924000"),
        ("BPA", "1.01", "Ativo Circulante", "6667189000"),
        ("BPA", "1.01.01", "Caixa e Equivalentes de Caixa", "1662196000"),
        ("BPA", "1.01.02", "Aplicações Financeiras", "758566000"),
        ("BPP", "2.01", "Passivo Circulante", "1566257000"),
        ("BPP", "2.01.04", "Empréstimos e Financiamentos", "293926000"),
        ("BPP", "2.02.01", "Empréstimos e Financiamentos", "2869430000"),
        ("BPP", "2.03", "Patrimônio Líquido Consolidado", "2550138000"),
    ]
    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        for demonstracao, conta, ds, valor in bp:
            _fin(
                sessao,
                company_id,
                demonstracao=demonstracao,
                cd_conta=conta,
                ds_conta=ds,
                vl_conta=valor,
                dt_refer=date(2026, 3, 31),
                dt_ini=None,
                dt_fim=date(2026, 3, 31),
            )
    with Session(banco) as sessao:
        indicadores = indicadores_tier1(coletar_series(sessao, company_id))
    assert indicadores["pl"].valor == Decimal("2550138000")
    assert indicadores["divida_bruta"].valor == Decimal("3163356000")
    assert indicadores["divida_liquida"].valor == Decimal("742594000")
    assert indicadores["divida_liquida"].metodo is not None  # derivado: método visível
    liquidez = indicadores["liquidez_corrente"].valor
    assert liquidez is not None
    assert float(liquidez) == pytest.approx(4.2568, abs=1e-3)


def test_ltm_margens_e_yoy_com_dado_real(banco: sa.Engine) -> None:
    from api.numeros import coletar_series, indicadores_tier1

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_dre(sessao, company_id)
    with Session(banco) as sessao:
        indicadores = indicadores_tier1(coletar_series(sessao, company_id))

    assert indicadores["receita_ltm"].valor == Decimal("4613403000")
    assert indicadores["receita_ltm"].periodo == "LTM 2026T1"
    assert indicadores["receita_ltm"].metodo is None  # oficial direto
    assert indicadores["lucro_liquido_ltm"].valor == Decimal("1055774000")
    assert indicadores["ebit_ltm"].valor == Decimal("1099319000")

    margem_bruta = indicadores["margem_bruta_ltm"].valor
    margem_liquida = indicadores["margem_liquida_ltm"].valor
    receita_yoy = indicadores["receita_yoy"].valor
    assert margem_bruta is not None and margem_liquida is not None and receita_yoy is not None
    assert float(margem_bruta) == pytest.approx(40.11, abs=0.01)
    assert float(margem_liquida) == pytest.approx(22.89, abs=0.01)
    assert float(receita_yoy) == pytest.approx(30.24, abs=0.01)  # 1T26 vs 1T25
    assert indicadores["receita_yoy"].periodo == "2026T1 vs 2025T1"


def test_ltm_incompleto_vira_nd(banco: sa.Engine) -> None:
    """Só 2 tris na série → LTM não existe (nunca anualizar em silêncio)."""
    from api.numeros import coletar_series, indicadores_tier1

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        for dt_refer, ini, fim, conta, valor in _DRE_DIRECIONAL:
            if dt_refer not in (date(2025, 9, 30), date(2026, 3, 31)):
                continue
            _fin(
                sessao,
                company_id,
                demonstracao="DRE",
                cd_conta=conta,
                ds_conta=_DS_CONTA[conta],
                vl_conta=valor,
                dt_refer=dt_refer,
                dt_ini=ini,
                dt_fim=fim,
            )
    with Session(banco) as sessao:
        indicadores = indicadores_tier1(coletar_series(sessao, company_id))
    assert indicadores["receita_ltm"].valor is None
    assert indicadores["receita_ltm"].motivo_nd is not None


def test_individual_nao_contamina_consolidado(banco: sa.Engine) -> None:
    from api.numeros import coletar_series

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _fin(
            sessao,
            company_id,
            demonstracao="DRE",
            cd_conta="3.01",
            ds_conta=_DS_CONTA["3.01"],
            vl_conta="111",
            dt_refer=date(2026, 3, 31),
            dt_ini=date(2026, 1, 1),
            dt_fim=date(2026, 3, 31),
            consolidado=False,
        )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    assert "receita" not in series
