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
        if dt_refer == date(2025, 9, 30) and conta == "3.01":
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


# ---------------------------------------------------------------------------
# P3.1b — Tier 2: derivados com método rotulado + múltiplos com preço.
# Valores REAIS da Direcional (dump de 2026-07-16). O achado que guia o design:
# o cd_conta do MESMO item de DFC muda entre ITR e DFP da MESMA empresa
# ("Dividendos pagos" é 6.03.02 no ITR e 6.03.03 na DFP) → o 4T derivado de
# financials_derived é PODRE para subitens de DFC (casou rubricas diferentes);
# itens ds-casados derivam o 4T inline (DFP - 9M agregados por ds_conta).
# ---------------------------------------------------------------------------

# (doc_type, dt_refer, cd_conta, ds_conta, valor) — acumulados; dt_ini = 1º/jan
_DFC_ITENS_DIRECIONAL = [
    ("ITR", date(2025, 3, 31), "6.01.01.02", "Depreciação e amortizações", "18020000"),
    ("ITR", date(2025, 3, 31), "6.02.01", "Acréscimo (decréscimo) do imobilizado", "-16023000"),
    ("ITR", date(2025, 3, 31), "6.02.02", "Acréscimo de intangível", "-7064000"),
    ("ITR", date(2025, 3, 31), "6.03.02", "Dividendos pagos", "-299399000"),
    (
        "ITR",
        date(2025, 3, 31),
        "6.03.06",
        "Dividendos pagos a sócios não controladores",
        "-19452000",
    ),
    ("ITR", date(2025, 6, 30), "6.01.01.02", "Depreciação e amortizações", "37748000"),
    ("ITR", date(2025, 6, 30), "6.02.01", "Acréscimo (decréscimo) do imobilizado", "-36485000"),
    ("ITR", date(2025, 6, 30), "6.02.02", "Acréscimo de intangível", "-12945000"),
    ("ITR", date(2025, 6, 30), "6.03.02", "Dividendos pagos", "-299399000"),
    (
        "ITR",
        date(2025, 6, 30),
        "6.03.09",
        "Dividendos pagos a sócios não controladores",
        "-47118000",
    ),
    ("ITR", date(2025, 9, 30), "6.01.01.02", "Depreciação e amortizações", "58052000"),
    ("ITR", date(2025, 9, 30), "6.02.01", "Acréscimo do imobilizado", "-51286000"),
    ("ITR", date(2025, 9, 30), "6.02.02", "Acréscimo de intangível", "-18119000"),
    ("ITR", date(2025, 9, 30), "6.03.02", "Dividendos pagos", "-646063000"),
    (
        "ITR",
        date(2025, 9, 30),
        "6.03.07",
        "Dividendos pagos a sócios não controladores",
        "-74217000",
    ),
    ("DFP", date(2025, 12, 31), "6.01.01.02", "Depreciações e amortizações", "80743000"),
    ("DFP", date(2025, 12, 31), "6.02.02", "Acréscimo de imobilizado", "-64229000"),
    ("DFP", date(2025, 12, 31), "6.02.03", "Acréscimo de intangível", "-15104000"),
    ("DFP", date(2025, 12, 31), "6.02.07", "Imobilizado arrendado", "0"),
    ("DFP", date(2025, 12, 31), "6.03.03", "Dividendos pagos", "-1450771000"),
    (
        "DFP",
        date(2025, 12, 31),
        "6.03.14",
        "Dividendos pagos a sócios não controladores",
        "-113193000",
    ),
    ("ITR", date(2026, 3, 31), "6.01.01.02", "Depreciação e amortizações", "22549000"),
    ("ITR", date(2026, 3, 31), "6.02.01", "Acréscimo (decréscimo) do imobilizado", "-35132000"),
    ("ITR", date(2026, 3, 31), "6.02.02", "Acréscimo de intangível", "-5611000"),
    ("ITR", date(2026, 3, 31), "6.03.02", "Dividendos pagos", "-11897000"),
    (
        "ITR",
        date(2026, 3, 31),
        "6.03.06",
        "Dividendos pagos a sócios não controladores",
        "-32765000",
    ),
]

# tri isolado REAL: 3.06.02 (despesas financeiras), 3.11.01 (controladores), LPA
_DRE_EXTRA_DIRECIONAL = [
    (date(2025, 3, 31), date(2025, 1, 1), "3.06.02", "Despesas Financeiras", "-61290000"),
    (
        date(2025, 3, 31),
        date(2025, 1, 1),
        "3.11.01",
        "Atribuído a Sócios da Empresa Controladora",
        "164516000",
    ),
    (date(2025, 3, 31), date(2025, 1, 1), "3.99.01.01", "ON", "0.95"),
    (date(2025, 6, 30), date(2025, 4, 1), "3.06.02", "Despesas Financeiras", "-79992000"),
    (
        date(2025, 6, 30),
        date(2025, 4, 1),
        "3.11.01",
        "Atribuído a Sócios da Empresa Controladora",
        "183742000",
    ),
    (date(2025, 6, 30), date(2025, 4, 1), "3.99.01.01", "ON", "1.06"),
    (date(2025, 9, 30), date(2025, 7, 1), "3.06.02", "Despesas Financeiras", "-92014000"),
    (
        date(2025, 9, 30),
        date(2025, 7, 1),
        "3.11.01",
        "Atribuído a Sócios da Empresa Controladora",
        "229652000",
    ),
    (date(2025, 9, 30), date(2025, 7, 1), "3.99.01.01", "ON", "0.44"),
    (date(2026, 3, 31), date(2026, 1, 1), "3.06.02", "Despesas Financeiras", "-119807000"),
    (
        date(2026, 3, 31),
        date(2026, 1, 1),
        "3.11.01",
        "Atribuído a Sócios da Empresa Controladora",
        "213160000",
    ),
    (date(2026, 3, 31), date(2026, 1, 1), "3.99.01.01", "ON", "0.41"),
]
_DERIVADAS_EXTRA_2025T4 = [
    ("DRE", "3.06.02", "Despesas Financeiras", "-113765000"),
    ("DRE", "3.11.01", "Atribuído a Sócios da Empresa Controladora", "211432000"),
    ("DRE", "3.99.01.01", "ON", "0.41"),
]
_BP_DIRECIONAL = [
    ("BPA", "1", "Ativo Total", "13916924000"),
    ("BPA", "1.01", "Ativo Circulante", "6667189000"),
    ("BPA", "1.01.01", "Caixa e Equivalentes de Caixa", "1662196000"),
    ("BPA", "1.01.02", "Aplicações Financeiras", "758566000"),
    ("BPP", "2.01", "Passivo Circulante", "1566257000"),
    ("BPP", "2.01.04", "Empréstimos e Financiamentos", "293926000"),
    ("BPP", "2.02.01", "Empréstimos e Financiamentos", "2869430000"),
    ("BPP", "2.03", "Patrimônio Líquido Consolidado", "2550138000"),
]


def _semear_tier2(sessao: Session, company_id: int) -> None:
    """Direcional completa: DRE + extras + DFC (topo e itens) + BP + 4T derivado."""
    _semear_dre(sessao, company_id)
    for dt_refer, ini, conta, ds, valor in _DRE_EXTRA_DIRECIONAL:
        _fin(
            sessao,
            company_id,
            demonstracao="DRE",
            cd_conta=conta,
            ds_conta=ds,
            vl_conta=valor,
            dt_refer=dt_refer,
            dt_ini=ini,
            dt_fim=dt_refer,
        )
    for demonstracao, conta, ds, valor in _DERIVADAS_EXTRA_2025T4:
        _derivada(
            sessao,
            company_id,
            periodo="2025T4",
            demonstracao=demonstracao,
            cd_conta=conta,
            ds_conta=ds,
            valor=valor,
        )
    for doc_type, dt_refer, conta, ds, valor in _DFC_ITENS_DIRECIONAL:
        _fin(
            sessao,
            company_id,
            demonstracao="DFC_MI",
            cd_conta=conta,
            ds_conta=ds,
            vl_conta=valor,
            dt_refer=dt_refer,
            dt_ini=date(dt_refer.year, 1, 1),
            dt_fim=dt_refer,
            doc_type=doc_type,
        )
    # OCF: acumulados ITR (o 4T de 6.01 já entra via _DERIVADAS_2025T4)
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
    for demonstracao, conta, ds, valor in _BP_DIRECIONAL:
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


def _preco(
    sessao: Session,
    company_id: int,
    *,
    simbolo: str,
    fechamento: str,
    volume: int,
    dia: date = date(2026, 7, 16),
) -> None:
    from core.models import Price

    sessao.add(
        Price(
            company_id=company_id,
            simbolo=simbolo,
            data=dia,
            fechamento=Decimal(fechamento),
            fechamento_ajustado=Decimal(fechamento),
            volume=volume,
            fonte="yahoo",
            atualizado_em=_ENTREGA,
        )
    )


def test_ebitda_ltm_ebit_mais_da(banco: sa.Engine) -> None:
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_tier2(sessao, company_id)
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)

    # D&A por tri: 18020; 37748-18020; 58052-37748; 80743-58052 (DFP-9M); 22549
    assert tier2["ebitda_ltm"].valor == Decimal("1184591000")  # 1099319000 + 85272000
    assert tier2["ebitda_ltm"].metodo is not None
    margem = tier2["margem_ebitda_ltm"].valor
    assert margem is not None
    assert float(margem) == pytest.approx(25.68, abs=0.01)


def test_ebitda_sem_da_fica_nd(banco: sa.Engine) -> None:
    """Empresa que não destaca D&A no DFC: EBITDA é n/d, nunca inventado."""
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_dre(sessao, company_id)
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)
    assert tier2["ebitda_ltm"].valor is None
    assert tier2["ebitda_ltm"].motivo_nd is not None


def test_capex_e_fcf_do_dfc(banco: sa.Engine) -> None:
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_tier2(sessao, company_id)
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)

    # capex por tri (imob+intang, sinal invertido): 26343; 19975; 9928 (DFP-9M); 40743
    assert tier2["capex_ltm"].valor == Decimal("96989000")
    assert tier2["fcf_ltm"].valor == Decimal("335571000")  # OCF 432560000 - capex
    assert tier2["fcf_ltm"].metodo is not None


def test_dividendos_excluem_minoritarios_e_ignoram_derived_podre(banco: sa.Engine) -> None:
    """O 4T de subitem de DFC no derived casou rubricas DIFERENTES (código muda
    entre ITR e DFP) — o valor real gravado é -2.9 bi para um ano de -1.45 bi.
    O read-model deriva o 4T inline por ds_conta e IGNORA essas linhas."""
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_tier2(sessao, company_id)
        _derivada(  # linha REAL de financials_derived (o 4T podre)
            sessao,
            company_id,
            periodo="2025T4",
            demonstracao="DFC_MI",
            cd_conta="6.03.03",
            ds_conta="Dividendos pagos",
            valor="-2924849000",
        )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)

    # tri: 0 (T2); 346664; 804708 (DFP-9M, NÃO o derived); 11897 — sem minoritários
    assert tier2["dividendos_ltm"].valor == Decimal("1163269000")
    payout = tier2["payout"].valor
    assert payout is not None
    assert float(payout) == pytest.approx(138.82, abs=0.01)  # / lucro controladores LTM


def test_roe_roa_cobertura_e_net_debt_ebitda(banco: sa.Engine) -> None:
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_tier2(sessao, company_id)
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)

    for chave, esperado in (
        ("roe", 41.40),
        ("roa", 7.59),
        ("cobertura_juros", 2.71),
        ("net_debt_ebitda", 0.63),
    ):
        valor = tier2[chave].valor
        assert valor is not None, chave
        assert float(valor) == pytest.approx(esperado, abs=0.01), chave
        assert tier2[chave].metodo is not None, chave


def test_multiplos_com_preco_real(banco: sa.Engine) -> None:
    """DIRR3 a 12,39 (2026-07-16): ações ≈ lucro controladores / LPA do tri."""
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2, preco_mais_liquido

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_tier2(sessao, company_id)
        _preco(sessao, company_id, simbolo="DIRR3", fechamento="12.39", volume=5887400)
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
        preco = preco_mais_liquido(sessao, company_id)
    assert preco is not None and preco.simbolo == "DIRR3"
    tier2 = indicadores_tier2(series, indicadores_tier1(series), preco)

    acoes = tier2["acoes_estimadas"].valor
    assert acoes is not None
    assert float(acoes) == pytest.approx(519_902_439, rel=1e-6)  # 213160000 / 0.41
    market_cap = tier2["market_cap"].valor
    assert market_cap is not None
    assert float(market_cap) == pytest.approx(6_441_591_219, rel=1e-6)
    for chave, esperado in (
        ("p_l", 7.687),
        ("p_vp", 2.526),
        ("p_s", 1.396),
        ("ev_ebitda", 6.065),
        ("dividend_yield", 18.06),
        ("fcf_yield", 5.21),
        ("bvps", 4.905),
    ):
        valor = tier2[chave].valor
        assert valor is not None, chave
        assert float(valor) == pytest.approx(esperado, abs=0.01), chave
        assert tier2[chave].metodo is not None, chave  # tudo aproximação rotulada


def test_sem_preco_multiplos_ficam_nd(banco: sa.Engine) -> None:
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _semear_tier2(sessao, company_id)
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)
    assert tier2["p_l"].valor is None
    assert tier2["p_l"].motivo_nd is not None
    assert tier2["market_cap"].valor is None


def test_preco_mais_liquido_escolhe_por_volume(banco: sa.Engine) -> None:
    """PETR3 vs PETR4 reais (2026-07-16): PETR4 tem ~3x o volume — é a régua."""
    from api.numeros import preco_mais_liquido

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        _preco(sessao, company_id, simbolo="PETR3", fechamento="44.849998", volume=5641900)
        _preco(sessao, company_id, simbolo="PETR4", fechamento="40.23", volume=14776900)
    with Session(banco) as sessao:
        preco = preco_mais_liquido(sessao, company_id)
    assert preco is not None
    assert preco.simbolo == "PETR4"
    assert preco.fechamento == Decimal("40.23")


def test_pl_de_banco_resolve_por_ds_conta(banco: sa.Engine) -> None:
    """No plano de contas de IF o PL NÃO é 2.03 (Bradesco real: 2.07) — o
    mercado usa P/VP e ROE para banco, então o PL resolve por ds_conta."""
    from api.numeros import coletar_series, indicadores_tier1

    bp_bradesco = [  # posição REAL 2026-03-31 (dump 2026-07-16)
        ("2.07", "Patrimônio Líquido Consolidado", "180300000000"),
        ("2.07.01", "Patrimônio Líquido Atribuído ao Controlador", "179800000000"),
        ("2.07.02", "Patrimônio Líquido Atribuído aos Não Controladores", "500000000"),
    ]
    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        for conta, ds, valor in bp_bradesco:
            _fin(
                sessao,
                company_id,
                demonstracao="BPP",
                cd_conta=conta,
                ds_conta=ds,
                vl_conta=valor,
                dt_refer=date(2026, 3, 31),
                dt_ini=None,
                dt_fim=date(2026, 3, 31),
            )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    # o topo (2.07), nunca o filho controlador/minoritário
    assert series["pl"] == {(2026, 1): Decimal("180300000000")}
    assert indicadores_tier1(series)["pl"].valor == Decimal("180300000000")


def test_if_nao_mostra_familia_fcf(banco: sa.Engine) -> None:
    """Prática de mercado: FCF/capex não se aplicam a IF (caixa operacional
    inclui captação). Plano de contas de banco (3.05 sem EBIT) → n/d rotulado."""
    from api.numeros import coletar_series, indicadores_tier1, indicadores_tier2

    with Session(banco) as sessao, sessao.begin():
        company_id = _empresa(sessao)
        # DRE de banco (ds reais do Bradesco): receita casa, EBIT não
        for conta, ds, valor in (
            ("3.01", "Receitas da Intermediação Financeira", "78110000000"),
            ("3.05", "Resultado Antes dos Tributos sobre o Lucro", "8000000000"),
        ):
            _fin(
                sessao,
                company_id,
                demonstracao="DRE",
                cd_conta=conta,
                ds_conta=ds,
                vl_conta=valor,
                dt_refer=date(2026, 3, 31),
                dt_ini=date(2026, 1, 1),
                dt_fim=date(2026, 3, 31),
            )
        # DFC com capex (banco também compra imobilizado — mas FCF não se aplica)
        _fin(
            sessao,
            company_id,
            demonstracao="DFC_MI",
            cd_conta="6.02.01",
            ds_conta="Aquisição de Imobilizado",
            vl_conta="-3000000000",
            dt_refer=date(2026, 3, 31),
            dt_ini=date(2026, 1, 1),
            dt_fim=date(2026, 3, 31),
        )
    with Session(banco) as sessao:
        series = coletar_series(sessao, company_id)
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)
    for chave in ("capex_ltm", "fcf_ltm", "fcf_yield"):
        assert tier2[chave].valor is None, chave
        motivo = tier2[chave].motivo_nd
        assert motivo is not None and "instituição financeira" in motivo, chave


def test_endpoint_numeros(banco: sa.Engine) -> None:
    """GET /api/empresas/{codigo}/numeros — o contrato que a UI espelha."""
    from fastapi.testclient import TestClient

    from api.app import criar_app
    from core.config import Settings
    from core.models import Company

    with Session(banco) as sessao, sessao.begin():
        empresa = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
        assert empresa is not None
        company_id, codigo_cvm = empresa.id, empresa.codigo_cvm
        _semear_tier2(sessao, company_id)
        _preco(sessao, company_id, simbolo="DIRR3", fechamento="12.39", volume=5887400)

    cliente = TestClient(criar_app(banco, settings=Settings()))
    resposta = cliente.get(f"/api/empresas/{codigo_cvm}/numeros")
    assert resposta.status_code == 200
    corpo = resposta.json()

    indicadores = {item["chave"]: item for item in corpo["indicadores"]}
    assert indicadores["receita_ltm"]["valor"] == 4613403000.0
    assert indicadores["receita_ltm"]["metodo"] is None  # oficial direto
    assert indicadores["receita_ltm"]["rotulo"]
    assert indicadores["ebitda_ltm"]["valor"] == 1184591000.0
    assert indicadores["ebitda_ltm"]["metodo"] is not None
    assert indicadores["p_l"]["valor"] == pytest.approx(7.687, abs=0.01)
    # ordem de exibição: começa na receita
    assert corpo["indicadores"][0]["chave"] == "receita_ltm"

    series = {s["metrica"]: s for s in corpo["series"]}
    assert series["receita"]["pontos"][-1] == {"periodo": "2026T1", "valor": 1164527000.0}
    assert len(series["receita"]["pontos"]) == 5
    margem = series["margem_liquida"]["pontos"][-1]
    assert margem["periodo"] == "2026T1"
    assert margem["valor"] == pytest.approx(22.97, abs=0.01)  # 267534/1164527
    assert corpo["nota"]  # explicador global do método


def test_endpoint_numeros_empresa_vazia(banco: sa.Engine) -> None:
    """Empresa sem financials: endpoint responde com n/d rotulado, nunca 500."""
    from fastapi.testclient import TestClient

    from api.app import criar_app
    from core.config import Settings
    from core.models import Company

    with Session(banco) as sessao:
        empresa = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
        assert empresa is not None
        codigo_cvm = empresa.codigo_cvm

    cliente = TestClient(criar_app(banco, settings=Settings()))
    resposta = cliente.get(f"/api/empresas/{codigo_cvm}/numeros")
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["series"] == []
    indicadores = {item["chave"]: item for item in corpo["indicadores"]}
    assert indicadores["receita_ltm"]["valor"] is None
    assert indicadores["receita_ltm"]["motivo_nd"]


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


def test_lpa_minusculo_vira_nd_com_motivo() -> None:
    """api-2: o LPA da CVM tem 2 casas — com LPA trimestral minúsculo o
    arredondamento estoura (0,0052 publicado como 0,01 → ações ~48% erradas)
    e viraria market cap/múltiplos ERRADOS publicados como número. Piso:
    abaixo dele, n/d com motivo; sem fallback a tri antigo (risco de split)."""
    from api.numeros import PISO_LPA, _acoes_estimadas, indicadores_tier1, indicadores_tier2

    assert Decimal("0.10") == PISO_LPA
    series = {
        "lucro_controladores": {(2025, 4): Decimal("211432000"), (2026, 1): Decimal("2600000")},
        "lpa_basico": {(2025, 4): Decimal("0.41"), (2026, 1): Decimal("0.01")},
    }
    # o tri comum mais recente (2026T1) tem LPA 0,01 < piso → sem estimativa,
    # mesmo havendo tri antigo saudável (fallback teria risco de split)
    assert _acoes_estimadas(series) is None
    tier2 = indicadores_tier2(series, indicadores_tier1(series), None)
    assert tier2["acoes_estimadas"].valor is None
    assert "piso" in (tier2["acoes_estimadas"].motivo_nd or "")

    # LPA saudável no tri mais recente segue estimando (piloto DIRR: 0,41)
    series_ok = {
        "lucro_controladores": {(2026, 1): Decimal("213160000")},
        "lpa_basico": {(2026, 1): Decimal("0.41")},
    }
    acoes = _acoes_estimadas(series_ok)
    assert acoes is not None and acoes[1] == (2026, 1)
