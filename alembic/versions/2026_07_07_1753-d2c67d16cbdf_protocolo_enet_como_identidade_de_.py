"""protocolo_enet como identidade de documents — correção do §15.11.

O Protocolo_Entrega da CVM colide entre documentos distintos (centenas de casos/ano
em 2015-2025) e não existe antes de 2015. A identidade real de uma entrega é o
numProtocolo do link de download (zero colisões nos 24 anos publicados). A coluna
protocolo_enet é preenchida a partir do link já gravado; protocolo_cvm vira metadado
(sem unicidade, anulável).

Revision ID: d2c67d16cbdf
Revises: 07917cd5e827
Create Date: 2026-07-07 17:53:18.018654+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d2c67d16cbdf"
down_revision: str | Sequence[str] | None = "07917cd5e827"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Adiciona protocolo_enet (preenchido do link) e troca a unicidade da tabela."""
    op.add_column("documents", sa.Column("protocolo_enet", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE documents SET protocolo_enet = "
        r"(substring(link_download from 'numProtocolo=(\d+)'))::int"
    )
    op.alter_column("documents", "protocolo_enet", nullable=False)
    op.create_unique_constraint(
        op.f("uq_documents_protocolo_enet"), "documents", ["protocolo_enet"]
    )
    op.drop_constraint("uq_documents_protocolo_cvm", "documents", type_="unique")
    op.alter_column("documents", "protocolo_cvm", nullable=True)


def downgrade() -> None:
    """Volta a unicidade para protocolo_cvm e remove protocolo_enet."""
    op.alter_column("documents", "protocolo_cvm", nullable=False)
    op.create_unique_constraint(op.f("uq_documents_protocolo_cvm"), "documents", ["protocolo_cvm"])
    op.drop_constraint(op.f("uq_documents_protocolo_enet"), "documents", type_="unique")
    op.drop_column("documents", "protocolo_enet")
