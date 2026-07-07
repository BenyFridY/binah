"""Tabela dlq genérica (§18: todo job tem DLQ) — Etapa 3.

Uma carta por (job, referencia); falha recorrente acumula `tentativas` via upsert,
sucesso posterior preenche `resolvido_em`. Primeiro usuário: download_pdfs.

Revision ID: 64bf7ec5b744
Revises: d2c67d16cbdf
Create Date: 2026-07-07 18:35:42.721982+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "64bf7ec5b744"
down_revision: str | Sequence[str] | None = "d2c67d16cbdf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "dlq",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job", sa.String(), nullable=False),
        sa.Column("referencia", sa.String(), nullable=False),
        sa.Column("erro", sa.String(), nullable=False),
        sa.Column("tentativas", sa.Integer(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolvido_em", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dlq")),
        sa.UniqueConstraint("job", "referencia", name=op.f("uq_dlq_job")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("dlq")
