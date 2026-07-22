"""Estudo comparativo de réguas do pilar insider (honestidade-1, sig-score-2):
bruta 20% (produção) vs líquida P90 (Lakonishok-Lee) vs bruta não-rotineira
(Cohen-Malloy-Pomorski adaptado ao dado agregado CVM 44). Evidência
determinística ANTES de recalibrar peso/limiar — produção fica intocada;
um teste trava baseline == produção.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import InsiderMove
from signals.insiders import MesInsider

pytestmark = pytest.mark.integration

AGORA = datetime(2026, 7, 22, 12, 0, tzinfo=UTC)
_contador = 0


def _mov(
    sessao: Session,
    company_id: int,
    *,
    mes: date,
    tipo: str,
    quantidade: str,
    cargo: str = "Diretor ou Vinculado",
    entrega: date | None = None,
) -> None:
    global _contador
    _contador += 1
    sessao.add(
        InsiderMove(
            company_id=company_id,
            data_referencia=mes,
            versao=1,
            data_entrega=entrega,
            tipo_cargo=cargo,
            tipo_movimentacao=tipo,
            tipo_operacao=None,
            tipo_ativo="Ações",
            caracteristica="ON",
            quantidade=Decimal(quantidade),
            hash_linha=f"regua-{_contador}",
            criado_em=AGORA,
        )
    )


def _mes(
    cargo: str = "Diretor ou Vinculado",
    *,
    mes: date = date(2026, 1, 1),
    vendido: str = "0",
    comprado: str = "0",
    saldo: str | None = "10000",
    entrega: date | None = None,
) -> MesInsider:
    from signals.insiders import CARGOS_REGUA, LIMIAR_VENDA_RELEVANTE

    saldo_dec = Decimal(saldo) if saldo is not None else None
    pct = (
        float(Decimal(vendido) / saldo_dec)
        if saldo_dec and saldo_dec > 0 and Decimal(vendido) > 0
        else None
    )
    return MesInsider(
        mes=mes,
        cargo=cargo,
        comprado=Decimal(comprado),
        vendido=Decimal(vendido),
        saldo_inicial=saldo_dec,
        pct_saldo_vendido=pct,
        data_entrega=entrega,
        relevante=cargo in CARGOS_REGUA and pct is not None and pct >= LIMIAR_VENDA_RELEVANTE,
    )


def test_pct_liquido_desconta_compras_e_nao_fica_negativo() -> None:
    from signals.estudo_regua_insider import pct_liquido

    # vende 3.000 e recompra 2.500 no mês → líquido 5% (o bruto diria 30%)
    assert pct_liquido(_mes(vendido="3000", comprado="2500")) == pytest.approx(0.05)
    # recompra >= venda → sem venda líquida, não é observação da distribuição
    assert pct_liquido(_mes(vendido="1000", comprado="1500")) is None
    assert pct_liquido(_mes(vendido="1000", comprado="1000")) is None
    assert pct_liquido(_mes(vendido="1000", saldo=None)) is None


def test_distribuicao_e_limiar_liquido_conferidos_a_mao() -> None:
    from signals.estatistica import percentil
    from signals.estudo_regua_insider import MesGrupo, distribuicao_pct

    # 10 meses-grupo de diretoria com venda 1%..10% do saldo; controlador FORA
    meses = [MesGrupo(1, _mes(vendido=str(100 * i), mes=date(2024, i, 1))) for i in range(1, 11)]
    meses.append(MesGrupo(1, _mes(cargo="Controlador ou Vinculado", vendido="9000")))
    bruta = distribuicao_pct(meses, liquida=False)
    assert len(bruta) == 10  # o controlador não entra na população da régua
    assert percentil(bruta, 90) == pytest.approx(0.091)  # inclusive: 0,09 + 0,1·0,01
    # sem compras, a distribuição líquida coincide com a bruta
    assert distribuicao_pct(meses, liquida=True) == pytest.approx(bruta)


def test_rotina_exige_dois_anos_anteriores_no_mesmo_mes_calendario() -> None:
    from signals.estudo_regua_insider import MesGrupo, e_rotineiro, historico_vendas

    meses = [MesGrupo(1, _mes(vendido="2500", mes=date(ano, 3, 1))) for ano in (2022, 2023, 2024)]
    historico = historico_vendas(meses)
    cargo = "Diretor ou Vinculado"
    assert e_rotineiro(historico, 1, cargo, date(2024, 3, 1)) is True  # 2022 e 2023 antes
    assert e_rotineiro(historico, 1, cargo, date(2023, 3, 1)) is False  # só 1 ano anterior
    assert e_rotineiro(historico, 1, cargo, date(2024, 4, 1)) is False  # outro mês-calendário
    assert e_rotineiro(historico, 2, cargo, date(2024, 3, 1)) is False  # outra empresa


def test_baseline_bruta_reproduz_eventos_de_producao(banco: sa.Engine) -> None:
    """A régua (a) usa mes.relevante DIRETO: o conjunto de eventos tem que ser
    IDÊNTICO ao de produção (eventos_insider) pós-dedup — cinto de segurança
    contra reimplementação divergente."""
    from signals.estudo_regua_insider import eventos_da_regua, meses_grupo_universo
    from signals.insiders import eventos_insider

    entrega = date(2026, 3, 10)
    with Session(banco) as sessao, sessao.begin():
        from core.models import Company

        emp_a, emp_b = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().all()
        # empresa A: Diretoria E Conselho relevantes no MESMO mês/entrega → dedup
        for cargo, venda in (
            ("Diretor ou Vinculado", "2500"),
            ("Conselho de Administração ou Vinculado", "3000"),
        ):
            fev = date(2026, 2, 1)
            _mov(sessao, emp_a.id, mes=fev, tipo="Saldo Inicial", quantidade="10000", cargo=cargo)
            _mov(
                sessao,
                emp_a.id,
                mes=fev,
                tipo="Venda à vista",
                quantidade=venda,
                cargo=cargo,
                entrega=entrega,
            )
        # empresa B: relevante SEM entrega → contado, nunca mudo
        _mov(sessao, emp_b.id, mes=date(2026, 5, 1), tipo="Saldo Inicial", quantidade="1000")
        _mov(sessao, emp_b.id, mes=date(2026, 5, 1), tipo="Venda à vista", quantidade="500")
        id_a = emp_a.id

    with Session(banco) as sessao:
        eventos, excluidos = eventos_da_regua(meses_grupo_universo(sessao), "bruta_20")
        eventos_prod, sem_entrega_prod = eventos_insider(sessao)

    assert (
        {(e.company_id, e.ancora) for e in eventos}
        == {(e.company_id, e.ancora) for e in eventos_prod}
        == {(id_a, entrega)}
    )
    assert excluidos["sem_data_entrega"] == sem_entrega_prod == 1
    assert excluidos["dedup_mesma_ancora"] == 1


def test_estudo_reguas_integrado_com_precos_reais(banco: sa.Engine) -> None:
    """Cenário em que as 3 réguas divergem: venda de 26% com recompra de 25%
    (bruta dispara, líquida não) repetida no MESMO mês-calendário de 2 anos
    anteriores (não-rotineira filtra). Só a bruta mede CAR (âncora 17/06 na
    série real da fixture; PETR4 vs IBOV idênticos → CAR ≡ 0)."""
    import json
    from pathlib import Path

    from ingestion.carga_precos import executar_carga_precos
    from signals.estudo_regua_insider import executar_estudo_reguas, render_relatorio_reguas

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "yahoo_chart_dirr3.json").read_text(encoding="utf-8")
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    executar_carga_precos(
        banco,
        cliente=httpx.Client(transport=httpx.MockTransport(handler)),
        simbolos=["PETR4", "^BVSP"],
        pausa_seg=0.0,
    )
    with Session(banco) as sessao, sessao.begin():
        from core.models import Company

        petro = (
            sessao.execute(sa.select(Company).where(Company.nome_pregao.ilike("%PETR%")))
            .scalars()
            .one()
        )
        # histórico: fev/2024 e fev/2025 com venda relevante (25%), sem entrega
        for ano in (2024, 2025):
            _mov(sessao, petro.id, mes=date(ano, 2, 1), tipo="Saldo Inicial", quantidade="10000")
            _mov(sessao, petro.id, mes=date(ano, 2, 1), tipo="Venda à vista", quantidade="2500")
        # fev/2026: vende 26% e recompra 25% → bruta dispara, líquida (1%) não
        _mov(sessao, petro.id, mes=date(2026, 2, 1), tipo="Saldo Inicial", quantidade="10000")
        _mov(
            sessao,
            petro.id,
            mes=date(2026, 2, 1),
            tipo="Venda à vista",
            quantidade="2600",
            entrega=date(2026, 6, 17),
        )
        _mov(sessao, petro.id, mes=date(2026, 2, 1), tipo="Compra à vista", quantidade="2500")

    relatorio = executar_estudo_reguas(banco)
    por_nome = {r.nome: r for r in relatorio.resultados}

    bruta = por_nome["bruta_20"]
    assert bruta.eventos == 1 and bruta.empresas == 1
    (car_curto,) = bruta.janelas["+1..+5"]
    assert car_curto == pytest.approx(0.0)  # série contra ela mesma

    liquida = por_nome["liquida_p90"]
    # P90 inclusive de [0,01, 0,25, 0,25] = 0,25 → fev/2026 (1%) não dispara;
    # fev/2024 e fev/2025 disparam mas não têm entrega (contados)
    assert relatorio.limiar_liquido == pytest.approx(0.25)
    assert liquida.eventos == 0
    assert liquida.excluidos["sem_data_entrega"] == 2

    nao_rotineira = por_nome["bruta_nao_rotineira"]
    # fev/2026 é rotineiro (fev/2024 + fev/2025) → filtrado
    assert nao_rotineira.eventos == 0
    assert nao_rotineira.excluidos["rotineiro_filtrado"] == 1

    texto = render_relatorio_reguas(relatorio)
    assert "## Derivação dos limiares" in texto
    assert "## Comparativo" in texto
    assert "## Rotina por ano" in texto
    for nome in ("bruta_20", "liquida_p90", "bruta_nao_rotineira"):
        assert nome in texto
    assert "look-ahead" in texto  # leitura honesta preservada
