"""Universo (Etapa 1): companies, company_aliases e pipeline_runs — §12.2.

Revision ID: 0cd4ab3b61fa
Revises: cb102f2298af
Create Date: 2026-07-07 15:23:16.549722+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0cd4ab3b61fa"
down_revision: str | Sequence[str] | None = "cb102f2298af"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Cria as tabelas de identidade do universo e o registro de jobs."""
    op.create_table(
        "companies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("codigo_cvm", sa.Integer(), nullable=False),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("nome_pregao", sa.String(), nullable=False),
        sa.Column("setor", sa.String(), nullable=True),
        sa.Column("situacao", sa.String(), nullable=False),
        sa.Column("ri_url", sa.String(), nullable=True),
        sa.Column("ri_platform", sa.String(), nullable=True),
        sa.Column("youtube_channel", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_companies")),
        sa.UniqueConstraint("codigo_cvm", name=op.f("uq_companies_codigo_cvm")),
    )
    op.create_table(
        "pipeline_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job", sa.String(), nullable=False),
        sa.Column("iniciado", sa.DateTime(timezone=True), nullable=False),
        sa.Column("terminado", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("docs_processados", sa.Integer(), nullable=False),
        sa.Column("erros", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("custo_llm", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_runs")),
    )
    op.create_table(
        "company_aliases",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum("ticker", "razao_social", "cnpj_antigo", name="alias_tipo", native_enum=False),
            nullable=False,
        ),
        sa.Column("valor", sa.String(), nullable=False),
        sa.Column("vigente_de", sa.Date(), nullable=True),
        sa.Column("vigente_ate", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_company_aliases_company_id_companies")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_company_aliases")),
        sa.UniqueConstraint(
            "company_id", "tipo", "valor", name=op.f("uq_company_aliases_company_id")
        ),
    )


def downgrade() -> None:
    """Remove as tabelas do universo."""
    op.drop_table("company_aliases")
    op.drop_table("pipeline_runs")
    op.drop_table("companies")
