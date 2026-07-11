"""Observabilidade LLM (§6.5): Langfuse Cloud quando há chaves, no-op sem elas.

Os traces carregam prompt, documento (público, da CVM), payload extraído,
tokens e erro — NUNCA dado de carteira de cliente (§7.8). Sem as chaves no
`.env` tudo vira no-op: testes e CI ficam fora da rede, e instrumentação
nunca pode derrubar o pipeline.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from core.config import Settings

if TYPE_CHECKING:
    from langfuse import Langfuse


class _GeracaoNula:
    """Tracing desligado: aceita e descarta as mesmas chamadas da geração real."""

    def update(self, **campos: Any) -> None:
        return None


class Observabilidade:
    def __init__(self, settings: Settings) -> None:
        self._cliente: Langfuse | None = None
        if settings.langfuse_public_key and settings.langfuse_secret_key:
            from langfuse import Langfuse  # import tardio: sem chaves, nem carrega o SDK

            self._cliente = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                host=settings.langfuse_host,
            )

    @contextmanager
    def geracao(self, nome: str, modelo: str, entrada: str) -> Iterator[Any]:
        """Escopo de UMA chamada ao LLM; o chamador preenche `update(output=, usage_details=)`."""
        if self._cliente is None:
            yield _GeracaoNula()
            return
        with self._cliente.start_as_current_observation(
            name=nome, as_type="generation", model=modelo, input=entrada
        ) as geracao:
            yield geracao

    def encerrar(self) -> None:
        if self._cliente is not None:
            self._cliente.flush()
