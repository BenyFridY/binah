"""Documents (Etapa 2): metadados IPE — §12.2.

Revision ID: 07917cd5e827
Revises: 0cd4ab3b61fa
Create Date: 2026-07-07 17:02:36.931192+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "07917cd5e827"
down_revision: str | Sequence[str] | None = "0cd4ab3b61fa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Cria a tabela de documentos descobertos nos metadados do IPE."""
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("protocolo_cvm", sa.String(), nullable=False),
        sa.Column("categoria", sa.String(), nullable=False),
        sa.Column("tipo", sa.String(), nullable=True),
        sa.Column("especie", sa.String(), nullable=True),
        sa.Column("assunto", sa.String(), nullable=True),
        sa.Column("data_referencia", sa.Date(), nullable=True),
        sa.Column("data_entrega", sa.DateTime(timezone=True), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("link_download", sa.String(), nullable=False),
        sa.Column("raw_path", sa.String(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "descoberto",
                "baixado",
                "parseado",
                "extraido",
                "falha",
                name="document_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("substituido_por_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_documents_company_id_companies")
        ),
        sa.ForeignKeyConstraint(
            ["substituido_por_id"],
            ["documents.id"],
            name=op.f("fk_documents_substituido_por_id_documents"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("protocolo_cvm", name=op.f("uq_documents_protocolo_cvm")),
    )
    op.create_index(
        "ix_documents_company_id_data_entrega",
        "documents",
        ["company_id", "data_entrega"],
        unique=False,
    )


def downgrade() -> None:
    """Remove a tabela de documentos."""
    op.drop_index("ix_documents_company_id_data_entrega", table_name="documents")
    op.drop_table("documents")
