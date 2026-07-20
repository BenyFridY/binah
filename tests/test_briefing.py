"""Etapa 11, ciclo 11.3 — briefing matinal §16.3.

A manhã do dia D cobre o dia D-1 inteiro em America/Sao_Paulo (nunca UTC):
alertas enviados, documentos protocolados e red flags criadas — só das
empresas da carteira, posições vivas. Zero evento = zero e-mail (silêncio é
feature); idempotente por dia (guarda em pipeline_runs + Idempotency-Key no
provedor); falha de provedor vira carta DLQ sem quebrar o job.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from alerts.envio import EmailAlerta, EnviadorConsole
from core.models import (
    Alert,
    Company,
    DeadLetter,
    Document,
    Org,
    PipelineRun,
    Portfolio,
    PortfolioPosition,
    RedFlag,
)
from signals.computar_sinais import VERSAO_FONTE_PADRAO, versao_pipeline_sinais
from signals.identidade import carregar_seed_speakers

pytestmark = pytest.mark.integration

FUSO_SP = ZoneInfo("America/Sao_Paulo")
VERSAO_SINAIS_ATUAL = versao_pipeline_sinais(VERSAO_FONTE_PADRAO, carregar_seed_speakers()[0])
HOJE: date = datetime.now(tz=FUSO_SP).date()
ONTEM_MEIO_DIA = datetime.combine(HOJE - timedelta(days=1), time(12, 0), tzinfo=FUSO_SP)
ANTEONTEM = datetime.combine(HOJE - timedelta(days=2), time(12, 0), tzinfo=FUSO_SP)
AGORA = datetime.now(tz=UTC)
BASE_URL = "http://127.0.0.1:8000"


def _empresas(sessao: Session) -> list[Company]:
    return list(sessao.execute(sa.select(Company).order_by(Company.id)).scalars())


def _carteira(sessao: Session, vivas: list[int], removidas: list[int] | None = None) -> int:
    org = Org(nome="piloto-teste", plano="piloto", seats=1, criado_em=AGORA)
    sessao.add(org)
    sessao.flush()
    carteira = Portfolio(org_id=org.id, nome="default", criado_em=AGORA)
    sessao.add(carteira)
    sessao.flush()
    for company_id in vivas:
        sessao.add(
            PortfolioPosition(
                portfolio_id=carteira.id,
                company_id=company_id,
                lente="equity",
                adicionado_em=AGORA,
            )
        )
    for company_id in removidas or []:
        sessao.add(
            PortfolioPosition(
                portfolio_id=carteira.id,
                company_id=company_id,
                lente="equity",
                adicionado_em=AGORA,
                removido_em=AGORA,
            )
        )
    return carteira.id


def _alerta_enviado(
    sessao: Session, company_id: int, *, quando: datetime, titulo: str = "Hedging em alta"
) -> None:
    sessao.add(
        Alert(
            company_id=company_id,
            tipo="tom_drift",
            severidade="alta",
            titulo=titulo,
            corpo="corpo",
            evidencias=[{"rotulo": "call", "trecho": "t", "link": "https://x"}],
            referencia=f"{titulo}-{company_id}-{quando.isoformat()}",
            status="enviado",
            criado_em=AGORA,
            enviado_em=quando,
            versao_pipeline="alertas-v1",
        )
    )


def _documento(
    sessao: Session, company_id: int, *, quando: datetime, protocolo: int, assunto: str
) -> Document:
    doc = Document(
        company_id=company_id,
        protocolo_enet=protocolo,
        categoria="Fato Relevante",
        assunto=assunto,
        data_entrega=quando,
        versao=1,
        link_download=f"https://www.rad.cvm.gov.br/doc?p={protocolo}",
        status="descoberto",
    )
    sessao.add(doc)
    sessao.flush()
    return doc


def _red_flag(
    sessao: Session, company_id: int, doc_id: int, *, quando: datetime, ativa: bool = True
) -> None:
    sessao.add(
        RedFlag(
            company_id=company_id,
            tipo="reapresentacao",
            severidade="media",
            doc_origem_id=doc_id,
            referencia=f"reapresentacao-{doc_id}",
            ativa=ativa,
            periodo_abertura="2026T2",
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=quando,
        )
    )


def test_dia_sem_evento_nao_monta_e_carteira_vazia_nao_envia(banco: sa.Engine) -> None:
    from alerts.briefing import executar_briefing, montar_briefing

    with Session(banco) as sessao, sessao.begin():
        a, _b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id])
    assert montar_briefing(banco, data=HOJE, portfolio_id=carteira_id, base_url=BASE_URL) is None

    with Session(banco) as sessao, sessao.begin():
        org = Org(nome="org-vazia", plano="piloto", seats=1, criado_em=AGORA)
        sessao.add(org)
        sessao.flush()
        vazia = Portfolio(org_id=org.id, nome="vazia", criado_em=AGORA)
        sessao.add(vazia)
        sessao.flush()
        vazia_id = vazia.id

    enviador = EnviadorConsole()
    resultado = executar_briefing(
        banco, enviador, data=HOJE, portfolio_id=vazia_id, de="x@y", para=["z@w"], base_url=BASE_URL
    )
    assert resultado.enviados == 0
    assert enviador.emails == []  # silêncio é feature


def test_junta_alertas_docs_e_flags_do_dia_anterior_so_de_posicao_viva(
    banco: sa.Engine,
) -> None:
    from alerts.briefing import montar_briefing

    with Session(banco) as sessao, sessao.begin():
        a, b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id], removidas=[b.id])
        codigo_a = a.codigo_cvm
        # dentro da janela (ontem, em SP):
        _alerta_enviado(sessao, a.id, quando=ONTEM_MEIO_DIA)
        doc = _documento(sessao, a.id, quando=ONTEM_MEIO_DIA, protocolo=910001, assunto="Guidance")
        _red_flag(sessao, a.id, doc.id, quando=ONTEM_MEIO_DIA)
        # fora da janela: hoje e anteontem não entram
        _alerta_enviado(sessao, a.id, quando=datetime.now(tz=UTC), titulo="Alerta de hoje")
        _documento(sessao, a.id, quando=ANTEONTEM, protocolo=910002, assunto="Velho")
        # posição removida: eventos de B não entram
        _alerta_enviado(sessao, b.id, quando=ONTEM_MEIO_DIA, titulo="Empresa removida")

    briefing = montar_briefing(banco, data=HOJE, portfolio_id=carteira_id, base_url=BASE_URL)
    assert briefing is not None
    assert {e.categoria for e in briefing.eventos} == {"alerta", "documento", "red_flag"}
    assert len(briefing.eventos) == 3
    assert all(e.link == f"{BASE_URL}/empresas/{codigo_a}" for e in briefing.eventos)
    linhas = " | ".join(e.linha for e in briefing.eventos)
    assert "Hedging em alta" in linhas and "Guidance" in linhas
    assert "removida" not in linhas and "Velho" not in linhas and "hoje" not in linhas


def test_briefing_nao_conta_red_flag_ja_resolvida(banco: sa.Engine) -> None:
    # alerts-3: o digest não filtrava ativa=True. Uma flag criada no D-1 mas já
    # resolvida no mundo (ativa=False — abriu-e-resolveu) aparecia como 'red flag
    # nova', afirmação falsa e assimétrica com o alerta curado (regras.py) que a
    # suprime. O briefing só pode contar flags ativas.
    from alerts.briefing import montar_briefing

    with Session(banco) as sessao, sessao.begin():
        a, _b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id])
        # doc fora da janela (não vira evento 'documento'); só a flag é candidata
        doc = _documento(sessao, a.id, quando=ANTEONTEM, protocolo=910003, assunto="Velho")
        _red_flag(sessao, a.id, doc.id, quando=ONTEM_MEIO_DIA, ativa=False)

    briefing = montar_briefing(banco, data=HOJE, portfolio_id=carteira_id, base_url=BASE_URL)
    assert briefing is None  # única candidata é uma flag resolvida -> nada a reportar


def test_email_do_briefing_tem_marca_link_dossie_e_disclaimer(banco: sa.Engine) -> None:
    from alerts.briefing import montar_briefing, render_briefing
    from core.textos import DISCLAIMER

    with Session(banco) as sessao, sessao.begin():
        a, _b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id])
        _alerta_enviado(sessao, a.id, quando=ONTEM_MEIO_DIA)

    briefing = montar_briefing(banco, data=HOJE, portfolio_id=carteira_id, base_url=BASE_URL)
    assert briefing is not None
    email = render_briefing(briefing)
    assert isinstance(email, EmailAlerta)
    assert email.assunto.startswith("[Binah] Briefing") and "\n" not in email.assunto
    assert f"{BASE_URL}/empresas/" in email.texto
    assert DISCLAIMER in email.texto
    assert "binah" in email.html
    assert email.idempotency_key == f"briefing-{carteira_id}-{HOJE.isoformat()}"


def test_idempotente_pela_data_do_briefing_com_pipeline_run_registrado(
    banco: sa.Engine,
) -> None:
    """A guarda é pela DATA DO BRIEFING, não pelo dia em que o run rodou —
    bug real do e2e: `--data D` executado noutro dia reenviava (a Idempotency-
    Key do Resend segurou, mas ela expira em 24h; a guarda nossa não pode
    depender do relógio de parede)."""
    from alerts.briefing import JOB_BRIEFING, executar_briefing

    amanha = HOJE + timedelta(days=1)  # janela do briefing = HOJE
    with Session(banco) as sessao, sessao.begin():
        a, _b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id])
        _alerta_enviado(sessao, a.id, quando=datetime.combine(HOJE, time(12, 0), tzinfo=FUSO_SP))

    enviador = EnviadorConsole()
    primeiro = executar_briefing(
        banco,
        enviador,
        data=amanha,
        portfolio_id=carteira_id,
        de="x@y",
        para=["z@w"],
        base_url=BASE_URL,
    )
    assert primeiro.enviados == 1 and len(enviador.emails) == 1

    segundo = executar_briefing(
        banco,
        enviador,
        data=amanha,
        portfolio_id=carteira_id,
        de="x@y",
        para=["z@w"],
        base_url=BASE_URL,
    )
    assert segundo.enviados == 0 and segundo.pulado is True
    assert len(enviador.emails) == 1  # nada duplicado

    with Session(banco) as sessao:
        execucoes = list(
            sessao.execute(sa.select(PipelineRun).where(PipelineRun.job == JOB_BRIEFING)).scalars()
        )
        assert len(execucoes) == 2
        assert all(e.status == "sucesso" for e in execucoes)


def test_briefing_idempotente_por_carteira_nao_so_por_data(banco: sa.Engine) -> None:
    """alerts-1: a guarda de idempotência é por (carteira, data), como a
    Idempotency-Key `briefing-{portfolio}-{data}` — um SEGUNDO portfolio na MESMA
    data não pode ser pulado por causa do briefing do primeiro."""
    from alerts.briefing import executar_briefing

    amanha = HOJE + timedelta(days=1)  # janela do briefing = HOJE (D-1)
    quando = datetime.combine(HOJE, time(12, 0), tzinfo=FUSO_SP)
    with Session(banco) as sessao, sessao.begin():
        empresas = _empresas(sessao)
        a, b = empresas[0], empresas[1]
        carteira_a = _carteira(sessao, vivas=[a.id])
        carteira_b = _carteira(sessao, vivas=[b.id])
        _alerta_enviado(sessao, a.id, quando=quando)
        _alerta_enviado(sessao, b.id, quando=quando)

    enviador = EnviadorConsole()
    r_a = executar_briefing(
        banco,
        enviador,
        data=amanha,
        portfolio_id=carteira_a,
        de="x@y",
        para=["z@w"],
        base_url=BASE_URL,
    )
    r_b = executar_briefing(
        banco,
        enviador,
        data=amanha,
        portfolio_id=carteira_b,
        de="x@y",
        para=["z@w"],
        base_url=BASE_URL,
    )
    assert r_a.enviados == 1
    assert r_b.enviados == 1  # 2ª carteira NÃO é pulada pela 1ª (antes: pulada)
    assert len(enviador.emails) == 2


def test_falha_de_provedor_vira_carta_dlq_e_rerun_resolve(banco: sa.Engine) -> None:
    from alerts.briefing import JOB_BRIEFING, executar_briefing

    with Session(banco) as sessao, sessao.begin():
        a, _b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id])
        _alerta_enviado(sessao, a.id, quando=ONTEM_MEIO_DIA)

    class EnviadorQuebrado:
        def enviar(self, email: EmailAlerta) -> str:
            raise RuntimeError("resend 500: indisponível")

    resultado = executar_briefing(
        banco,
        EnviadorQuebrado(),
        data=HOJE,
        portfolio_id=carteira_id,
        de="x@y",
        para=["z@w"],
        base_url=BASE_URL,
    )
    assert resultado.enviados == 0 and resultado.falhas == 1

    referencia = f"briefing-{carteira_id}-{HOJE.isoformat()}"
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.select(DeadLetter).where(
                DeadLetter.job == JOB_BRIEFING, DeadLetter.referencia == referencia
            )
        ).scalar_one()
        assert carta.resolvido_em is None and "500" in carta.erro

    enviador = EnviadorConsole()
    de_novo = executar_briefing(
        banco,
        enviador,
        data=HOJE,
        portfolio_id=carteira_id,
        de="x@y",
        para=["z@w"],
        base_url=BASE_URL,
    )
    assert de_novo.enviados == 1 and len(enviador.emails) == 1
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.select(DeadLetter).where(
                DeadLetter.job == JOB_BRIEFING, DeadLetter.referencia == referencia
            )
        ).scalar_one()
        assert carta.resolvido_em is not None


def test_venda_relevante_de_insider_entra_no_briefing_pela_entrega(banco: sa.Engine) -> None:
    """CVM 44 (P2.2): formulário com venda relevante entregue ONTEM vira
    evento do dia — âncora é a ENTREGA (quando o mercado soube), não o mês."""
    from decimal import Decimal

    from alerts.briefing import montar_briefing
    from core.models import InsiderMove

    ontem = HOJE - timedelta(days=1)
    with Session(banco) as sessao, sessao.begin():
        a, _b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id])
        for tipo, quantidade, hash_linha in (
            ("Saldo Inicial", "1000", "ins-1"),
            ("Venda à vista", "400", "ins-2"),  # 40% do saldo — relevante (>= 20%)
        ):
            sessao.add(
                InsiderMove(
                    company_id=a.id,
                    data_referencia=date(HOJE.year, HOJE.month, 1),
                    versao=1,
                    data_entrega=ontem,
                    tipo_cargo="Diretor ou Vinculado",
                    tipo_movimentacao=tipo,
                    tipo_operacao=None,
                    tipo_ativo="Ações",
                    caracteristica="ON",
                    quantidade=Decimal(quantidade),
                    hash_linha=hash_linha,
                    criado_em=AGORA,
                )
            )

    briefing = montar_briefing(banco, data=HOJE, portfolio_id=carteira_id, base_url=BASE_URL)
    assert briefing is not None
    (evento,) = briefing.eventos
    assert evento.categoria == "insider"
    assert "40%" in evento.linha and "CVM 44" in evento.linha


def test_preview_da_api_espelha_o_job(banco: sa.Engine) -> None:
    from fastapi.testclient import TestClient

    from alerts.briefing import montar_briefing
    from api.app import criar_app
    from core.config import Settings

    with Session(banco) as sessao, sessao.begin():
        a, _b = _empresas(sessao)
        carteira_id = _carteira(sessao, vivas=[a.id])
        _alerta_enviado(sessao, a.id, quando=ONTEM_MEIO_DIA)
        doc = _documento(sessao, a.id, quando=ONTEM_MEIO_DIA, protocolo=920001, assunto="FR novo")
        _red_flag(sessao, a.id, doc.id, quando=ONTEM_MEIO_DIA)

    briefing = montar_briefing(banco, data=HOJE, portfolio_id=carteira_id, base_url=BASE_URL)
    assert briefing is not None

    cliente = TestClient(criar_app(banco, settings=Settings()))
    corpo = cliente.get(f"/api/briefing/preview?data={HOJE.isoformat()}").json()
    assert corpo["data"] == HOJE.isoformat()
    assert [e["linha"] for e in corpo["eventos"]] == [e.linha for e in briefing.eventos]
    assert [e["link"] for e in corpo["eventos"]] == [e.link for e in briefing.eventos]
