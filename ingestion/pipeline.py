"""Infra comum de jobs: pipeline_runs (§18: todo job registrado) e cartas na dlq.

A dlq guarda uma carta por (job, referencia); falha recorrente acumula
`tentativas` na MESMA carta e sucesso posterior preenche `resolvido_em` —
nada é deletado. Usada pelo download de PDFs (Etapa 3, referencia =
protocolo_enet) e pela carga de financials (Etapa 4, referencia = "ITR:2025").
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.models import DeadLetter, PipelineRun


@dataclass
class Execucao:
    """Estado que o corpo do job preenche antes de sair do contexto."""

    docs_processados: int = 0
    erros: dict[str, Any] | None = field(default=None)
    custo_llm: Decimal | None = None  # preenchido pelos jobs que pagam LLM (Etapa 6+, §12.2)
    detalhe: dict[str, Any] | None = None  # parâmetros que guardas de idempotência releem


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
    _finalizar(
        status="sucesso",
        docs_processados=execucao.docs_processados,
        erros=execucao.erros,
        custo_llm=execucao.custo_llm,
        detalhe=execucao.detalhe,
    )


def registrar_carta_dlq(sessao: Session, job: str, referencia: str, erro: str) -> None:
    """Abre (ou reacende) a carta do item: tentativas acumulam, resolvido_em zera."""
    agora = datetime.now(tz=UTC)
    sessao.execute(
        insert(DeadLetter)
        .values(
            job=job,
            referencia=referencia,
            erro=erro,
            tentativas=1,
            criado_em=agora,
            atualizado_em=agora,
        )
        .on_conflict_do_update(
            index_elements=[DeadLetter.job, DeadLetter.referencia],
            set_={
                "erro": erro,
                "tentativas": DeadLetter.tentativas + 1,
                "atualizado_em": agora,
                "resolvido_em": None,
            },
        )
    )


def resolver_carta_dlq(sessao: Session, job: str, referencia: str) -> None:
    """Sucesso fecha a carta aberta, se houver (a carta em si nunca é deletada)."""
    agora = datetime.now(tz=UTC)
    sessao.execute(
        sa.update(DeadLetter)
        .where(
            DeadLetter.job == job,
            DeadLetter.referencia == referencia,
            DeadLetter.resolvido_em.is_(None),
        )
        .values(resolvido_em=agora, atualizado_em=agora)
    )
