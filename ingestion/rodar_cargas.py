"""Runner das cargas diárias — traz a base para hoje com um comando, sem LLM.

Roda in-process, em sequência, os jobs GRÁTIS e idempotentes do pipeline; cada
job continua dono do próprio registro em pipeline_runs e da própria DLQ (§18) —
aqui vivem só a ORDEM, o continua-no-erro e o resumo. Extração LLM (fato
relevante, call, diff de FRE), transcrição em GPU e aquisição de áudio ficam
FORA por custo: são decisão de orçamento, não rotina.

Uso: uv run python -m ingestion.rodar_cargas
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Job:
    """Um passo do runner: nome humano + main() que devolve exit code."""

    nome: str
    executar: Callable[[], int]


def jobs_padrao() -> tuple[Job, ...]:
    """Os jobs grátis na ordem do pipeline (documentos -> mercado -> sinais).

    Imports adiados: cada módulo puxa as próprias dependências pesadas
    (pymupdf, docling) e o runner não deve pagá-las para ser importado.
    """
    from ingestion import (
        carga_aluguel,
        carga_debentures,
        carga_financials,
        carga_fre,
        carga_ipe,
        carga_precos,
        carga_vlmo,
        download_pdfs,
    )
    from parsing import parse_fre, parse_pdfs
    from signals import computar_sinais

    return (
        Job("carga_ipe", lambda: carga_ipe.main([])),
        Job("download_pdfs", lambda: download_pdfs.main([])),
        Job("parse_pdfs", lambda: parse_pdfs.main([])),
        Job("carga_precos", carga_precos.main),
        Job("carga_aluguel", lambda: carga_aluguel.main([])),
        Job("carga_debentures", lambda: carga_debentures.main([])),
        Job("carga_vlmo", carga_vlmo.main),
        Job("carga_financials", lambda: carga_financials.main([])),
        Job("carga_fre", carga_fre.main),
        Job("parse_fre", parse_fre.main),
        Job("computar_sinais", computar_sinais.main),
    )


def _contar_dlq_no_banco() -> int:
    import sqlalchemy as sa

    from core.config import Settings
    from core.models import DeadLetter

    engine = sa.create_engine(Settings().database_url)
    try:
        with engine.connect() as conexao:
            return int(
                conexao.execute(sa.select(sa.func.count()).select_from(DeadLetter)).scalar_one()
            )
    finally:
        engine.dispose()


def rodar(
    jobs: Sequence[Job],
    *,
    saida: Callable[[str], None] = print,
    contar_dlq: Callable[[], int] | None = None,
) -> int:
    """Executa os jobs em ordem; falha de um NÃO derruba os seguintes.

    Devolve 0 se tudo passou, 1 se qualquer job falhou (exceção ou exit != 0).
    """
    cartas_antes: int | None = None
    if contar_dlq is not None:
        try:
            cartas_antes = contar_dlq()
        except Exception:
            cartas_antes = None

    resultados: list[tuple[str, str]] = []
    for job in jobs:
        saida(f"-- {job.nome}")
        try:
            codigo = job.executar()
        except Exception as excecao:  # continua-no-erro: o resumo é o tratamento
            resultados.append((job.nome, f"falha ({excecao!r})"))
            continue
        resultados.append((job.nome, "ok" if codigo == 0 else f"falha (exit {codigo})"))

    saida("== resumo das cargas ==")
    for nome, estado in resultados:
        saida(f"{nome:<18} {estado}")

    if contar_dlq is not None:
        try:
            cartas_depois: int | None = contar_dlq()
        except Exception:
            cartas_depois = None
        if cartas_antes is None or cartas_depois is None:
            saida("cartas na DLQ: contagem indisponível")
        else:
            saida(f"{cartas_depois - cartas_antes} carta(s) nova(s) na DLQ")

    return 0 if all(estado == "ok" for _, estado in resultados) else 1


def main() -> int:
    return rodar(jobs_padrao(), contar_dlq=_contar_dlq_no_banco)


if __name__ == "__main__":
    sys.exit(main())
