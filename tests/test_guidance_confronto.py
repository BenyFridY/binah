"""P3.3b — confronto guidance x realizado: 100% determinístico (§14).

As séries dos testes são números REAIS da CVM (Direcional 2024-2026; Iguatemi
2022 para a guarda de base negativa), conferidos à mão:

- receita 2025 = 4.343.008 mil vs 2024 = 3.348.470 mil → crescimento 29,70%;
- margem bruta 2025 = 1.722.417/4.343.008 = 39,66% (a promessa era 33-34%);
- capex 2025 = 79.333 mil = R$ 79,3 mi;
- alíquota efetiva 2025 = 98.803/1.078.495 = 9,16% (a promessa da Iguatemi
  era "abaixo de 9%" — o rigor determinístico marca estourada por 0,16 p.p.);
- alavancagem 2026T1 = 742.594/1.184.591 = 0,63x;
- Iguatemi 2022: Σ 3.07 = -130.914 mil (prejuízo antes dos tributos) →
  alíquota efetiva NÃO tem sentido → venceu_sem_dado com motivo, nunca 109,8%.
"""

from datetime import date
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.models import Company, Financial, FinancialDerived, MediaAsset, Promise, Transcript
from signals.guidance import (
    JANELA_PUBLICACAO_DIAS,
    Alvo,
    Confronto,
    confrontar,
    fim_do_periodo,
    formatar_alvo,
    tris_do_periodo,
)

HOJE = date(2026, 7, 16)


def _d(valor: int) -> Decimal:
    return Decimal(valor)


_RECEITA = {
    (2024, 1): _d(669442000),
    (2024, 2): _d(844220000),
    (2024, 3): _d(910598000),
    (2024, 4): _d(924210000),
    (2025, 1): _d(894132000),
    (2025, 2): _d(1065210000),
    (2025, 3): _d(1157823000),
    (2025, 4): _d(1225843000),
    (2026, 1): _d(1164527000),
}
_LUCRO_BRUTO = {
    (2025, 1): _d(345281000),
    (2025, 2): _d(414228000),
    (2025, 3): _d(463800000),
    (2025, 4): _d(499108000),
}
_ANTES_TRIBUTOS = {
    (2025, 1): _d(212561000),
    (2025, 2): _d(243181000),
    (2025, 3): _d(310374000),
    (2025, 4): _d(312379000),
}
_IMPOSTOS = {
    (2025, 1): _d(-21109000),
    (2025, 2): _d(-22538000),
    (2025, 3): _d(-27400000),
    (2025, 4): _d(-27756000),
}
# convenção REAL da série capex_dfc (coletar_series): saída de caixa = NEGATIVO
# (o bug de sinal foi pego ao vivo na Vale: capex 2025 aparecia como -33.390 mi)
_CAPEX = {
    (2025, 1): _d(-23087000),
    (2025, 2): _d(-26343000),
    (2025, 3): _d(-19975000),
    (2025, 4): _d(-9928000),
}
_EBIT = {
    (2025, 2): _d(225012000),
    (2025, 3): _d(283078000),
    (2025, 4): _d(298595000),
    (2026, 1): _d(292634000),
}
_DA = {
    (2025, 2): _d(19728000),
    (2025, 3): _d(20304000),
    (2025, 4): _d(22691000),
    (2026, 1): _d(22549000),
}
_BP_2026T1 = {
    "divida_cp": {(2026, 1): _d(293926000)},
    "divida_lp": {(2026, 1): _d(2869430000)},
    "caixa": {(2026, 1): _d(1662196000)},
    "aplicacoes": {(2026, 1): _d(758566000)},
}
# séries reais do guidance v2 (coletar_series da Direcional, conferidas 2026-07-17)
_EBIT_2025 = {**_EBIT, (2025, 1): _d(196450000)}
_DA_2025 = {**_DA, (2025, 1): _d(18020000)}
_PL = {(2026, 1): _d(2550138000)}
# dividendos_pagos: saída de caixa no DFC = NEGATIVO (mesma convenção do capex)
_DIVIDENDOS_2025 = {
    (2025, 1): _d(-299399000),
    (2025, 2): _d(0),
    (2025, 3): _d(-346664000),
    (2025, 4): _d(-804708000),
}
_LUCRO_CTRL_2025 = {
    (2025, 1): _d(164516000),
    (2025, 2): _d(183742000),
    (2025, 3): _d(229652000),
    (2025, 4): _d(211432000),
}
_IGUATEMI_PAYOUT_2022 = {
    "dividendos_pagos": {(2022, 1): _d(0), (2022, 2): _d(-29954000)},
    "lucro_controladores": {(2022, 1): _d(-17333000), (2022, 2): _d(-133306000)},
}
_IGUATEMI_2022 = {
    "resultado_antes_tributos": {
        (2022, 1): _d(-17738000),
        (2022, 2): _d(-230693000),
        (2022, 3): _d(65158000),
        (2022, 4): _d(52359000),
    },
    "impostos": {
        (2022, 1): _d(1383000),
        (2022, 2): _d(98898000),
        (2022, 3): _d(992000),
        (2022, 4): _d(42462000),
    },
}


def _alvo(**kwargs: object) -> Alvo:
    base: dict[str, object] = {
        "conta": "nao_mapeavel",
        "direcao": None,
        "valor_alvo": None,
        "valor_min": None,
        "valor_max": None,
        "unidade": None,
        "periodo_alvo": None,
    }
    base.update(kwargs)
    return Alvo(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# aritmética de período
# ---------------------------------------------------------------------------


def test_tris_do_periodo() -> None:
    assert tris_do_periodo("2025") == [(2025, 1), (2025, 2), (2025, 3), (2025, 4)]
    assert tris_do_periodo("2025T4") == [(2025, 4)]
    assert tris_do_periodo("2023S2") == [(2023, 3), (2023, 4)]


def test_fim_do_periodo() -> None:
    assert fim_do_periodo("2025") == date(2025, 12, 31)
    assert fim_do_periodo("2026T1") == date(2026, 3, 31)
    assert fim_do_periodo("2023S1") == date(2023, 6, 30)


# ---------------------------------------------------------------------------
# realizados com números reais (conferidos à mão no docstring)
# ---------------------------------------------------------------------------


def test_crescimento_de_receita_real_cumprida() -> None:
    alvo = _alvo(
        conta="crescimento_receita",
        direcao="minimo",
        valor_min=Decimal(20),
        unidade="pct",
        periodo_alvo="2025",
    )
    confronto = confrontar(alvo, {"receita": _RECEITA}, hoje=HOJE)
    assert confronto.status == "cumprida"
    assert confronto.realizado == Decimal("29.70")
    assert confronto.unidade == "pct"


def test_margem_bruta_real_fora_da_faixa() -> None:
    alvo = _alvo(
        conta="margem_bruta",
        direcao="faixa",
        valor_min=Decimal(33),
        valor_max=Decimal(34),
        unidade="pct",
        periodo_alvo="2025",
    )
    series = {"receita": _RECEITA, "lucro_bruto": _LUCRO_BRUTO}
    confronto = confrontar(alvo, series, hoje=HOJE)
    assert confronto.status == "estourada"
    assert confronto.realizado == Decimal("39.66")


def test_capex_real_abaixo_do_teto_cumprida() -> None:
    alvo = _alvo(
        conta="capex",
        direcao="maximo",
        valor_max=Decimal(100),
        unidade="brl_milhoes",
        periodo_alvo="2025",
    )
    confronto = confrontar(alvo, {"capex_dfc": _CAPEX}, hoje=HOJE)
    assert confronto.status == "cumprida"
    assert confronto.realizado == Decimal("79.3")  # em milhões


def test_capex_realizado_implausivel_suspeita_moeda_nao_confronta() -> None:
    """A classe do falso-positivo da VALE (§14): a fala transcrita disse
    'R$ 5,9 bilhões' para um capex que a Vale dá em US$ (realizado real ~R$ 33 bi).
    Um valor ABSOLUTO que destoa do alvo por >3x é implausível para um miss de
    guidance — é quase certo erro de escala/moeda; o código NÃO crava 'estourada',
    marca nao_confrontavel para revisão, em vez de gerar alerta/desconto falso."""
    # capex_dfc somando -33.390 mi (saída de caixa negativa) → realizado 33.390 mi
    capex = {(2025, t): Decimal(-8_347_500_000) for t in (1, 2, 3, 4)}
    alvo = _alvo(
        conta="capex",
        direcao="alvo",
        valor_alvo=Decimal(5900),
        unidade="brl_milhoes",
        periodo_alvo="2025",
    )
    confronto = confrontar(alvo, {"capex_dfc": capex}, hoje=HOJE)
    assert confronto.status == "nao_confrontavel"
    assert confronto.motivo is not None and (
        "moeda" in confronto.motivo or "unidade" in confronto.motivo
    )


def test_capex_miss_moderado_ainda_estoura() -> None:
    """A guarda não engole miss real: 2x acima do alvo (dentro do plausível)
    continua 'estourada' — só o descasamento implausível (>3x) vira revisão."""
    capex = {(2025, t): Decimal(-2_950_000_000) for t in (1, 2, 3, 4)}  # 11.800 mi ≈ 2x
    alvo = _alvo(
        conta="capex",
        direcao="maximo",
        valor_max=Decimal(5900),
        unidade="brl_milhoes",
        periodo_alvo="2025",
    )
    confronto = confrontar(alvo, {"capex_dfc": capex}, hoje=HOJE)
    assert confronto.status == "estourada"


def test_guarda_moeda_nao_engole_estouro_de_teto() -> None:
    """S2: a guarda de moeda vale só p/ alvo pontual/faixa. Num TETO (maximo),
    ficar >3x acima é estouro REAL, não erro de unidade — o placar precisa
    descontar o miss, não engoli-lo como nao_confrontavel."""
    capex = {(2025, t): Decimal(-875_000_000) for t in (1, 2, 3, 4)}  # 3.500 mi = 3,5x o teto
    alvo = _alvo(
        conta="capex",
        direcao="maximo",
        valor_max=Decimal(1000),
        unidade="brl_milhoes",
        periodo_alvo="2025",
    )
    confronto = confrontar(alvo, {"capex_dfc": capex}, hoje=HOJE)
    assert confronto.status == "estourada"


def test_guarda_moeda_nao_engole_beat_de_piso() -> None:
    """S2: num PISO (minimo), ficar >3x acima é um beat REAL (cumprida), não
    erro de unidade — a guarda não pode marcá-lo nao_confrontavel."""
    capex = {(2025, t): Decimal(-1_000_000_000) for t in (1, 2, 3, 4)}  # 4.000 mi = 4x o piso
    alvo = _alvo(
        conta="capex",
        direcao="minimo",
        valor_min=Decimal(1000),
        unidade="brl_milhoes",
        periodo_alvo="2025",
    )
    confronto = confrontar(alvo, {"capex_dfc": capex}, hoje=HOJE)
    assert confronto.status == "cumprida"


def test_aliquota_real_estoura_o_teto_por_pouco() -> None:
    alvo = _alvo(
        conta="aliquota_efetiva",
        direcao="maximo",
        valor_max=Decimal(9),
        unidade="pct",
        periodo_alvo="2025",
    )
    series = {"resultado_antes_tributos": _ANTES_TRIBUTOS, "impostos": _IMPOSTOS}
    confronto = confrontar(alvo, series, hoje=HOJE)
    assert confronto.status == "estourada"
    assert confronto.realizado == Decimal("9.16")


def test_alvo_pontual_tem_tolerancia_relativa() -> None:
    series = {"resultado_antes_tributos": _ANTES_TRIBUTOS, "impostos": _IMPOSTOS}
    perto = _alvo(
        conta="aliquota_efetiva",
        direcao="alvo",
        valor_alvo=Decimal(9),
        unidade="pct",
        periodo_alvo="2025",
    )
    assert confrontar(perto, series, hoje=HOJE).status == "cumprida"  # 9,16 ≈ 9 (±10%)
    longe = _alvo(
        conta="aliquota_efetiva",
        direcao="alvo",
        valor_alvo=Decimal(20),
        unidade="pct",
        periodo_alvo="2025",
    )
    assert confrontar(longe, series, hoje=HOJE).status == "estourada"


def test_alavancagem_real_via_ebitda_ltm() -> None:
    alvo = _alvo(
        conta="alavancagem",
        direcao="faixa",
        valor_min=Decimal("1.5"),
        valor_max=Decimal(2),
        unidade="x",
        periodo_alvo="2026T1",
    )
    series = {**_BP_2026T1, "ebit": _EBIT, "da": _DA}
    confronto = confrontar(alvo, series, hoje=HOJE)
    assert confronto.status == "estourada"  # 0,63x, abaixo da faixa
    assert confronto.realizado == Decimal("0.63")


def test_alavancagem_sem_da_vira_venceu_sem_dado() -> None:
    alvo = _alvo(
        conta="alavancagem",
        direcao="faixa",
        valor_min=Decimal("1.5"),
        valor_max=Decimal(2),
        unidade="x",
        periodo_alvo="2026T1",
    )
    confronto = confrontar(alvo, {**_BP_2026T1, "ebit": _EBIT}, hoje=HOJE)
    assert confronto.status == "venceu_sem_dado"
    assert confronto.motivo is not None and "deprecia" in confronto.motivo


def test_margem_ebitda_real_do_periodo() -> None:
    """Direcional 2025 real: EBITDA (1.003.135 + 80.743) / receita 4.343.008 = 24,96%."""
    alvo = _alvo(
        conta="margem_ebitda",
        direcao="minimo",
        valor_min=Decimal(24),
        unidade="pct",
        periodo_alvo="2025",
    )
    series = {"receita": _RECEITA, "ebit": _EBIT_2025, "da": _DA_2025}
    confronto = confrontar(alvo, series, hoje=HOJE)
    assert confronto.status == "cumprida"
    assert confronto.realizado == Decimal("24.96")
    assert confronto.metodo is not None and "EBITDA" in confronto.metodo


def test_margem_ebitda_sem_da_vira_venceu_sem_dado() -> None:
    alvo = _alvo(
        conta="margem_ebitda",
        direcao="minimo",
        valor_min=Decimal(24),
        unidade="pct",
        periodo_alvo="2025",
    )
    confronto = confrontar(alvo, {"receita": _RECEITA, "ebit": _EBIT_2025}, hoje=HOJE)
    assert confronto.status == "venceu_sem_dado"
    assert confronto.motivo is not None and "deprecia" in confronto.motivo


def test_payout_real_com_dividendo_extraordinario() -> None:
    """Direcional 2025 real: pagou R$ 1.450,8 mi sobre lucro de R$ 789,3 mi = 183,79%."""
    alvo = _alvo(
        conta="payout",
        direcao="minimo",
        valor_min=Decimal(100),
        unidade="pct",
        periodo_alvo="2025",
    )
    series = {"dividendos_pagos": _DIVIDENDOS_2025, "lucro_controladores": _LUCRO_CTRL_2025}
    confronto = confrontar(alvo, series, hoje=HOJE)
    assert confronto.status == "cumprida"
    assert confronto.realizado == Decimal("183.79")
    assert confronto.metodo is not None and "regime caixa" in confronto.metodo


def test_payout_sobre_lucro_negativo_nao_publica_numero() -> None:
    """Iguatemi 2022S1 real: prejuízo de R$ 150,6 mi com dividendo pago — payout seria mentira."""
    alvo = _alvo(
        conta="payout",
        direcao="minimo",
        valor_min=Decimal(25),
        unidade="pct",
        periodo_alvo="2022S1",
    )
    confronto = confrontar(alvo, _IGUATEMI_PAYOUT_2022, hoje=HOJE)
    assert confronto.status == "venceu_sem_dado"
    assert confronto.motivo is not None and "não-positivo" in confronto.motivo


def test_divida_liquida_pl_real_em_x_e_em_pct() -> None:
    """Direcional 2026T1 real: DL 742.594 / PL 2.550.138 = 0,29x = 29,12% do PL."""
    series = {**_BP_2026T1, "pl": _PL}
    em_x = _alvo(
        conta="divida_liquida_pl",
        direcao="maximo",
        valor_max=Decimal("0.5"),
        unidade="x",
        periodo_alvo="2026T1",
    )
    confronto = confrontar(em_x, series, hoje=HOJE)
    assert confronto.status == "cumprida"
    assert confronto.realizado == Decimal("0.29")
    em_pct = _alvo(
        conta="divida_liquida_pl",
        direcao="maximo",
        valor_max=Decimal(25),
        unidade="pct",
        periodo_alvo="2026T1",
    )
    confronto_pct = confrontar(em_pct, series, hoje=HOJE)
    assert confronto_pct.status == "estourada"  # 29,12% do PL > teto de 25%
    assert confronto_pct.realizado == Decimal("29.12")


def test_aliquota_sobre_base_negativa_nao_publica_numero() -> None:
    """Iguatemi 2022 real: prejuízo antes dos tributos → 109,8% seria mentira."""
    alvo = _alvo(
        conta="aliquota_efetiva",
        direcao="maximo",
        valor_max=Decimal(9),
        unidade="pct",
        periodo_alvo="2022",
    )
    confronto = confrontar(alvo, _IGUATEMI_2022, hoje=HOJE)
    assert confronto.status == "venceu_sem_dado"
    assert confronto.realizado is None
    assert confronto.motivo is not None and "tributos" in confronto.motivo


# ---------------------------------------------------------------------------
# portões de status (prazo, dado ausente, não-confrontável)
# ---------------------------------------------------------------------------


def test_periodo_futuro_fica_no_prazo() -> None:
    alvo = _alvo(
        conta="capex",
        direcao="maximo",
        valor_max=Decimal(100),
        unidade="brl_milhoes",
        periodo_alvo="2026",
    )
    assert confrontar(alvo, {"capex_dfc": _CAPEX}, hoje=HOJE).status == "no_prazo"


def test_janela_de_publicacao_segura_o_veredito() -> None:
    """Período fechou mas a empresa ainda está no prazo legal de publicar."""
    alvo = _alvo(
        conta="margem_bruta",
        direcao="faixa",
        valor_min=Decimal(33),
        valor_max=Decimal(34),
        unidade="pct",
        periodo_alvo="2026T1",
    )
    series = {"receita": _RECEITA, "lucro_bruto": _LUCRO_BRUTO}
    logo_depois = date(2026, 4, 30)  # 30 dias após o fim — ITR ainda no prazo legal
    assert confrontar(alvo, series, hoje=logo_depois).status == "no_prazo"
    assert (HOJE - date(2026, 3, 31)).days > JANELA_PUBLICACAO_DIAS  # 107 dias
    assert confrontar(alvo, series, hoje=HOJE).status == "venceu_sem_dado"  # sem 2026T1 bruto


def test_periodo_vencido_sem_serie_vira_venceu_sem_dado() -> None:
    alvo = _alvo(
        conta="margem_liquida",
        direcao="minimo",
        valor_min=Decimal(10),
        unidade="pct",
        periodo_alvo="2023",
    )
    confronto = confrontar(alvo, {"receita": _RECEITA}, hoje=HOJE)
    assert confronto.status == "venceu_sem_dado"
    assert confronto.motivo is not None


def test_nao_confrontaveis_com_motivo() -> None:
    assert confrontar(_alvo(), {}, hoje=HOJE).status == "nao_confrontavel"
    em_dolar = _alvo(
        conta="capex",
        direcao="maximo",
        valor_max=Decimal(6000),
        unidade="usd_milhoes",
        periodo_alvo="2026",
    )
    confronto = confrontar(em_dolar, {}, hoje=HOJE)
    assert confronto.status == "nao_confrontavel"
    assert confronto.motivo is not None and "dólar" in confronto.motivo
    sem_periodo = _alvo(
        conta="margem_bruta",
        direcao="faixa",
        valor_min=Decimal(33),
        valor_max=Decimal(34),
        unidade="pct",
    )
    assert confrontar(sem_periodo, {}, hoje=HOJE).status == "nao_confrontavel"
    divergente = _alvo(
        conta="capex",
        direcao="maximo",
        valor_max=Decimal(100),
        unidade="brl_milhoes",
        periodo_alvo="2025",
    )
    resultado = confrontar(divergente, {"capex_dfc": _CAPEX}, hoje=HOJE, divergente=True)
    assert resultado.status == "nao_confrontavel"
    assert resultado.motivo is not None and "diverg" in resultado.motivo


def test_formatar_alvo_humano() -> None:
    assert (
        formatar_alvo(
            _alvo(
                conta="margem_bruta",
                direcao="faixa",
                valor_min=Decimal(33),
                valor_max=Decimal(34),
                unidade="pct",
                periodo_alvo="2025",
            )
        )
        == "entre 33% e 34% em 2025"
    )
    assert (
        formatar_alvo(
            _alvo(
                conta="capex",
                direcao="maximo",
                valor_max=Decimal(180),
                unidade="brl_milhoes",
                periodo_alvo="2023",
            )
        )
        == "no máximo R$ 180 mi em 2023"
    )
    assert (
        formatar_alvo(
            _alvo(
                conta="alavancagem",
                direcao="alvo",
                valor_alvo=Decimal("1.5"),
                unidade="x",
            )
        )
        == "em torno de 1,5x"
    )


# ---------------------------------------------------------------------------
# integração: dossiê expõe o confronto na promessa (read-model + endpoint)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_endpoint_promessas_traz_confronto(banco: sa.Engine) -> None:
    from datetime import UTC, datetime

    from api.app import criar_app
    from core.config import Settings
    from core.models import PromiseTarget
    from extraction.guidance import versao_pipeline_guidance

    agora = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)
    entrega = datetime(2026, 5, 1, tzinfo=UTC)
    with Session(banco) as sessao, sessao.begin():
        empresa = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
        assert empresa is not None
        codigo = empresa.codigo_cvm
        ma = MediaAsset(
            company_id=empresa.id,
            tipo="call_video",
            fonte="youtube",
            url_origem="https://y/conf",
            titulo="3T20",
            idioma="pt",
            event_date=None,
            status="transcrito",
            criado_em=agora,
        )
        sessao.add(ma)
        sessao.flush()
        transcript = Transcript(
            media_asset_id=ma.id,
            origem="propria",
            modelo_transcricao="whisperx-large-v3",
            versao_pipeline="asr-v1",
            texto="t",
            segments=[],
            diarizado=True,
            fonte_degradada=False,
            criado_em=agora,
        )
        sessao.add(transcript)
        sessao.flush()
        from alerts.gerar_alertas import versoes_padrao

        promessa = Promise(
            company_id=empresa.id,
            metrica="margem bruta",
            texto_original="margem bruta entre 33% e 34%",
            transcript_origem_id=transcript.id,
            trecho="margem bruta entre 33% e 34%",
            timestamp_inicio_seg=1.0,
            periodo_origem="2020T3",
            vigente=True,
            versao_pipeline=versoes_padrao("claude-sonnet-5").sinais,
            criado_em=agora,
        )
        sessao.add(promessa)
        sessao.flush()
        payload = {
            "conta_mapeavel": "margem_bruta",
            "direcao": "faixa",
            "valor_alvo": None,
            "valor_min": 33.0,
            "valor_max": 34.0,
            "unidade": "pct",
            "periodo_alvo": "2025",
            "justificativa": "guidance explícito",
        }
        for passada in (1, 2):
            sessao.add(
                PromiseTarget(
                    promise_id=promessa.id,
                    schema_versao=1,
                    versao_pipeline=versao_pipeline_guidance("claude-sonnet-5"),
                    passada=passada,
                    payload=payload,
                    divergencia=False,
                    criado_em=agora,
                )
            )
        # receita + lucro bruto REAIS de 2025 (T1-T3 do ITR, T4 derivado)
        for (ano, tri), receita in _RECEITA.items():
            if ano != 2025 or tri == 4:
                continue
            fim = date(ano, tri * 3, (31, 30, 30)[tri - 1])
            ini = date(ano, tri * 3 - 2, 1)
            for conta, ds, valor in (
                ("3.01", "Receita de Venda de Bens e/ou Serviços", receita),
                ("3.03", "Resultado Bruto", _LUCRO_BRUTO[(ano, tri)]),
            ):
                sessao.add(
                    Financial(
                        company_id=empresa.id,
                        doc_type="ITR",
                        dt_refer=fim,
                        dt_entrega=entrega,
                        versao=1,
                        consolidado=True,
                        demonstracao="DRE",
                        moeda="REAL",
                        escala_aplicada=True,
                        dt_ini_exerc=ini,
                        dt_fim_exerc=fim,
                        coluna_df=None,
                        cd_conta=conta,
                        ds_conta=ds,
                        vl_conta=valor,
                    )
                )
        for conta, ds, valor in (
            ("3.01", "Receita de Venda de Bens e/ou Serviços", _RECEITA[(2025, 4)]),
            ("3.03", "Resultado Bruto", _LUCRO_BRUTO[(2025, 4)]),
        ):
            sessao.add(
                FinancialDerived(
                    company_id=empresa.id,
                    periodo="2025T4",
                    metrica=None,
                    demonstracao="DRE",
                    cd_conta=conta,
                    ds_conta=ds,
                    consolidado=True,
                    valor=valor,
                    metodo="derivado_4t",
                    versao_pipeline="4t-v1",
                )
            )

    cliente = TestClient(criar_app(banco, settings=Settings()))
    corpo = cliente.get(f"/api/empresas/{codigo}/promessas").json()
    assert len(corpo) == 1
    confronto = corpo[0]["confronto"]
    assert confronto is not None
    assert confronto["status"] == "estourada"
    assert confronto["realizado"] == 39.66
    assert confronto["alvo"] == "entre 33% e 34% em 2025"


def _confronto_basico() -> Confronto:
    return confrontar(_alvo(), {}, hoje=HOJE)


def test_confronto_e_imutavel() -> None:
    confronto = _confronto_basico()
    with pytest.raises(AttributeError):
        confronto.status = "cumprida"  # type: ignore[misc]
