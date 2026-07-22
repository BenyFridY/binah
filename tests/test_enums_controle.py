"""core-sec-1 — as colunas de controle (status/tipo/origem/fonte/event_type) das
Etapas 1-8 ganham CHECK no banco + validate_strings no ORM, fechando a assimetria
com a Etapa 9+ (que já tinha as duas guardas). String fora do domínio estacionava
a linha invisível no pipeline — nada silencioso (§18)."""

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.integration

# CHECK esperado por tabela (convenção ck_<tabela>_<nome_do_enum>)
_CHECKS: dict[str, list[str]] = {
    "company_aliases": ["ck_company_aliases_alias_tipo"],
    "documents": ["ck_documents_document_status"],
    "financials": ["ck_financials_financial_doc_type"],
    "media_assets": [
        "ck_media_assets_media_asset_tipo",
        "ck_media_assets_media_asset_fonte",
        "ck_media_assets_media_asset_status",
    ],
    "transcripts": ["ck_transcripts_transcript_origem"],
    "tone_scores": ["ck_tone_scores_tone_score_event_type"],
}


def test_enums_de_controle_etapas_1_8_tem_check_no_banco(banco: sa.Engine) -> None:
    insp = sa.inspect(banco)
    for tabela, esperados in _CHECKS.items():
        nomes = {c["name"] for c in insp.get_check_constraints(tabela) if c["name"] is not None}
        for ck in esperados:
            assert ck in nomes, f"{ck} ausente em {tabela}: {sorted(nomes)}"


def test_valor_fora_do_dominio_barrado_por_sql_cru(banco: sa.Engine) -> None:
    # SQL cru (pula o ORM) -> o CHECK do banco barra a string fora do §13
    with (
        pytest.raises(sa.exc.IntegrityError, match="alias_tipo"),
        banco.begin() as conn,
    ):
        conn.execute(
            sa.text(
                "INSERT INTO company_aliases (company_id, tipo, valor) "
                "VALUES (1, 'ticker ', 'PETR4')"  # 'ticker ' com espaço = fora do domínio
            )
        )
