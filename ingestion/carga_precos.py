"""Carga de cotações diárias (pós-§17, P1 — preço-validador do estudo de evento).

Fonte: Yahoo chart API (5 anos diários + adjclose + ^BVSP, grátis — validado
2026-07-16; brapi free dá só 1 mês sem índice; a paga é o caminho §4.3 de
produção, plugável pela coluna `fonte`). Universo = todos os aliases ticker
vigentes + o benchmark. Upsert por (simbolo, data, fonte): `fechamento_ajustado`
ATUALIZA (provento reajusta a série retroativamente — desvio registrado no
modelo); pregão com close NULL é pulado e CONTADO. Símbolo que falha vira
carta DLQ e não derruba o lote.

Uso: uv run python -m ingestion.carga_precos [--simbolos DIRR3,^BVSP] [--range 5y]
"""

import argparse
import time as time_mod
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import CompanyAlias, Price
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_PRECOS = "carga_precos"
BENCHMARK = "^BVSP"
URL_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{simbolo}"
USER_AGENT = "Mozilla/5.0"  # mesmo padrão do rad (PROGRESS 2026-07-07)
FUSO_SP = ZoneInfo("America/Sao_Paulo")
TENTATIVAS = 3
FONTE = "yahoo"


@dataclass(frozen=True)
class LinhaPreco:
    data: Any  # datetime.date
    fechamento: Decimal
    fechamento_ajustado: Decimal
    volume: int | None


@dataclass(frozen=True)
class ResultadoPrecos:
    simbolos: int
    gravadas: int
    puladas: int
    falhas: int


def _para_yahoo(simbolo: str) -> str:
    return simbolo if simbolo.startswith("^") else f"{simbolo}.SA"


def _decimal(valor: float) -> Decimal:
    return Decimal(str(round(valor, 6)))


def linhas_do_payload(payload: dict[str, Any]) -> tuple[list[LinhaPreco], int]:
    """Parse do chart do Yahoo: (linhas válidas, pregões pulados por close NULL)."""
    resultado = payload["chart"]["result"][0]
    quote = resultado["indicators"]["quote"][0]
    ajustados = resultado["indicators"]["adjclose"][0]["adjclose"]
    linhas: list[LinhaPreco] = []
    puladas = 0
    for ts, close, ajustado, volume in zip(
        resultado["timestamp"], quote["close"], ajustados, quote["volume"], strict=True
    ):
        if close is None or ajustado is None:
            puladas += 1
            continue
        linhas.append(
            LinhaPreco(
                data=datetime.fromtimestamp(ts, tz=FUSO_SP).date(),
                fechamento=_decimal(close),
                fechamento_ajustado=_decimal(ajustado),
                volume=int(volume) if volume is not None else None,
            )
        )
    return linhas, puladas


def _simbolos_do_universo(sessao: Session) -> list[str]:
    tickers = sessao.execute(
        sa.select(CompanyAlias.valor)
        .where(CompanyAlias.tipo == "ticker", CompanyAlias.vigente_ate.is_(None))
        .order_by(CompanyAlias.valor)
    ).scalars()
    return [*tickers, BENCHMARK]


def _company_por_ticker(sessao: Session) -> dict[str, int]:
    return {
        valor: company_id
        for valor, company_id in sessao.execute(
            sa.select(CompanyAlias.valor, CompanyAlias.company_id).where(
                CompanyAlias.tipo == "ticker", CompanyAlias.vigente_ate.is_(None)
            )
        ).all()
    }


def _baixar(cliente: httpx.Client, simbolo: str, intervalo: str, pausa_seg: float) -> Any:
    ultimo: Exception = RuntimeError("sem tentativa")
    for tentativa in range(TENTATIVAS):
        try:
            resposta = cliente.get(
                URL_CHART.format(simbolo=_para_yahoo(simbolo)),
                params={"range": intervalo, "interval": "1d"},
                headers={"User-Agent": USER_AGENT},
            )
            if resposta.is_error:
                raise RuntimeError(f"yahoo {resposta.status_code}: {resposta.text[:200]}")
            return resposta.json()
        except Exception as exc:
            ultimo = exc
            if tentativa < TENTATIVAS - 1:
                time_mod.sleep(pausa_seg * (2**tentativa))
    raise ultimo


def _gravar(
    sessao: Session, simbolo: str, company_id: int | None, linhas: list[LinhaPreco]
) -> None:
    agora = datetime.now(tz=UTC)
    for linha in linhas:
        sessao.execute(
            insert(Price)
            .values(
                company_id=company_id,
                simbolo=simbolo,
                data=linha.data,
                fechamento=linha.fechamento,
                fechamento_ajustado=linha.fechamento_ajustado,
                volume=linha.volume,
                fonte=FONTE,
                atualizado_em=agora,
            )
            .on_conflict_do_update(
                index_elements=["simbolo", "data", "fonte"],
                set_={
                    "fechamento": linha.fechamento,
                    "fechamento_ajustado": linha.fechamento_ajustado,
                    "volume": linha.volume,
                    "atualizado_em": agora,
                },
            )
        )


def executar_carga_precos(
    engine: sa.Engine,
    *,
    cliente: httpx.Client | None = None,
    simbolos: list[str] | None = None,
    intervalo: str = "5y",
    pausa_seg: float = 0.5,
) -> ResultadoPrecos:
    cliente = cliente or httpx.Client(timeout=30)
    with registrar_execucao(engine, JOB_PRECOS) as execucao:
        with Session(engine) as sessao:
            if simbolos is None:
                simbolos = _simbolos_do_universo(sessao)
            company_por_ticker = _company_por_ticker(sessao)

        gravadas = 0
        puladas = 0
        falhas: dict[str, str] = {}
        for indice, simbolo in enumerate(simbolos):
            if indice > 0 and pausa_seg > 0:
                time_mod.sleep(pausa_seg)
            try:
                payload = _baixar(cliente, simbolo, intervalo, pausa_seg)
                linhas, puladas_simbolo = linhas_do_payload(payload)
                with Session(engine) as sessao, sessao.begin():
                    _gravar(sessao, simbolo, company_por_ticker.get(simbolo), linhas)
                    resolver_carta_dlq(sessao, JOB_PRECOS, simbolo)
                gravadas += len(linhas)
                puladas += puladas_simbolo
            except Exception as exc:  # símbolo isolado: DLQ, lote segue
                falhas[simbolo] = repr(exc)
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_PRECOS, simbolo, repr(exc))

        execucao.docs_processados = gravadas
        execucao.detalhe = {"simbolos": len(simbolos), "puladas": puladas}
        if falhas:
            execucao.erros = {"falhas": falhas}
    return ResultadoPrecos(
        simbolos=len(simbolos), gravadas=gravadas, puladas=puladas, falhas=len(falhas)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Carga de cotações (P1 preço-validador)")
    parser.add_argument("--simbolos", default=None, help="lista separada por vírgula")
    parser.add_argument("--range", dest="intervalo", default="5y")
    args = parser.parse_args()

    engine = sa.create_engine(Settings().database_url)
    resultado = executar_carga_precos(
        engine,
        simbolos=args.simbolos.split(",") if args.simbolos else None,
        intervalo=args.intervalo,
    )
    print(
        f"carga_precos: {resultado.simbolos} símbolos | {resultado.gravadas} linhas | "
        f"{resultado.puladas} pregões pulados | {resultado.falhas} falhas (dlq)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
