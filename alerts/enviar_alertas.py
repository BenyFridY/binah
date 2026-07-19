"""Job da Etapa 10: alerts aprovados → e-mail → status enviado (§16.2, §7.6).

Transação por alerta; falha de provedor NÃO derruba o lote: o alerta continua
`aprovado` (re-run reenvia — a Idempotency-Key do Resend evita duplicata) e a
carta fica na DLQ. Só o painel aprova; só este job envia.

Uso: uv run python -m alerts.enviar_alertas [--limite N]
"""

import argparse
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from alerts.envio import Enviador, EnviadorConsole, EnviadorResend, render_email
from core.config import Settings
from core.models import Alert, Company
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_ENVIO = "enviar_alertas"


@dataclass(frozen=True)
class ResultadoEnvio:
    aprovados: int
    enviados: int
    falhas: int


def executar_envio(
    engine: sa.Engine,
    enviador: Enviador,
    *,
    de: str,
    para: list[str],
    feedback_base_url: str | None = None,
    limite: int | None = None,
) -> ResultadoEnvio:
    with registrar_execucao(engine, JOB_ENVIO) as execucao:
        with Session(engine) as sessao:
            pendentes = (
                sessao.execute(
                    sa.select(Alert.id)
                    .where(Alert.status == "aprovado")
                    .order_by(Alert.id)
                    .limit(limite)
                )
                .scalars()
                .all()
            )

        enviados = 0
        falhas: dict[str, str] = {}
        for alerta_id in pendentes:
            referencia = f"alerta-{alerta_id}"
            try:
                with Session(engine) as sessao, sessao.begin():
                    linha = sessao.execute(
                        sa.select(Alert, Company.nome_pregao)
                        .join(Company, Alert.company_id == Company.id)
                        .where(Alert.id == alerta_id, Alert.status == "aprovado")
                    ).first()
                    if linha is None:  # corrida com o painel: no-op
                        continue
                    alerta, nome_empresa = linha
                    email = replace(
                        render_email(
                            alerta,
                            nome_empresa=nome_empresa,
                            feedback_base_url=feedback_base_url,
                        ),
                        para=para,
                        de=de,
                    )
                    enviador.enviar(email)
                    alerta.status = "enviado"
                    alerta.enviado_em = datetime.now(tz=UTC)
                    resolver_carta_dlq(sessao, JOB_ENVIO, referencia)
                enviados += 1
            except Exception as exc:  # falha isolada: alerta segue aprovado
                falhas[referencia] = repr(exc)
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_ENVIO, referencia, repr(exc))

        execucao.docs_processados = enviados
        execucao.custo_llm = Decimal(0)
        execucao.erros = {"falhas": falhas} if falhas else None

    return ResultadoEnvio(aprovados=len(pendentes), enviados=enviados, falhas=len(falhas))


def main() -> int:
    parser = argparse.ArgumentParser(description="Envio de alertas aprovados (Etapa 10)")
    parser.add_argument("--limite", type=int, default=None)
    args = parser.parse_args()

    settings = Settings()
    if not settings.alerts_email_para:
        raise SystemExit("ALERTS_EMAIL_PARA ausente no .env — sem destinatário não há envio")
    enviador: Enviador = (
        EnviadorResend(settings.resend_api_key) if settings.resend_api_key else EnviadorConsole()
    )
    engine = sa.create_engine(settings.database_url)
    resultado = executar_envio(
        engine,
        enviador,
        de=settings.alerts_email_from,
        para=[settings.alerts_email_para],
        feedback_base_url=settings.alerts_feedback_base_url,
        limite=args.limite,
    )
    modo = "resend" if settings.resend_api_key else "console"
    print(
        f"enviar_alertas ({modo}): {resultado.aprovados} aprovados | "
        f"{resultado.enviados} enviados | {resultado.falhas} falhas (dlq)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
