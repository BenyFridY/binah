"""Carga de posições em aberto de empréstimo de ativos — B3 BTB (P4, item 3).

Fonte validada com amostra real (2026-07-17): POST público
`arquivos.b3.com.br/bdi/table/BTBLendingOpenPosition/{dia}/{dia}/{pág}/{take}`
com corpo `{}` devolve o envelope JSON do BDI (layout oficial no glossário de
Dados Públicos 05/09/2023). Achados que moldaram o código:

- as colunas vêm POSICIONAIS em `values`; o contrato é o array `columns` —
  o parser resolve os índices POR NOME e layout desconhecido é falha
  explícita (LayoutInesperado → DLQ), nunca leitura torta;
- a B3 publica por ativo as linhas Registro / Neg. Eletrônica D+0 / D+1 /
  ETF de Renda Fixa e a linha 'Total' (preço médio nulo). Tudo do universo é
  gravado; a leitura usa 'Total';
- `take` máximo real é 1000 (3000 → HTTP 400); ~4 páginas/dia;
- histórico limitado a D-21 (limitDate) → o job é DIÁRIO e a série se
  constrói para frente, como o insider CVM 44; dia sem pregão volta vazio
  e é contado, não é erro.

Uso: uv run python -m ingestion.carga_aluguel [--de 2026-06-25] [--ate 2026-07-16]
(sem flags: do dia seguinte ao último gravado — ou D-21 no primeiro run — até ontem)
"""

from __future__ import annotations

import argparse
import time as time_mod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import CompanyAlias, LendingPosition
from ingestion.http import _STATUS_RETRY
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_ALUGUEL = "carga_aluguel"
URL_TABELA = (
    "https://arquivos.b3.com.br/bdi/table/BTBLendingOpenPosition/{dia}/{dia}/{pagina}/{take}"
)
TAKE = 1000  # máximo aceito pela B3 (validado: 3000 → HTTP 400)
MERCADO_TOTAL = "Total"
JANELA_PRIMEIRO_RUN_DIAS = 21  # limitDate D-21 da tabela — mais que isso a B3 não serve
USER_AGENT = "Mozilla/5.0"  # mesmo padrão do rad e do Yahoo (PROGRESS 2026-07-07)
TENTATIVAS = 3

# Colunas exigidas do envelope (nomes oficiais do array `columns` do BDI).
_COLUNAS = (
    "DtRef",
    "TckrSymb",
    "ISIN",
    "Company",
    "Type",
    "Market",
    "StockBalance",
    "AvgPric",
    "Balance",
)

Baixador = Callable[[date, int], dict[str, Any]]


class LayoutInesperado(Exception):
    """O envelope do BDI mudou de shape — parar e avisar, nunca ler torto."""


@dataclass(frozen=True)
class LinhaAluguel:
    data: date
    ticker: str
    isin: str | None
    empresa: str | None
    tipo: str | None
    mercado: str
    saldo_quantidade: Decimal
    preco_medio: Decimal | None
    saldo_brl: Decimal | None


@dataclass(frozen=True)
class ResultadoCargaAluguel:
    dias: int  # dias úteis consultados
    gravadas: int
    ignoradas: int  # linhas de tickers fora do universo (BDRs, FIIs, ETFs…)
    sem_pregao: int  # dias consultados que voltaram vazios (feriado)
    falhas: int  # dias com carta na DLQ


def _decimal(valor: Any) -> Decimal | None:
    return None if valor is None else Decimal(str(valor))


def parse_pagina(payload: dict[str, Any]) -> tuple[list[LinhaAluguel], int]:
    """(linhas, pageCount) de uma página do envelope — índices resolvidos por nome."""
    tabela = payload.get("table") or {}
    colunas = {c.get("name"): indice for indice, c in enumerate(tabela.get("columns") or [])}
    faltando = [nome for nome in _COLUNAS if nome not in colunas]
    if faltando:
        raise LayoutInesperado(f"colunas ausentes no envelope do BDI: {faltando}")
    linhas = []
    for valores in tabela.get("values") or []:
        bruto = {nome: valores[colunas[nome]] for nome in _COLUNAS}
        saldo = _decimal(bruto["StockBalance"])
        if bruto["TckrSymb"] is None or bruto["DtRef"] is None or saldo is None:
            raise LayoutInesperado(f"linha sem ticker/data/saldo: {valores!r}")
        linhas.append(
            LinhaAluguel(
                data=date.fromisoformat(str(bruto["DtRef"])[:10]),
                ticker=str(bruto["TckrSymb"]),
                isin=bruto["ISIN"],
                empresa=bruto["Company"],
                tipo=bruto["Type"],
                mercado=str(bruto["Market"]),
                saldo_quantidade=saldo,
                preco_medio=_decimal(bruto["AvgPric"]),
                saldo_brl=_decimal(bruto["Balance"]),
            )
        )
    return linhas, int(tabela.get("pageCount") or 1)


def _tickers_do_universo(engine: sa.Engine) -> dict[str, int]:
    with Session(engine) as sessao:
        return {
            valor: company_id
            for valor, company_id in sessao.execute(
                sa.select(CompanyAlias.valor, CompanyAlias.company_id).where(
                    CompanyAlias.tipo == "ticker"
                )
            ).all()
        }


def _dias_uteis(de: date, ate: date) -> list[date]:
    dias = []
    dia = de
    while dia <= ate:
        if dia.weekday() < 5:  # feriado volta vazio da B3 e é contado como sem_pregao
            dias.append(dia)
        dia += timedelta(days=1)
    return dias


def _intervalo_padrao(engine: sa.Engine) -> tuple[date, date]:
    """Incremental: do dia seguinte ao último gravado (ou D-21) até ontem."""
    ontem = date.today() - timedelta(days=1)
    with engine.connect() as conn:
        ultimo = conn.execute(sa.select(sa.func.max(LendingPosition.data))).scalar()
    inicio = (
        ultimo + timedelta(days=1)
        if ultimo is not None
        else ontem - timedelta(days=JANELA_PRIMEIRO_RUN_DIAS)
    )
    return inicio, ontem


def _gravar(
    engine: sa.Engine, linhas: list[LinhaAluguel], tickers: dict[str, int]
) -> tuple[int, int]:
    """(gravadas, ignoradas). Upsert idempotente por (ticker, data, mercado)."""
    agora = datetime.now(UTC)
    do_universo = [linha for linha in linhas if linha.ticker in tickers]
    if not do_universo:
        return 0, len(linhas)
    with Session(engine) as sessao, sessao.begin():
        # returning conta só o que ENTROU (multi-values devolve rowcount -1)
        inseridas = sessao.execute(
            insert(LendingPosition)
            .values(
                [
                    {
                        "company_id": tickers[linha.ticker],
                        "ticker": linha.ticker,
                        "data": linha.data,
                        "mercado": linha.mercado,
                        "saldo_quantidade": linha.saldo_quantidade,
                        "preco_medio": linha.preco_medio,
                        "saldo_brl": linha.saldo_brl,
                        "criado_em": agora,
                    }
                    for linha in do_universo
                ]
            )
            .on_conflict_do_nothing()
            .returning(LendingPosition.id)
        ).all()
        gravadas = len(inseridas)
    return gravadas, len(linhas) - len(do_universo)


def executar_carga(
    engine: sa.Engine,
    *,
    baixar: Baixador,
    de: date | None = None,
    ate: date | None = None,
) -> ResultadoCargaAluguel:
    """Carrega as posições dos dias úteis do intervalo, registrando em pipeline_runs.

    `baixar(dia, pagina)` devolve o envelope de UMA página — os testes injetam
    a fixture real; a produção usa a API pública do BDI. Falha de um dia vira
    carta na DLQ com o dia como referência e não derruba o lote (§18).
    """
    if de is None or ate is None:
        de_padrao, ate_padrao = _intervalo_padrao(engine)
        de, ate = de or de_padrao, ate or ate_padrao
    with registrar_execucao(engine, JOB_ALUGUEL) as execucao:
        tickers = _tickers_do_universo(engine)
        gravadas = ignoradas = sem_pregao = falhas = 0
        dias = _dias_uteis(de, ate)
        for dia in dias:
            try:
                linhas_do_dia: list[LinhaAluguel] = []
                pagina, paginas = 1, None
                while paginas is None or pagina <= paginas:
                    linhas, pagecount = parse_pagina(baixar(dia, pagina))
                    if paginas is None:
                        paginas = pagecount  # o total é fixado pela PRIMEIRA página
                    elif pagecount != paginas:
                        # página posterior com total diferente: anomalia, nunca
                        # truncar o dia em silêncio (ingest-mkt-1) → DLQ.
                        msg = (
                            f"pageCount divergente no dia {dia}: página 1 disse "
                            f"{paginas}, página {pagina} disse {pagecount}"
                        )
                        raise LayoutInesperado(msg)
                    linhas_do_dia.extend(linhas)
                    pagina += 1
            except Exception as excecao:
                falhas += 1
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_ALUGUEL, dia.isoformat(), str(excecao))
                continue
            if not linhas_do_dia:
                sem_pregao += 1
                continue
            novas, fora = _gravar(engine, linhas_do_dia, tickers)
            gravadas += novas
            ignoradas += fora
            with Session(engine) as sessao, sessao.begin():
                resolver_carta_dlq(sessao, JOB_ALUGUEL, dia.isoformat())

        execucao.docs_processados = gravadas
        anomalias = {"falhas": falhas, "sem_pregao": sem_pregao, "fora_do_universo": ignoradas}
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoCargaAluguel(len(dias), gravadas, ignoradas, sem_pregao, falhas)


def baixador_producao(
    cliente: httpx.Client, espera: Callable[[float], None] = time_mod.sleep
) -> Baixador:
    """POST com retry/backoff (o helper compartilhado de ingestion/http.py é GET)."""

    def baixar(dia: date, pagina: int) -> dict[str, Any]:
        url = URL_TABELA.format(dia=dia.isoformat(), pagina=pagina, take=TAKE)
        backoff = 1.0
        for tentativa in range(1, TENTATIVAS + 1):
            try:
                resposta = cliente.post(url, json={})
                # 429/408 são transientes (mesma disciplina §18 do get_com_retry):
                # tratá-los como definitivo mandava o dia p/ DLQ no primeiro 429.
                retryavel = resposta.status_code >= 500 or resposta.status_code in _STATUS_RETRY
                if not retryavel:
                    resposta.raise_for_status()
                    corpo: dict[str, Any] = resposta.json()
                    return corpo
                if tentativa == TENTATIVAS:
                    resposta.raise_for_status()
            except httpx.TransportError:
                if tentativa == TENTATIVAS:
                    raise
            espera(backoff)
            backoff *= 2
        raise AssertionError("inalcançável: a última tentativa retorna ou levanta")

    return baixar


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Carga de aluguel de ativos B3 (P4)")
    parser.add_argument("--de", type=date.fromisoformat, default=None)
    parser.add_argument("--ate", type=date.fromisoformat, default=None)
    args = parser.parse_args(argv)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    cliente = httpx.Client(
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        timeout=120,
    )
    try:
        resultado = executar_carga(
            engine, baixar=baixador_producao(cliente), de=args.de, ate=args.ate
        )
    finally:
        cliente.close()
        engine.dispose()
    print(
        f"aluguel: {resultado.dias} dias úteis, {resultado.gravadas} posições gravadas, "
        f"{resultado.ignoradas} fora do universo, {resultado.sem_pregao} sem pregão, "
        f"{resultado.falhas} falhas (dlq)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
