"""Carga da curadoria de RI (Etapa 7): preenche as colunas curadas de companies.

As colunas ri_url/ri_platform/youtube_channel são curadoria humana (§12.1) — a
carga do universo NUNCA as toca (decisão 2026-07-07); esta carga é a única que
escreve nelas, a partir de `ingestion/dados/calls_curadoria.json` (medido com
dado real na Fase 0 da Etapa 7). Idempotente: rodar duas vezes dá no mesmo.

    uv run python -m ingestion.carga_curadoria_ri
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, CompanyAlias
from ingestion.pipeline import registrar_execucao

JOB_CARGA_CURADORIA = "carga_curadoria_ri"
ARQUIVO_CURADORIA = Path(__file__).parent / "dados" / "calls_curadoria.json"

_COLUNAS_CURADAS = ("ri_url", "ri_platform", "youtube_channel")


@dataclass(frozen=True)
class ResultadoCuradoria:
    atualizadas: int
    tickers_desconhecidos: int


def carregar_arquivo(caminho: Path = ARQUIVO_CURADORIA) -> list[dict[str, Any]]:
    empresas: list[dict[str, Any]] = json.loads(caminho.read_text(encoding="utf-8"))["empresas"]
    return empresas


def resolver_ticker(sessao: Session, ticker: str) -> int | None:
    return sessao.execute(
        sa.select(CompanyAlias.company_id).where(
            CompanyAlias.tipo == "ticker", CompanyAlias.valor == ticker
        )
    ).scalar_one_or_none()


def carregar_curadoria(engine: sa.Engine, empresas: list[dict[str, Any]]) -> ResultadoCuradoria:
    with registrar_execucao(engine, JOB_CARGA_CURADORIA) as execucao:
        atualizadas = desconhecidos = 0
        with Session(engine) as sessao, sessao.begin():
            for empresa in empresas:
                company_id = resolver_ticker(sessao, empresa["ticker"])
                if company_id is None:
                    desconhecidos += 1
                    continue
                valores = {c: empresa[c] for c in _COLUNAS_CURADAS if c in empresa}
                if valores:
                    sessao.execute(
                        sa.update(Company).where(Company.id == company_id).values(**valores)
                    )
                atualizadas += 1
        execucao.docs_processados = atualizadas
        if desconhecidos:
            execucao.erros = {"tickers_desconhecidos": desconhecidos}
        return ResultadoCuradoria(atualizadas, desconhecidos)


def main() -> int:
    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    try:
        resultado = carregar_curadoria(engine, carregar_arquivo())
    finally:
        engine.dispose()
    print(
        f"curadoria: {resultado.atualizadas} empresas atualizadas, "
        f"{resultado.tickers_desconhecidos} tickers desconhecidos"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
