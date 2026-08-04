"""P2.2 pós-§17 — leitura de insiders (CVM 44): resumo mensal, régua de venda
relevante (limiar 20% ≈ P90 real da distribuição 2021-2026, calibrado
2026-07-16), cruzamento "dizer vs fazer" com o tom e eventos para o estudo.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.models import Company, InsiderMove

pytestmark = pytest.mark.integration

AGORA = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)
_contador = 0


def _mov(
    sessao: Session,
    company_id: int,
    *,
    mes: date,
    tipo: str,
    quantidade: str,
    cargo: str = "Diretor ou Vinculado",
    versao: int = 1,
    entrega: date | None = None,
    ativo: str = "Ações",
) -> None:
    global _contador
    _contador += 1
    sessao.add(
        InsiderMove(
            company_id=company_id,
            data_referencia=mes,
            versao=versao,
            data_entrega=entrega,
            tipo_cargo=cargo,
            tipo_movimentacao=tipo,
            tipo_operacao=None,
            tipo_ativo=ativo,
            caracteristica="ON",
            quantidade=Decimal(quantidade),
            hash_linha=f"hash-{_contador}",
            criado_em=AGORA,
        )
    )


def _empresas(sessao: Session) -> list[Company]:
    return list(sessao.execute(sa.select(Company).order_by(Company.id)).scalars())


def test_resumo_mensal_pct_do_saldo_e_regua_conferidos_a_mao(banco: sa.Engine) -> None:
    from signals.insiders import resumo_insiders

    with Session(banco) as sessao, sessao.begin():
        empresa, _ = _empresas(sessao)
        empresa_id = empresa.id
        jan, fev = date(2026, 1, 1), date(2026, 2, 1)
        # jan: saldo 10.000, vende 900, compra 100 → 9% vendido, NÃO relevante
        _mov(sessao, empresa_id, mes=jan, tipo="Saldo Inicial", quantidade="10000")
        _mov(sessao, empresa_id, mes=jan, tipo="Venda à vista", quantidade="900")
        _mov(sessao, empresa_id, mes=jan, tipo="Compra à vista", quantidade="100")
        # fev: saldo 9.200 (= 10.000 - 900 + 100 — a guarda de consistência
        # exige fixture que respeite a identidade contábil), vende 2.500
        # (27,2%) → relevante (limiar 20% ≈ P90)
        _mov(sessao, empresa_id, mes=fev, tipo="Saldo Inicial", quantidade="9200")
        _mov(
            sessao,
            empresa_id,
            mes=fev,
            tipo="Venda",
            quantidade="2500",
            entrega=date(2026, 3, 10),
        )
        # opção NÃO entra na régua (só Ações)
        _mov(sessao, empresa_id, mes=fev, tipo="Venda", quantidade="99999", ativo="Opção de Venda")

    with Session(banco) as sessao:
        resumo = resumo_insiders(sessao, empresa_id)
    por_mes = {(m.mes, m.cargo): m for m in resumo}
    janeiro = por_mes[(date(2026, 1, 1), "Diretor ou Vinculado")]
    assert janeiro.vendido == Decimal("900") and janeiro.comprado == Decimal("100")
    assert janeiro.pct_saldo_vendido == pytest.approx(0.09)
    assert janeiro.relevante is False
    fevereiro = por_mes[(date(2026, 2, 1), "Diretor ou Vinculado")]
    assert fevereiro.pct_saldo_vendido == pytest.approx(2500 / 9200)
    assert fevereiro.relevante is True
    assert fevereiro.data_entrega == date(2026, 3, 10)


def test_reapresentacao_usa_ultima_versao_sem_contar_duas_vezes(banco: sa.Engine) -> None:
    from signals.insiders import resumo_insiders

    with Session(banco) as sessao, sessao.begin():
        empresa, _ = _empresas(sessao)
        empresa_id = empresa.id
        mes = date(2026, 4, 1)
        _mov(sessao, empresa_id, mes=mes, tipo="Saldo Inicial", quantidade="1000", versao=1)
        _mov(sessao, empresa_id, mes=mes, tipo="Venda à vista", quantidade="100", versao=1)
        # reapresentação corrige a venda: v2 vale, v1 não soma
        _mov(sessao, empresa_id, mes=mes, tipo="Saldo Inicial", quantidade="1000", versao=2)
        _mov(sessao, empresa_id, mes=mes, tipo="Venda à vista", quantidade="300", versao=2)

    with Session(banco) as sessao:
        (linha,) = resumo_insiders(sessao, empresa_id)
    assert linha.vendido == Decimal("300")  # só a v2
    assert linha.pct_saldo_vendido == pytest.approx(0.30)


def test_saldo_inconsistente_na_fonte_suspende_o_pct(banco: sa.Engine) -> None:
    """Caso DIRR3 (armadilha §15 nova): o formulário reportou o saldo do
    controlador inflado (3x/2x — 570 mi > total da companhia) em set-nov/2025
    e correto de dez em diante; dez concilia EXATO com jan (190.033.650 -
    2.317.000 = 187.716.650). A identidade saldo(t+1) = saldo(t) + entradas -
    saídas separa o joio: mês que não concilia com NENHUM vizinho verificável
    tem denominador podre → pct None (número nenhum em vez de número podre);
    mês que concilia com o seguinte segue válido — a venda real de dez/2025
    continua calculada. Valores REAIS do VLMO da Direcional."""
    from signals.insiders import resumo_insiders

    cargo = "Controlador ou Vinculado"
    linhas = (
        # set/2025: saldo 570.250.950 (inflado), vendas 50k — concilia com out
        (date(2025, 9, 1), "Saldo Inicial", "570250950"),
        (date(2025, 9, 1), "Venda à vista", "50000"),
        # out/2025: saldo ainda inflado, mas consistente com set
        (date(2025, 10, 1), "Saldo Inicial", "570100950"),
        # nov/2025: não concilia com out NEM com dez
        (date(2025, 11, 1), "Saldo Inicial", "380067300"),
        # dez/2025: saldo correto + venda 2.317.000 — concilia EXATO com jan
        (date(2025, 12, 1), "Saldo Inicial", "190033650"),
        (date(2025, 12, 1), "Venda à vista", "1187000"),
        (date(2025, 12, 1), "Venda à vista", "1000000"),
        (date(2025, 12, 1), "Venda à vista", "130000"),
        (date(2026, 1, 1), "Saldo Inicial", "187716650"),
    )
    with Session(banco) as sessao, sessao.begin():
        empresa, _ = _empresas(sessao)
        eid = empresa.id
        for mes, tipo, quantidade in linhas:
            _mov(sessao, eid, mes=mes, tipo=tipo, quantidade=quantidade, cargo=cargo)

    with Session(banco) as sessao:
        por = {(m.mes, m.cargo): m for m in resumo_insiders(sessao, eid)}
    setembro = por[(date(2025, 9, 1), cargo)]
    outubro = por[(date(2025, 10, 1), cargo)]
    novembro = por[(date(2025, 11, 1), cargo)]
    dezembro = por[(date(2025, 12, 1), cargo)]
    janeiro = por[(date(2026, 1, 1), cargo)]
    # set/out conciliam entre si (limite honesto do método: errado-mas-consistente passa)
    assert setembro.saldo_suspeito is False and outubro.saldo_suspeito is False
    # nov não concilia com nenhum vizinho -> denominador podre, sem pct
    assert novembro.saldo_suspeito is True
    assert novembro.pct_saldo_vendido is None and novembro.relevante is False
    # dez concilia com jan -> a venda real fica de pé, com o pct certo
    assert dezembro.saldo_suspeito is False
    assert dezembro.pct_saldo_vendido == pytest.approx(2_317_000 / 190_033_650)
    assert janeiro.saldo_suspeito is False


def test_venda_a_termo_com_crase_conta_na_regua(banco: sa.Engine) -> None:
    """O dado real da CVM grava 'Venda à termo' (com crase); a constante antiga
    só tinha 'Venda a termo' — 74 linhas reais ficavam fora da soma da régua."""
    from signals.insiders import resumo_insiders

    with Session(banco) as sessao, sessao.begin():
        empresa, _ = _empresas(sessao)
        eid = empresa.id
        _mov(sessao, eid, mes=date(2026, 1, 1), tipo="Saldo Inicial", quantidade="10000")
        _mov(sessao, eid, mes=date(2026, 1, 1), tipo="Venda à termo", quantidade="2500")
        # mês seguinte consistente para a guarda de saldo não interferir
        _mov(sessao, eid, mes=date(2026, 2, 1), tipo="Saldo Inicial", quantidade="7500")

    with Session(banco) as sessao:
        por = {(m.mes, m.cargo): m for m in resumo_insiders(sessao, eid)}
    janeiro = por[(date(2026, 1, 1), "Diretor ou Vinculado")]
    assert janeiro.vendido == Decimal("2500")
    assert janeiro.pct_saldo_vendido == pytest.approx(0.25)
    assert janeiro.relevante is True


def test_tipo_de_movimentacao_desconhecido_nao_verifica_nem_flagga(banco: sa.Engine) -> None:
    """Tipo novo da CVM que a classificação fechada não conhece: a transição
    fica NÃO VERIFICÁVEL (não se inventa sinal do desconhecido) — nenhum dos
    meses vira suspeito, mesmo com o saldo 'não fechando'."""
    from signals.insiders import resumo_insiders

    with Session(banco) as sessao, sessao.begin():
        empresa, _ = _empresas(sessao)
        eid = empresa.id
        _mov(sessao, eid, mes=date(2026, 3, 1), tipo="Saldo Inicial", quantidade="10000")
        _mov(sessao, eid, mes=date(2026, 3, 1), tipo="Movimentação Nova da CVM", quantidade="5000")
        _mov(sessao, eid, mes=date(2026, 4, 1), tipo="Saldo Inicial", quantidade="3000")

    with Session(banco) as sessao:
        por = {(m.mes, m.cargo): m for m in resumo_insiders(sessao, eid)}
    assert por[(date(2026, 3, 1), "Diretor ou Vinculado")].saldo_suspeito is False
    assert por[(date(2026, 4, 1), "Diretor ou Vinculado")].saldo_suspeito is False


def test_endpoint_insiders_com_achado_dizer_fazer(banco: sa.Engine) -> None:
    """Venda relevante no trimestre de call com confiança ALTA → achado
    dizer vs fazer; empresa com venda relevante SEM call não gera achado."""
    from api.app import criar_app
    from core.config import Settings
    from core.models import MediaAsset, ToneScore, Transcript
    from signals.computar_sinais import VERSAO_FONTE_PADRAO

    with Session(banco) as sessao, sessao.begin():
        com_call, sem_call = _empresas(sessao)
        for empresa in (com_call, sem_call):
            _mov(sessao, empresa.id, mes=date(2026, 2, 1), tipo="Saldo Inicial", quantidade="1000")
            _mov(
                sessao,
                empresa.id,
                mes=date(2026, 2, 1),
                tipo="Venda à vista",
                quantidade="400",
                entrega=date(2026, 3, 10),
            )
        ma = MediaAsset(
            company_id=com_call.id,
            tipo="call_video",
            fonte="youtube",
            url_origem="https://y/dz1",
            titulo="Teleconferência 1T26",
            idioma="pt",
            event_date=date(2026, 2, 15),
            status="transcrito",
            criado_em=AGORA,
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
            criado_em=AGORA,
        )
        sessao.add(transcript)
        sessao.flush()
        sessao.add(
            ToneScore(
                company_id=com_call.id,
                transcript_id=transcript.id,
                speaker="Fulano Confiante",
                event_type="tri",
                dim_confianca=5,
                dim_hedging=1,
                dim_evasao=1,
                dim_especificidade=5,
                incerto=False,
                fonte_degradada=False,
                versao_pipeline=VERSAO_FONTE_PADRAO,
                data_evento=None,
                data_entrega=AGORA,
                criado_em=AGORA,
            )
        )
        codigo_com_call, codigo_sem_call = com_call.codigo_cvm, sem_call.codigo_cvm

    cliente = TestClient(criar_app(banco, settings=Settings()))
    corpo = cliente.get(f"/api/empresas/{codigo_com_call}/insiders").json()
    assert any(m["relevante"] for m in corpo["meses"])
    (achado,) = corpo["dizer_fazer"]
    assert achado["trimestre"] == "2026T1"
    assert achado["pct_saldo_vendido"] == pytest.approx(0.40)
    assert achado["confianca_media"] == pytest.approx(5.0)

    corpo_sem = cliente.get(f"/api/empresas/{codigo_sem_call}/insiders").json()
    assert any(m["relevante"] for m in corpo_sem["meses"])
    assert corpo_sem["dizer_fazer"] == []  # sem call, sem cruzamento — honesto


def test_eventos_insider_para_estudo_ancorados_na_entrega(banco: sa.Engine) -> None:
    from signals.insiders import eventos_insider

    with Session(banco) as sessao, sessao.begin():
        empresa, _ = _empresas(sessao)
        empresa_id = empresa.id
        _mov(sessao, empresa_id, mes=date(2026, 2, 1), tipo="Saldo Inicial", quantidade="1000")
        _mov(
            sessao,
            empresa_id,
            mes=date(2026, 2, 1),
            tipo="Venda à vista",
            quantidade="500",
            entrega=date(2026, 3, 10),
        )
        # relevante mas SEM data de entrega → não vira evento (contado pelo estudo)
        _mov(sessao, empresa_id, mes=date(2026, 5, 1), tipo="Saldo Inicial", quantidade="1000")
        _mov(sessao, empresa_id, mes=date(2026, 5, 1), tipo="Venda à vista", quantidade="500")

    with Session(banco) as sessao:
        eventos, sem_entrega = eventos_insider(sessao)
    (evento,) = eventos
    assert evento.company_id == empresa_id
    assert evento.ancora == date(2026, 3, 10)  # quando o mercado soube, não o mês
    assert sem_entrega == 1
