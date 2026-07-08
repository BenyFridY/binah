"""Tabela document_texts (§12.2) — Etapa 5: texto parseado por (documento, parser, versão).

Unicidade em (document_id, parser, parser_versao): reprocessamento com lib nova
convive com o texto antigo — nada é deletado (§18). `paginas` = offsets
[{pagina, inicio, fim}] p/ citação por página (§14); `metricas` = sinais da
heurística de roteamento gravados por documento (auditoria do corpus inteiro).

Revision ID: e7903c2bf483
Revises: a6380d6e2e8e
Create Date: 2026-07-08 21:39:46.928487+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e7903c2bf483"
down_revision: str | Sequence[str] | None = "a6380d6e2e8e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "document_texts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("parser", sa.String(), nullable=False),
        sa.Column("parser_versao", sa.String(), nullable=False),
        sa.Column("texto", sa.Text(), nullable=False),
        sa.Column("paginas", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metricas", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_document_texts_document_id_documents"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_texts")),
        sa.UniqueConstraint(
            "document_id",
            "parser",
            "parser_versao",
            name=op.f("uq_document_texts_document_id"),
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("document_texts")
