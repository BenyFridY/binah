"""Etapa 9.1 — sinais longitudinais: migração, identidade, período, tom e promessas.

Fixtures 100% reais (dump do banco de produção em tests/fixtures/sinais_*.json):
120 tone_scores, 247 guidances e participantes das 54 calls das 5 empresas-teste.
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

FIXTURES = Path(__file__).parent / "fixtures"

# ---------------------------------------------------------------- migração


def _evento_de_call(sessao: Session, url: str) -> int:
    """Cria media_asset + transcript mínimos e devolve o transcript_id."""
    from core.models import MediaAsset, Transcript

    asset = MediaAsset(
        company_id=1,
        event_date=date(2026, 3, 11),
        tipo="call_video",
        fonte="youtube",
        url_origem=url,
        status="transcrito",
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(asset)
    sessao.flush()
    transcript = Transcript(
        media_asset_id=asset.id,
        origem="propria",
        modelo_transcricao="large-v3",
        versao_pipeline=f"wx-v1/large-v3/{url[-12:]}",
        texto="Boa tarde a todos.",
        segments=[{"inicio": 0.0, "fim": 1.0, "texto": "Boa tarde a todos."}],
        diarizado=True,
        fonte_degradada=False,
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(transcript)
    sessao.flush()
    return transcript.id


@pytest.mark.integration
def test_migracao_cria_tabelas_de_sinais(banco: sa.Engine) -> None:
    """As 6 tabelas da Etapa 9.1 com chaves de recompute idempotente,
    soft-supersede (vigente/superseded_em — nada é deletado) e enums fechados
    (§13.1/§13.3). Desvios registrados: origem document|transcript com CHECK
    (padrão extractions); tone_drifts/speaker_aliases não estão no §12.2
    literal (precedente financials_derived)."""
    inspector = sa.inspect(banco)

    colunas = {
        t: {c["name"] for c in inspector.get_columns(t)} for t in inspector.get_table_names()
    }

    assert {
        "company_id", "alias", "canonico", "cargo", "versao_seed", "criado_em",
    } <= colunas["speaker_aliases"]

    assert {
        "company_id", "tipo", "data", "periodo", "descricao", "referencia",
        "fonte_document_id", "fonte_transcript_id", "detalhe", "status",
        "vigente", "superseded_em", "versao_pipeline", "criado_em",
    } <= colunas["corporate_events"]

    assert {
        "company_id", "tipo", "severidade", "doc_origem_id", "transcript_origem_id",
        "trecho", "pagina", "timestamp_inicio_seg", "referencia", "ativa",
        "periodo_abertura", "periodo_resolucao", "data_abertura", "data_resolucao",
        "vigente", "superseded_em", "versao_pipeline", "criado_em",
    } <= colunas["red_flags"]

    assert {
        "company_id", "metrica", "texto_original", "prazo_declarado",
        "doc_origem_id", "transcript_origem_id", "trecho", "pagina",
        "timestamp_inicio_seg", "periodo_origem", "vigente", "superseded_em",
        "versao_pipeline", "criado_em",
    } <= colunas["promises"]

    assert {
        "promise_id", "periodo", "status", "evidencia_doc_id",
        "evidencia_transcript_id", "valor", "detalhe", "vigente",
        "superseded_em", "versao_pipeline", "criado_em",
    } <= colunas["promise_status"]

    assert {
        "company_id", "transcript_id", "speaker", "cargo", "dimensao", "periodo",
        "event_type", "nota", "media_baseline", "sigma", "n_baseline",
        "tier_baseline", "baseline_transcript_ids", "z", "threshold", "drift",
        "confirmado", "prev_transcript_id", "ponto_incerto", "ponto_degradado",
        "dedup_speakers", "vigente", "superseded_em", "versao_pipeline", "criado_em",
    } <= colunas["tone_drifts"]

    uniques = {
        t: [tuple(u["column_names"]) for u in inspector.get_unique_constraints(t)]
        for t in ("speaker_aliases", "corporate_events", "red_flags", "promises",
                  "promise_status", "tone_drifts")
    }
    assert ("company_id", "alias", "versao_seed") in uniques["speaker_aliases"]
    assert ("company_id", "tipo", "referencia", "versao_pipeline") in uniques["corporate_events"]
    assert ("company_id", "tipo", "referencia", "versao_pipeline") in uniques["red_flags"]
    assert ("company_id", "metrica", "versao_pipeline") in uniques["promises"]
    assert ("promise_id", "periodo") in uniques["promise_status"]
    assert ("transcript_id", "speaker", "dimensao", "versao_pipeline") in uniques["tone_drifts"]


@pytest.mark.integration
def test_red_flag_exige_exatamente_uma_origem_e_taxonomia_fechada(banco: sa.Engine) -> None:
    """§13.1 é enum fechado no banco; origem = exatamente-um-de (doc, transcript)."""
    from core.models import RedFlag

    def _flag(**kwargs: object) -> RedFlag:
        base: dict[str, object] = {
            "company_id": 1,
            "tipo": "promessa_abandonada",
            "severidade": "alta",
            "trecho": "guidance de VSO de 42%",
            "referencia": "vso",
            "ativa": True,
            "periodo_abertura": "2025T1",
            "vigente": True,
            "versao_pipeline": "sinais-v1+call-v1/claude-sonnet-5",
            "criado_em": datetime.now(tz=UTC),
        }
        base.update(kwargs)
        return RedFlag(**base)

    with Session(banco) as sessao, sessao.begin():
        tid = _evento_de_call(sessao, "https://youtu.be/sinais-flag-ok")
        sessao.add(_flag(transcript_origem_id=tid))

    # sem origem nenhuma -> CHECK uma_origem barra
    with (
        pytest.raises(sa.exc.IntegrityError, match="uma_origem"),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(_flag(referencia="outra"))

    # tipo fora da taxonomia §13.1 -> barrado nas DUAS camadas:
    # (a) ORM valida a string antes do banco (validate_strings=True)
    with (
        pytest.raises(sa.exc.StatementError),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        tid = _evento_de_call(sessao, "https://youtu.be/sinais-flag-tipo")
        sessao.add(_flag(tipo="tipo_inventado", transcript_origem_id=tid, referencia="x"))

    # (b) SQL cru (pula o ORM) -> CHECK do banco barra
    with Session(banco) as sessao, sessao.begin():
        tid = _evento_de_call(sessao, "https://youtu.be/sinais-flag-cru")
    with pytest.raises(sa.exc.IntegrityError, match="red_flag_tipo"), banco.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO red_flags (company_id, tipo, severidade,"
                " transcript_origem_id, referencia, ativa, periodo_abertura,"
                " vigente, versao_pipeline, criado_em) VALUES"
                " (1, 'tipo_inventado', 'alta', :tid, 'x', true, '2025T1',"
                " true, 'sinais-v1', now())"
            ),
            {"tid": tid},
        )


@pytest.mark.integration
def test_promise_status_enum_fechado_e_recompute_nao_duplica(banco: sa.Engine) -> None:
    """§13.3: 4 status válidos; unique (promise_id, periodo) segura o recompute."""
    from core.models import Promise, PromiseStatus

    def _status(promise_id: int, **kwargs: object) -> PromiseStatus:
        base: dict[str, object] = {
            "promise_id": promise_id,
            "periodo": "2025T1",
            "status": "pendente",
            "vigente": True,
            "versao_pipeline": "sinais-v1+call-v1/claude-sonnet-5",
            "criado_em": datetime.now(tz=UTC),
        }
        base.update(kwargs)
        return PromiseStatus(**base)

    with Session(banco) as sessao, sessao.begin():
        tid = _evento_de_call(sessao, "https://youtu.be/sinais-promessa")
        promessa = Promise(
            company_id=1,
            metrica="vso",
            texto_original="VSO acima de 40% ao longo do ano",
            transcript_origem_id=tid,
            trecho="VSO acima de 40% ao longo do ano",
            timestamp_inicio_seg=123.4,
            periodo_origem="2024T3",
            vigente=True,
            versao_pipeline="sinais-v1+call-v1/claude-sonnet-5",
            criado_em=datetime.now(tz=UTC),
        )
        sessao.add(promessa)
        sessao.flush()
        promise_id = promessa.id
        sessao.add(_status(promise_id))

    with (
        pytest.raises(sa.exc.StatementError),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(_status(promise_id, status="quase_cumprida"))

    # SQL cru (pula o ORM) -> CHECK do banco barra o status fora do §13.3
    with pytest.raises(sa.exc.IntegrityError, match="promise_status"), banco.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO promise_status (promise_id, periodo, status, vigente,"
                " versao_pipeline, criado_em) VALUES"
                " (:pid, '2099T1', 'quase_cumprida', true, 'sinais-v1', now())"
            ),
            {"pid": promise_id},
        )

    with (
        pytest.raises(sa.exc.IntegrityError),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(_status(promise_id))  # mesmo (promise_id, periodo)
