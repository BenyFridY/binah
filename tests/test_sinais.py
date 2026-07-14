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


# ---------------------------------------------------------------- período


def _tone_scores_reais() -> list[dict[str, object]]:
    import json

    return json.loads((FIXTURES / "sinais_tone_scores.json").read_text(encoding="utf-8"))


def test_periodo_da_call_cobre_formatos_reais() -> None:
    """Os 4 formatos reais de trimestre no título (achado da Etapa 7: `1T25`,
    `1Q26`, `Q1 26`, `Q1 2026`) → (ano, trimestre); os 54 títulos reais do
    corpus parseiam TODOS; título sem trimestre → None (quarentena explícita,
    nunca chute)."""
    from signals.periodo import Periodo, periodo_da_call

    assert periodo_da_call("Apresentação de Resultados ● DIRECIONAL 1T21") == Periodo(2021, 1)
    assert periodo_da_call("GRUPO MATEUS - Q1 2026 EARNINGS CONFERENCE CALL (GMAT3)") == Periodo(
        2026, 1
    )
    assert periodo_da_call("WEG - 4Q25 Results Conference Call") == Periodo(2025, 4)
    assert periodo_da_call("Resultados Q3 24") == Periodo(2024, 3)
    assert periodo_da_call("Teleconferência anual da companhia") is None
    assert periodo_da_call(None) is None

    titulos = {str(t["titulo"]) for t in _tone_scores_reais()}
    parseados = {t: periodo_da_call(t) for t in titulos}
    assert len(titulos) == 54
    assert all(p is not None for p in parseados.values()), [
        t for t, p in parseados.items() if p is None
    ]
    anos = {p.ano for p in parseados.values() if p is not None}
    assert anos <= set(range(2020, 2027))

    # ordinal ordena a série (4T25 vem antes de 1T26)
    assert Periodo(2025, 4).ordinal < Periodo(2026, 1).ordinal
    assert Periodo(2025, 4).label == "2025T4"


def test_periodo_fallback_por_data_e_discrepancia_titulo_data() -> None:
    """Sem trimestre no título o fallback é a data; quando há os DOIS, a
    coerência é auditada: a call acontece 0-2 trimestres após o período do
    título (4T25 → call em fev/2026 é coerente); re-upload com anos de
    diferença (caso real Direcional 3T20 datado 2022) → discrepante."""
    from signals.periodo import Periodo, discrepancia_titulo_data, periodo_da_data

    assert periodo_da_data(date(2026, 2, 15)) == Periodo(2026, 1)
    assert periodo_da_data(date(2021, 12, 31)) == Periodo(2021, 4)

    assert not discrepancia_titulo_data(Periodo(2025, 4), date(2026, 2, 15))
    assert not discrepancia_titulo_data(Periodo(2026, 1), date(2026, 3, 1))
    assert not discrepancia_titulo_data(Periodo(2025, 4), None)
    assert discrepancia_titulo_data(Periodo(2020, 3), date(2022, 5, 10))
    assert discrepancia_titulo_data(Periodo(2026, 1), date(2025, 1, 1))  # data ANTES do período


# ---------------------------------------------------------------- identidade


def test_identidade_seed_mapeia_variantes_reais() -> None:
    """O seed curado resolve o caso-bandeira que string matching não resolve
    (revisão adversarial): as 5 variantes reais do CEO da Direcional viram UM
    canônico com cargo; Paulo↔Paim continuam pessoas distintas."""
    from signals.identidade import canonicalizar, carregar_seed_speakers

    versao, seed = carregar_seed_speakers()
    assert versao == "v1"

    nomes_direcional = [
        "Ricardo", "Ricardo Ribeiro", "Ricardo Gontijo", "Ricardo Gontígio",
        "Ricardo Ribeiro Valadares", "Henrique Paim", "Paim", "Paulo", "Paulo Souza",
    ]
    ids = canonicalizar(nomes_direcional, seed[21350])
    ricardos = {n for n in nomes_direcional if n.startswith("Ricardo")}
    assert {ids[n].canonico for n in ricardos} == {"Ricardo Ribeiro Valadares Gontijo"}
    assert ids["Ricardo"].cargo == "CEO"
    assert ids["Ricardo"].origem == "seed"
    assert ids["Paim"].canonico == "Henrique Paim"
    assert ids["Paulo"].canonico == "Paulo Souza"
    assert ids["Paulo"].canonico != ids["Paim"].canonico

    # os 2 Andrés da WEG são pessoas DIFERENTES — o seed preserva
    ids_weg = canonicalizar(
        ["André Luiz Rodrigues", "André Menegheti Salgueiro", "André Meneghet Salgueiro"],
        seed[5410],
    )
    assert ids_weg["André Luiz Rodrigues"].canonico == "André Luiz Rodrigues"
    assert ids_weg["André Menegheti Salgueiro"].canonico == "André Menegueti Salgueiro"
    assert ids_weg["André Meneghet Salgueiro"].canonico == "André Menegueti Salgueiro"


def test_identidade_fallback_e_conservador() -> None:
    """Sem seed, o fallback só mescla o que é seguro: subset de tokens com
    token exato compartilhado; fuzzy NUNCA em token único nem em flip de
    gênero (Fernanda↔Fernando — armadilha apontada na revisão adversarial);
    ambiguidade não mescla; SPEAKER_XX e desconhecidos ficam não-mapeados."""
    from signals.identidade import canonicalizar

    # typo de ASR real: mescla via token exato compartilhado ("ricardo")
    ids = canonicalizar(["Ricardo Gontijo", "Ricardo Gontígio"], {})
    assert ids["Ricardo Gontijo"].canonico == ids["Ricardo Gontígio"].canonico
    assert ids["Ricardo Gontijo"].origem == "fallback"

    # subset exato ("Paim" cabe só em "Henrique Paim")
    ids = canonicalizar(["Paim", "Henrique Paim"], {})
    assert ids["Paim"].canonico == "Henrique Paim"

    # flip de gênero NÃO mescla, mesmo com sobrenome exato compartilhado
    ids = canonicalizar(["Fernanda Lima", "Fernando Lima"], {})
    assert ids["Fernanda Lima"].canonico != ids["Fernando Lima"].canonico

    # token único nunca é fuzzy
    ids = canonicalizar(["Fernanda", "Fernando"], {})
    assert ids["Fernanda"].canonico != ids["Fernando"].canonico

    # ambíguo ("André" caberia em dois) não mescla com ninguém
    ids = canonicalizar(["André", "André Luiz Rodrigues", "André Menegheti Salgueiro"], {})
    assert ids["André"].canonico == "André"
    assert ids["André Luiz Rodrigues"].canonico != ids["André Menegheti Salgueiro"].canonico

    # rótulo de diarização e desconhecido: não-mapeados, listáveis p/ curadoria
    ids = canonicalizar(["SPEAKER_01", "Charles Marr"], {})
    assert ids["SPEAKER_01"].origem == "nao_mapeado"
    assert ids["Charles Marr"].origem == "nao_mapeado"


def test_identidade_seed_real_cobre_os_120_scores() -> None:
    """Cobertura medida no corpus inteiro: com o seed v1, os únicos speakers
    não-mapeados dos 120 tone_scores são os rótulos SPEAKER_XX das 2 calls
    degradadas (Iguatemi 4T24 EN e Vale)."""
    from collections import defaultdict

    from signals.identidade import canonicalizar, carregar_seed_speakers

    _, seed = carregar_seed_speakers()
    codigo_por_empresa = {
        "DIRECIONAL": 21350, "IGUATEMI S.A": 8672, "GRUPO MATEUS": 25186,
        "VALE": 4170, "WEG": 5410,
    }
    por_empresa: dict[str, set[str]] = defaultdict(set)
    for t in _tone_scores_reais():
        por_empresa[str(t["empresa"])].add(str(t["speaker"]))

    nao_mapeados: set[str] = set()
    canonicos: dict[str, set[str]] = {}
    for empresa, speakers in por_empresa.items():
        ids = canonicalizar(sorted(speakers), seed[codigo_por_empresa[empresa]])
        nao_mapeados |= {n for n, i in ids.items() if i.origem == "nao_mapeado"}
        canonicos[empresa] = {i.canonico for i in ids.values()}

    assert nao_mapeados == {"SPEAKER_01"}
    assert canonicos["DIRECIONAL"] == {
        "Ricardo Ribeiro Valadares Gontijo", "Henrique Paim", "Paulo Souza", "André Damião",
    }
    assert canonicos["IGUATEMI S.A"] == {
        "Cristina Betts", "Ciro Neto", "Guido Oliveira", "SPEAKER_01",
    }
    assert canonicos["WEG"] == {"André Luiz Rodrigues", "André Menegueti Salgueiro"}
    assert canonicos["GRUPO MATEUS"] == {
        "Ilson Mateus", "Jesuíno Martins", "Túlio Queiroz", "Sandra Oliveira",
    }
