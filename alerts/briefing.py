"""Briefing matinal §16.3 — o e-mail das 7h30 com os eventos do dia da carteira.

A manhã do dia D cobre o dia D-1 INTEIRO em America/Sao_Paulo (nunca UTC):
alertas com `enviado_em` na janela, documentos com `data_entrega` na janela e
red flags por `criado_em` (data_abertura é NULL nas derivadas de call) — só
das empresas da carteira, posições vivas (`removido_em IS NULL`).

Zero evento = zero e-mail; carteira vazia = zero e-mail (silêncio é feature).
Idempotência dupla: guarda em pipeline_runs pela DATA DO BRIEFING gravada em
`detalhe` (run `sucesso` COM envio para a mesma data não reenvia — run sem
envio não bloqueia, para eventos que cheguem depois)
+ `Idempotency-Key: briefing-{portfolio}-{data}` no provedor. Falha de envio
vira carta DLQ e o run seguinte reenvia (a chave de idempotência protege
contra duplicata no provedor). Ressalva registrada: red flag re-criada por
recompute tem `criado_em` novo — se um recompute rodar de madrugada, flags
antigas podem reaparecer um dia no briefing (aceito no piloto; o caminho
curado é o alerta red_flag_nova).

Sem cron no piloto: run manual até 7h30 BRT (disciplina registrada).
Uso: uv run python -m alerts.briefing [--data AAAA-MM-DD]
"""

import argparse
import html
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.orm import Session

from alerts.envio import EmailAlerta, Enviador, EnviadorConsole, EnviadorResend
from core.config import Settings
from core.models import Alert, Company, Document, PipelineRun, Portfolio, PortfolioPosition
from core.textos import DISCLAIMER
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_BRIEFING = "briefing_matinal"
FUSO_SP = ZoneInfo("America/Sao_Paulo")


@dataclass(frozen=True)
class EventoBriefing:
    codigo_cvm: int
    nome_empresa: str
    categoria: str  # alerta | documento | red_flag
    linha: str
    link: str  # dossiê da empresa no app


@dataclass(frozen=True)
class Briefing:
    data: date
    portfolio_id: int
    carteira: str
    eventos: list[EventoBriefing]


@dataclass(frozen=True)
class ResultadoBriefing:
    eventos: int
    enviados: int
    falhas: int
    pulado: bool  # guarda de idempotência: já houve envio com sucesso no dia


def _janela_dia_anterior(data: date) -> tuple[datetime, datetime]:
    fim = datetime.combine(data, time.min, tzinfo=FUSO_SP)
    return fim - timedelta(days=1), fim


def _ja_enviado_para_a_data(engine: sa.Engine, data: date, portfolio_id: int) -> bool:
    """Guarda por (CARTEIRA, DATA DO BRIEFING) gravada em pipeline_runs.detalhe —
    a mesma granularidade da Idempotency-Key `briefing-{portfolio}-{data}`. Nunca
    pelo relógio de parede (bug real: `--data D` rodado noutro dia reenviava; a
    Idempotency-Key do provedor expira em 24h). alerts-1: sem o portfolio_id no
    filtro, um segundo portfolio na mesma data era silenciosamente pulado."""
    with Session(engine) as sessao:
        return (
            sessao.execute(
                sa.select(PipelineRun.id).where(
                    PipelineRun.job == JOB_BRIEFING,
                    PipelineRun.status == "sucesso",
                    PipelineRun.docs_processados > 0,
                    PipelineRun.detalhe["briefing_data"].astext == data.isoformat(),
                    PipelineRun.detalhe["portfolio_id"].astext == str(portfolio_id),
                )
            ).first()
            is not None
        )


def montar_briefing(
    engine: sa.Engine, *, data: date, portfolio_id: int, base_url: str
) -> Briefing | None:
    """Leitura pura das tabelas persistidas — o preview da API usa a MESMA função."""
    from alerts.gerar_alertas import versoes_padrao
    from core.models import RedFlag

    versoes = versoes_padrao(Settings().extraction_modelo)
    inicio, fim = _janela_dia_anterior(data)
    with Session(engine) as sessao:
        carteira = sessao.get(Portfolio, portfolio_id)
        if carteira is None:
            return None
        empresas = {
            company_id: (codigo_cvm, nome_pregao)
            for company_id, codigo_cvm, nome_pregao in sessao.execute(
                sa.select(Company.id, Company.codigo_cvm, Company.nome_pregao)
                .join(PortfolioPosition, PortfolioPosition.company_id == Company.id)
                .where(
                    PortfolioPosition.portfolio_id == portfolio_id,
                    PortfolioPosition.removido_em.is_(None),
                )
            ).all()
        }
        if not empresas:
            return None

        eventos: list[EventoBriefing] = []

        def _evento(company_id: int, categoria: str, linha: str) -> None:
            codigo, nome = empresas[company_id]
            eventos.append(
                EventoBriefing(
                    codigo_cvm=codigo,
                    nome_empresa=nome,
                    categoria=categoria,
                    linha=linha,
                    link=f"{base_url.rstrip('/')}/empresas/{codigo}",
                )
            )

        for alerta in sessao.execute(
            sa.select(Alert)
            .where(
                Alert.company_id.in_(empresas),
                Alert.enviado_em >= inicio,
                Alert.enviado_em < fim,
            )
            .order_by(Alert.enviado_em)
        ).scalars():
            _evento(
                alerta.company_id,
                "alerta",
                f"alerta enviado: {alerta.titulo} (severidade {alerta.severidade})",
            )

        for doc in sessao.execute(
            sa.select(Document)
            .where(
                Document.company_id.in_(empresas),
                Document.data_entrega >= inicio,
                Document.data_entrega < fim,
            )
            .order_by(Document.data_entrega)
        ).scalars():
            _evento(
                doc.company_id,
                "documento",
                f"{doc.categoria}: {doc.assunto or doc.tipo or 'documento novo'}",
            )

        for flag in sessao.execute(
            sa.select(RedFlag)
            .where(
                RedFlag.company_id.in_(empresas),
                RedFlag.criado_em >= inicio,
                RedFlag.criado_em < fim,
                RedFlag.vigente.is_(True),
                RedFlag.ativa.is_(True),  # abriu-e-resolveu no D-1 não é 'flag nova' (alerts-3)
                RedFlag.versao_pipeline.in_([versoes.sinais, versoes.diff]),
            )
            .order_by(RedFlag.criado_em)
        ).scalars():
            _evento(
                flag.company_id,
                "red_flag",
                f"red flag nova: {flag.tipo.replace('_', ' ')} (severidade {flag.severidade})",
            )

        from signals.insiders import eventos_insider

        for insider in eventos_insider(sessao)[0]:
            if insider.company_id in empresas and inicio.date() <= insider.ancora < fim.date():
                _evento(
                    insider.company_id,
                    "insider",
                    f"insiders: {insider.cargo} vendeu "
                    f"{insider.pct_saldo_vendido * 100:.0f}% da posição no mês "
                    f"(formulário CVM 44 entregue)",
                )

        if not eventos:
            return None
        return Briefing(
            data=data, portfolio_id=portfolio_id, carteira=carteira.nome, eventos=eventos
        )


def render_briefing(briefing: Briefing) -> EmailAlerta:
    """Formato §16.3: 1-2 linhas por evento, agrupado por empresa, link do dossiê."""
    dia = briefing.data.strftime("%d/%m/%Y")
    n = len(briefing.eventos)
    assunto = (
        f"[Binah] Briefing {dia} — {n} evento{'s' if n > 1 else ''} "
        f"na carteira “{briefing.carteira}”"
    )

    por_empresa: dict[int, list[EventoBriefing]] = {}
    for evento in briefing.eventos:
        por_empresa.setdefault(evento.codigo_cvm, []).append(evento)

    linhas_texto: list[str] = [f"Briefing {dia} — eventos de ontem na sua carteira:", ""]
    blocos_html = [
        "<p style='font-family:Georgia,serif;font-size:14px;color:#1a1d21'>"
        "<span style='color:#e08a00'>&#9679;</span> <strong>binah</strong>"
        " <span style='color:#8a93a0'>&middot; briefing matinal</span></p>",
        f"<h2>Briefing {dia}</h2>",
    ]
    for eventos in por_empresa.values():
        nome, link = eventos[0].nome_empresa, eventos[0].link
        linhas_texto.append(f"{nome}:")
        blocos_html.append(f"<h3>{html.escape(nome)}</h3><ul>")
        for evento in eventos:
            linhas_texto.append(f"  - {evento.linha}")
            blocos_html.append(f"<li>{html.escape(evento.linha)}</li>")
        linhas_texto += [f"  dossiê: {link}", ""]
        blocos_html.append(
            f'</ul><p><a href="{html.escape(link, quote=True)}">abrir dossiê</a></p>'
        )
    linhas_texto.append(DISCLAIMER)
    blocos_html.append(f"<p style='color:#777;font-size:12px'>{html.escape(DISCLAIMER)}</p>")

    return EmailAlerta(
        para=[],
        de="",
        assunto=assunto,
        texto="\n".join(linhas_texto),
        html="\n".join(blocos_html),
        idempotency_key=f"briefing-{briefing.portfolio_id}-{briefing.data.isoformat()}",
    )


def executar_briefing(
    engine: sa.Engine,
    enviador: Enviador,
    *,
    data: date,
    portfolio_id: int,
    de: str,
    para: list[str],
    base_url: str,
) -> ResultadoBriefing:
    with registrar_execucao(engine, JOB_BRIEFING) as execucao:
        # §18: até o run pulado fica em pipeline_runs (docs_processados=0 —
        # por isso ele mesmo não aciona a guarda em runs futuros)
        execucao.detalhe = {"briefing_data": data.isoformat(), "portfolio_id": portfolio_id}
        if _ja_enviado_para_a_data(engine, data, portfolio_id):
            execucao.custo_llm = Decimal(0)
            return ResultadoBriefing(eventos=0, enviados=0, falhas=0, pulado=True)

        briefing = montar_briefing(engine, data=data, portfolio_id=portfolio_id, base_url=base_url)
        if briefing is None:
            execucao.custo_llm = Decimal(0)
            return ResultadoBriefing(eventos=0, enviados=0, falhas=0, pulado=False)

        email = replace(render_briefing(briefing), de=de, para=para)
        referencia = email.idempotency_key
        try:
            enviador.enviar(email)
        except Exception as exc:  # falha de provedor: carta DLQ, run seguinte reenvia
            with Session(engine) as sessao, sessao.begin():
                registrar_carta_dlq(sessao, JOB_BRIEFING, referencia, repr(exc))
            execucao.erros = {"falha_envio": repr(exc)}
            execucao.custo_llm = Decimal(0)
            return ResultadoBriefing(
                eventos=len(briefing.eventos), enviados=0, falhas=1, pulado=False
            )
        with Session(engine) as sessao, sessao.begin():
            resolver_carta_dlq(sessao, JOB_BRIEFING, referencia)
        execucao.docs_processados = 1
        execucao.custo_llm = Decimal(0)
        return ResultadoBriefing(eventos=len(briefing.eventos), enviados=1, falhas=0, pulado=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="Briefing matinal §16.3 (Etapa 11)")
    parser.add_argument("--data", type=date.fromisoformat, default=None)
    args = parser.parse_args()
    data = args.data or datetime.now(tz=FUSO_SP).date()

    settings = Settings()
    if not settings.alerts_email_para:
        raise SystemExit("ALERTS_EMAIL_PARA ausente no .env — sem destinatário não há briefing")
    engine = sa.create_engine(settings.database_url)
    with Session(engine) as sessao:
        portfolio_id = (
            sessao.execute(sa.select(Portfolio.id).order_by(Portfolio.id)).scalars().first()
        )
    if portfolio_id is None:
        raise SystemExit("nenhuma carteira — rode uv run python -m api.seed_piloto")

    enviador: Enviador = (
        EnviadorResend(settings.resend_api_key) if settings.resend_api_key else EnviadorConsole()
    )
    resultado = executar_briefing(
        engine,
        enviador,
        data=data,
        portfolio_id=portfolio_id,
        de=settings.alerts_email_from,
        para=[settings.alerts_email_para],
        base_url=settings.app_base_url,
    )
    modo = "resend" if settings.resend_api_key else "console"
    print(
        f"briefing_matinal ({modo}, {data.isoformat()}): {resultado.eventos} eventos | "
        f"{resultado.enviados} enviado(s) | {resultado.falhas} falha(s)"
        + (" | PULADO (já enviado para esta data)" if resultado.pulado else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
