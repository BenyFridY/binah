"""Registro de execuções de job em pipeline_runs (§18: todo job registrado, sem exceção)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import PipelineRun


@dataclass
class Execucao:
    """Estado que o corpo do job preenche antes de sair do contexto."""

    docs_processados: int = 0
    erros: dict[str, Any] | None = field(default=None)


@contextmanager
def registrar_execucao(engine: sa.Engine, job: str) -> Iterator[Execucao]:
    """Registra o job em pipeline_runs: 'executando' → 'sucesso' | 'falha' (re-levanta).

    O corpo atualiza `execucao.docs_processados` (e `erros`, para anomalias contadas);
    exceção grava status 'falha' com a mensagem e propaga.
    """
    with Session(engine) as sessao, sessao.begin():
        linha = PipelineRun(
            job=job,
            iniciado=datetime.now(tz=UTC),
            status="executando",
            docs_processados=0,
        )
        sessao.add(linha)
        sessao.flush()
        execucao_id = linha.id

    def _finalizar(**valores: object) -> None:
        with Session(engine) as sessao, sessao.begin():
            sessao.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == execucao_id)
                .values(terminado=datetime.now(tz=UTC), **valores)
            )

    execucao = Execucao()
    try:
        yield execucao
    except Exception as exc:
        _finalizar(status="falha", erros={"erro": str(exc)})
        raise
    _finalizar(status="sucesso", docs_processados=execucao.docs_processados, erros=execucao.erros)
