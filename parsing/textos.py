"""Seleção do texto VIGENTE de um documento — regra da Etapa 5, consumida pela 6+.

Precedência: docling > pymupdf4llm, na maior parser_versao. O parser pesado só
roda quando a heurística viu defeito no clássico, então quando a linha docling
existe ela é a leitura melhor; entre versões da mesma lib, a mais nova venceu.
A comparação de versão é numérica ("1.9" < "1.28"), nunca lexicográfica.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlalchemy as sa

from core.models import DocumentText

PARSER_PREFERIDO = "docling"


@dataclass(frozen=True)
class TextoVigente:
    parser: str
    parser_versao: str
    texto: str
    paginas: list[dict[str, int]]


def _chave_versao(versao: str) -> tuple[int, ...]:
    """ "2.111.0" → (2, 111, 0); robusta a sufixos não numéricos."""
    return tuple(int(parte) for parte in re.findall(r"\d+", versao))


def texto_vigente(conn: sa.Connection, document_id: int) -> TextoVigente | None:
    """Texto que a extração deve ler (None = documento ainda sem texto)."""
    linhas = conn.execute(
        sa.select(
            DocumentText.parser,
            DocumentText.parser_versao,
            DocumentText.texto,
            DocumentText.paginas,
        ).where(DocumentText.document_id == document_id)
    ).all()
    if not linhas:
        return None
    melhor = max(
        linhas,
        key=lambda linha: (linha.parser == PARSER_PREFERIDO, _chave_versao(linha.parser_versao)),
    )
    return TextoVigente(melhor.parser, melhor.parser_versao, melhor.texto, melhor.paginas)
