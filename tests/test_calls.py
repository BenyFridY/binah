"""Etapa 7 — áudio e transcrição de calls: migração, curadoria, descoberta,
download e importação de transcrições.

Fixtures = dado REAL gravado na Fase 0 de 2026-07-12 (yt-dlp --flat-playlist de
canais reais, metadados reais de vídeo, output real do WhisperX num clipe real
de call da Direcional). Nada de dado sintético que "parece" YouTube.
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.integration


@pytest.mark.integration
def test_migracao_cria_media_assets_transcripts_e_transcript_id(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    tabelas = inspector.get_table_names()
    assert "media_assets" in tabelas
    assert "transcripts" in tabelas

    colunas_media = {c["name"] for c in inspector.get_columns("media_assets")}
    assert {
        "company_id",
        "event_date",
        "tipo",
        "fonte",
        "url_origem",
        "raw_path",
        "sha256",
        "duracao_seg",
        "idioma",
        "status",
        "criado_em",
    } <= colunas_media
    unicas_media = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("media_assets")
    }
    # identidade natural do asset é a URL de origem — re-descobrir nunca duplica
    assert ("url_origem",) in unicas_media

    colunas_transcript = {c["name"] for c in inspector.get_columns("transcripts")}
    assert {
        "media_asset_id",
        "document_id",
        "origem",
        "modelo_transcricao",
        "versao_pipeline",
        "texto",
        "segments",
        "diarizado",
        "fonte_degradada",
        "criado_em",
    } <= colunas_transcript
    fks_transcript = {fk["referred_table"] for fk in inspector.get_foreign_keys("transcripts")}
    assert fks_transcript == {"media_assets", "documents"}
    unicas_transcript = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("transcripts")
    }
    # re-transcrever com modelo novo CONVIVE com a linha antiga (§7.4 — nada é deletado)
    assert ("media_asset_id", "versao_pipeline") in unicas_transcript

    # dívida declarada da Etapa 6: extração pode apontar para transcript OU documento
    colunas_extraction = {c["name"] for c in inspector.get_columns("extractions")}
    assert "transcript_id" in colunas_extraction


@pytest.mark.integration
def test_transcript_exige_exatamente_uma_origem(banco: sa.Engine) -> None:
    """CHECK exatamente-um-de (media_asset_id, document_id): transcrição órfã ou
    dupla-origem é bug de pipeline e o banco recusa na borda."""
    with banco.begin() as conn, pytest.raises(sa.exc.IntegrityError):
        conn.execute(
            sa.text(
                "INSERT INTO transcripts (origem, modelo_transcricao, versao_pipeline,"
                " texto, segments, diarizado, fonte_degradada, criado_em)"
                " VALUES ('propria', 'large-v3', 'wx-v1', 'x', '[]'::jsonb,"
                " false, false, now())"
            )
        )
