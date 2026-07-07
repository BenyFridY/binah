"""Baseline vazia — prova a máquina de migração (Etapa 0); tabelas entram na Etapa 1.

Revision ID: cb102f2298af
Revises:
Create Date: 2026-07-07 14:42:12.837107+00:00

"""

from collections.abc import Sequence

revision: str = "cb102f2298af"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Nada a aplicar — baseline."""


def downgrade() -> None:
    """Nada a reverter — baseline."""
