"""guarda de enums de controle etapas 1-8 core-sec-1

Revision ID: 509dcdfb6c61
Revises: de6cf32919b0
Create Date: 2026-07-20 15:39:04.441445+00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "509dcdfb6c61"
down_revision: str | Sequence[str] | None = "de6cf32919b0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# core-sec-1: as colunas de controle das Etapas 1-8 nasceram sem CHECK (a Etapa
# 9+ já tem). (tabela, nome_do_enum, coluna, valores do §13) — o nome do CHECK
# segue a convenção ck_<tabela>_<nome_do_enum>.
_CHECKS: list[tuple[str, str, str, tuple[str, ...]]] = [
    ("company_aliases", "alias_tipo", "tipo", ("ticker", "razao_social", "cnpj_antigo")),
    (
        "documents",
        "document_status",
        "status",
        ("descoberto", "baixado", "parseado", "extraido", "falha"),
    ),
    ("financials", "financial_doc_type", "doc_type", ("ITR", "DFP")),
    ("media_assets", "media_asset_tipo", "tipo", ("call_audio", "call_video", "webcast")),
    ("media_assets", "media_asset_fonte", "fonte", ("youtube", "ri", "podcast", "quartr")),
    (
        "media_assets",
        "media_asset_status",
        "status",
        ("descoberto", "baixado", "transcrito", "falha"),
    ),
    ("transcripts", "transcript_origem", "origem", ("propria", "mz", "ri", "ipe")),
    (
        "tone_scores",
        "tone_score_event_type",
        "event_type",
        ("tri", "anual", "extraordinaria"),
    ),
]


def _condicao(coluna: str, valores: tuple[str, ...]) -> str:
    return f"{coluna} IN ({', '.join(repr(v) for v in valores)})"


def upgrade() -> None:
    """Upgrade schema."""
    # criar o CHECK VALIDA as linhas existentes: se houver valor fora do §13, a
    # migração FALHA aqui (pré-check loud) em vez de mascarar dado corrompido.
    for tabela, enum, coluna, valores in _CHECKS:
        op.create_check_constraint(op.f(f"ck_{tabela}_{enum}"), tabela, _condicao(coluna, valores))


def downgrade() -> None:
    """Downgrade schema."""
    for tabela, enum, _coluna, _valores in _CHECKS:
        op.drop_constraint(op.f(f"ck_{tabela}_{enum}"), tabela, type_="check")
