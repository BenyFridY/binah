"""Etapa 9.1 — sinais longitudinais: migração, identidade, período, tom e promessas.

Fixtures 100% reais (dump do banco de produção em tests/fixtures/sinais_*.json):
120 tone_scores, 247 guidances e participantes das 54 calls das 5 empresas-teste.
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from signals.periodo import Periodo
from signals.promessas import EventoCall, GuidanceObservada
from signals.tom import PontoTom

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
        "company_id",
        "alias",
        "canonico",
        "cargo",
        "versao_seed",
        "criado_em",
    } <= colunas["speaker_aliases"]

    assert {
        "company_id",
        "tipo",
        "data",
        "periodo",
        "descricao",
        "referencia",
        "fonte_document_id",
        "fonte_transcript_id",
        "detalhe",
        "status",
        "vigente",
        "superseded_em",
        "versao_pipeline",
        "criado_em",
    } <= colunas["corporate_events"]

    assert {
        "company_id",
        "tipo",
        "severidade",
        "doc_origem_id",
        "transcript_origem_id",
        "trecho",
        "pagina",
        "timestamp_inicio_seg",
        "referencia",
        "ativa",
        "periodo_abertura",
        "periodo_resolucao",
        "data_abertura",
        "data_resolucao",
        "vigente",
        "superseded_em",
        "versao_pipeline",
        "criado_em",
    } <= colunas["red_flags"]

    assert {
        "company_id",
        "metrica",
        "texto_original",
        "prazo_declarado",
        "doc_origem_id",
        "transcript_origem_id",
        "trecho",
        "pagina",
        "timestamp_inicio_seg",
        "periodo_origem",
        "vigente",
        "superseded_em",
        "versao_pipeline",
        "criado_em",
    } <= colunas["promises"]

    assert {
        "promise_id",
        "periodo",
        "status",
        "evidencia_doc_id",
        "evidencia_transcript_id",
        "valor",
        "detalhe",
        "vigente",
        "superseded_em",
        "versao_pipeline",
        "criado_em",
    } <= colunas["promise_status"]

    assert {
        "company_id",
        "transcript_id",
        "speaker",
        "cargo",
        "dimensao",
        "periodo",
        "event_type",
        "nota",
        "media_baseline",
        "sigma",
        "n_baseline",
        "tier_baseline",
        "baseline_transcript_ids",
        "z",
        "threshold",
        "drift",
        "confirmado",
        "prev_transcript_id",
        "ponto_incerto",
        "ponto_degradado",
        "dedup_speakers",
        "vigente",
        "superseded_em",
        "versao_pipeline",
        "criado_em",
    } <= colunas["tone_drifts"]

    uniques = {
        t: [tuple(u["column_names"]) for u in inspector.get_unique_constraints(t)]
        for t in (
            "speaker_aliases",
            "corporate_events",
            "red_flags",
            "promises",
            "promise_status",
            "tone_drifts",
        )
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
    from typing import cast

    return cast(
        "list[dict[str, object]]",
        json.loads((FIXTURES / "sinais_tone_scores.json").read_text(encoding="utf-8")),
    )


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
    assert versao.startswith("v")

    nomes_direcional = [
        "Ricardo",
        "Ricardo Ribeiro",
        "Ricardo Gontijo",
        "Ricardo Gontígio",
        "Ricardo Ribeiro Valadares",
        "Henrique Paim",
        "Paim",
        "Paulo",
        "Paulo Souza",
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
        "DIRECIONAL": 21350,
        "IGUATEMI S.A": 8672,
        "GRUPO MATEUS": 25186,
        "VALE": 4170,
        "WEG": 5410,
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
        "Ricardo Ribeiro Valadares Gontijo",
        "Henrique Paim",
        "Paulo Souza",
        "André Damião",
    }
    assert canonicos["IGUATEMI S.A"] == {
        "Cristina Betts",
        "Ciro Neto",
        "Guido Oliveira",
        "SPEAKER_01",
    }
    assert canonicos["WEG"] == {"André Luiz Rodrigues", "André Menegueti Salgueiro"}
    assert canonicos["GRUPO MATEUS"] == {
        "Ilson Mateus",
        "Jesuíno Martins",
        "Túlio Queiroz",
        "Sandra Oliveira",
    }


# ------------------------------------------------------------- tom: séries


_CODIGO_POR_EMPRESA = {
    "DIRECIONAL": 21350,
    "IGUATEMI S.A": 8672,
    "GRUPO MATEUS": 25186,
    "VALE": 4170,
    "WEG": 5410,
}


def _p(
    transcript_id: int,
    periodo: tuple[int, int],
    confianca: int = 4,
    *,
    speaker: str = "Ana Prado",
    event_type: str = "tri",
    incerto: bool = False,
    degradado: bool = False,
    notas_extra: dict[str, int] | None = None,
    idioma: str | None = None,
) -> PontoTom:
    from signals.periodo import Periodo

    notas = {"confianca": confianca, "hedging": 2, "evasao": 2, "especificidade": 4}
    if notas_extra:
        notas.update(notas_extra)
    return PontoTom(
        transcript_id=transcript_id,
        periodo=Periodo(*periodo),
        event_type=event_type,
        speaker=speaker,
        cargo=None,
        notas=notas,
        incerto=incerto,
        degradado=degradado,
        idioma=idioma,
    )


def _trimestres(inicio: tuple[int, int], n: int) -> list[tuple[int, int]]:
    """n trimestres consecutivos a partir de (ano, tri)."""
    ano, tri = inicio
    saida = []
    for _ in range(n):
        saida.append((ano, tri))
        tri += 1
        if tri == 5:
            ano, tri = ano + 1, 1
    return saida


def _pontos_reais(empresa: str) -> list[PontoTom]:
    """Cola real: fixture de tone_scores + seed + período — o mesmo caminho do job."""
    from signals.identidade import canonicalizar, carregar_seed_speakers
    from signals.periodo import periodo_da_call

    _, seed = carregar_seed_speakers()
    linhas = [t for t in _tone_scores_reais() if t["empresa"] == empresa]
    ids = canonicalizar(
        sorted({str(t["speaker"]) for t in linhas}), seed[_CODIGO_POR_EMPRESA[empresa]]
    )
    pontos = []
    for t in linhas:
        identidade = ids[str(t["speaker"])]
        p = periodo_da_call(str(t["titulo"]))
        assert p is not None
        pontos.append(
            PontoTom(
                transcript_id=int(str(t["transcript_id"])),
                periodo=p,
                event_type=str(t["event_type"]),
                speaker=identidade.canonico,
                cargo=identidade.cargo,
                notas={
                    "confianca": int(str(t["dim_confianca"])),
                    "hedging": int(str(t["dim_hedging"])),
                    "evasao": int(str(t["dim_evasao"])),
                    "especificidade": int(str(t["dim_especificidade"])),
                },
                incerto=bool(t["incerto"]),
                degradado=bool(t["fonte_degradada"]),
                idioma=idioma if isinstance(idioma := t.get("idioma"), str) else None,
            )
        )
    return pontos


def test_dedup_dois_speakers_no_mesmo_evento_e_um_ponto_por_periodo() -> None:
    """Diarização instável pode mapear 2 speakers crus ao MESMO canônico na
    mesma call (média por dimensão, flag de auditoria); e a MESMA call
    capturada 2x (caso real Iguatemi: YouTube + RI no mesmo período) vira UM
    ponto na série — preferindo o não-degradado, depois o menor transcript_id."""
    from signals.tom import preparar_pontos

    # mesmo transcript, mesmo canônico, notas diferentes -> média (meio sobe)
    duplicados = [
        _p(10, (2025, 1), confianca=4, notas_extra={"hedging": 2}),
        _p(10, (2025, 1), confianca=5, notas_extra={"hedging": 3}),
    ]
    (ponto,) = preparar_pontos(duplicados)
    assert ponto.notas["confianca"] == 5  # média 4,5 arredonda para cima
    assert ponto.notas["hedging"] == 3  # média 2,5 idem
    assert ponto.dedup_speakers is True

    # mesma call 2x no período -> não-degradado > PT > menor id (§4.4.4:
    # a fonte do tom não muda silenciosamente — caso real Iguatemi 1T26,
    # captura EN t145 vs áudio PT do RI t234)
    dois_transcripts = [
        _p(20, (2025, 2), confianca=4, degradado=True),
        _p(21, (2025, 2), confianca=5),
        _p(30, (2025, 3), confianca=4),
        _p(31, (2025, 3), confianca=5),
        _p(40, (2025, 4), confianca=4, idioma="en"),
        _p(41, (2025, 4), confianca=5, idioma="pt"),
    ]
    preparados = preparar_pontos(dois_transcripts)
    assert [(p.transcript_id, p.periodo.label) for p in preparados] == [
        (21, "2025T2"),
        (30, "2025T3"),
        (41, "2025T4"),
    ]


def test_evento_extraordinario_nao_colapsa_na_call_trimestral() -> None:
    """sig-tom-2: dois event_types no mesmo trimestre/speaker NÃO colapsam — um
    evento extraordinário no mesmo trimestre da call trimestral é preservado como
    ponto próprio (antes o dedup por (speaker, período) engolia um)."""
    from signals.tom import preparar_pontos

    pontos = [
        _p(50, (2025, 2), confianca=4, event_type="tri"),
        _p(51, (2025, 2), confianca=2, event_type="extraordinaria"),
    ]
    preparados = preparar_pontos(pontos)
    assert {p.transcript_id for p in preparados} == {50, 51}  # ambos sobrevivem
    assert {p.event_type for p in preparados} == {"tri", "extraordinaria"}


def test_baseline_janela_movel_e_preferencia_por_event_type() -> None:
    """§7.3 sazonalidade: baseline prefere o mesmo event_type quando há n>=4;
    janela móvel K=8 (o tom da era COVID não pesa para sempre); menos de 4
    pontos = baseline em formação — sem drift, estado explícito."""
    from signals.tom import avaliar_tom_da_empresa

    # 8 tri + 2 anual anteriores; ponto corrente tri -> baseline só dos tri
    periodos = _trimestres((2022, 1), 11)
    pontos = [
        _p(i, per, confianca=4, event_type=("anual" if per[1] == 4 else "tri"))
        for i, per in enumerate(periodos, start=1)
    ]
    vereditos = avaliar_tom_da_empresa(pontos)
    ultimo = next(v for v in vereditos if v.transcript_id == 11 and v.dimensao == "confianca")
    assert ultimo.tier_baseline == "mesmo_tipo"
    assert ultimo.n_baseline == 8
    ids_tri = [i for i, per in enumerate(periodos[:-1], start=1) if per[1] != 4]
    assert list(ultimo.baseline_transcript_ids) == ids_tri[-8:]

    # ponto corrente anual com só 2 anuais anteriores -> cai para "todos"
    pontos_anual = [*pontos, _p(12, (2024, 4), confianca=4, event_type="anual")]
    vereditos = avaliar_tom_da_empresa(pontos_anual)
    ultimo = next(v for v in vereditos if v.transcript_id == 12 and v.dimensao == "confianca")
    assert ultimo.tier_baseline == "todos"
    assert ultimo.n_baseline == 8  # janela K=8 dos 11 anteriores
    assert list(ultimo.baseline_transcript_ids) == [4, 5, 6, 7, 8, 9, 10, 11]

    # série curta: 3 anteriores -> em formação, sem veredito de drift
    curta = [_p(i, per, speaker="Bia Reis") for i, per in enumerate(_trimestres((2025, 1), 4), 91)]
    vereditos = avaliar_tom_da_empresa(curta)
    ultimo = next(v for v in vereditos if v.transcript_id == 94 and v.dimensao == "confianca")
    assert ultimo.tier_baseline == "em_formacao"
    assert ultimo.z is None
    assert ultimo.drift is False


def test_sigma_piso_e_componente_pooled() -> None:
    """Série constante (5,5,5,5) tem sigma amostral 0 — o piso 0,5 impede drift
    infinito; com n<8 o sigma mistura a variância pooled da empresa na mesma
    dimensão (w = n/(n+4)) — n pequeno não finge precisão."""
    import math

    from signals.tom import avaliar_tom_da_empresa

    # piso: 6 pontos constantes + queda de 1 -> z = 1/0,5 = 2
    pontos = [_p(i, per, confianca=4) for i, per in enumerate(_trimestres((2022, 1), 6), 1)]
    pontos.append(_p(7, (2023, 3), confianca=3))
    ultimo = next(
        v
        for v in avaliar_tom_da_empresa(pontos)
        if v.transcript_id == 7 and v.dimensao == "confianca"
    )
    assert ultimo.sigma == pytest.approx(0.5)
    assert ultimo.z == pytest.approx(2.0)
    assert ultimo.drift is True

    # pool: speaker constante (s²=0, n=4) + colega volátil -> sigma sobe
    ana = [_p(i, per, confianca=4) for i, per in enumerate(_trimestres((2022, 1), 4), 1)]
    ana.append(_p(5, (2023, 1), confianca=3))
    bruno = [
        _p(10 + i, per, confianca=nota, speaker="Bruno Sá")
        for i, (per, nota) in enumerate(
            zip(_trimestres((2022, 1), 5), [5, 3, 5, 3, 5], strict=True)
        )
    ]
    ultimo = next(
        v
        for v in avaliar_tom_da_empresa(ana + bruno)
        if v.transcript_id == 5 and v.dimensao == "confianca"
    )
    # pool POINT-IN-TIME (sig-tom-1): no ponto de Ana em 2023T1 o pool cruza só
    # períodos ANTERIORES — var([4,4,4,4])=0 (3 gl) e var([5,3,5,3])=1,333 (3 gl,
    # o 5º ponto de Bruno é do MESMO trimestre, não entra) -> pool 0,667.
    # w = 4/8 -> sigma = sqrt(0,5*0 + 0,5*0,667) = sqrt(1/3) ≈ 0,5774 (> piso)
    assert ultimo.sigma == pytest.approx(math.sqrt(1 / 3), abs=1e-6)
    assert ultimo.z == pytest.approx(math.sqrt(3), abs=1e-4)


def test_veredito_historico_reproduzivel_ao_anexar_calls_futuras() -> None:
    """sig-tom-1/sig-tom-3: o veredito de um ponto do MEIO da série NÃO pode mudar
    quando pontos FUTUROS (inclusive degradados e um colega volátil) são anexados
    depois — antes maioria_degradada e a variância pooled olhavam a série INTEIRA
    (look-ahead), tornando o veredito histórico não-reproduzível."""
    from signals.tom import avaliar_tom_da_empresa

    ana = [_p(i, per, confianca=4) for i, per in enumerate(_trimestres((2022, 1), 6), 1)]
    ana.append(_p(7, (2023, 3), confianca=3))  # ponto do meio, com baseline pooled (n=6<8)
    colega = [
        _p(20 + i, per, confianca=n, speaker="Bruno Sá")
        for i, (per, n) in enumerate(
            zip(_trimestres((2022, 1), 6), [5, 3, 5, 3, 5, 3], strict=True)
        )
    ]
    antes = next(
        v
        for v in avaliar_tom_da_empresa(ana + colega)
        if v.transcript_id == 7 and v.dimensao == "confianca"
    )

    futuro = [
        _p(8, (2023, 4), confianca=2, degradado=True),
        _p(9, (2024, 1), confianca=1, degradado=True),
    ]
    colega_futuro = [
        _p(28, (2023, 4), confianca=1, speaker="Bruno Sá"),
        _p(29, (2024, 1), confianca=1, speaker="Bruno Sá"),
    ]
    depois = next(
        v
        for v in avaliar_tom_da_empresa(ana + futuro + colega + colega_futuro)
        if v.transcript_id == 7 and v.dimensao == "confianca"
    )

    assert (antes.sigma, antes.z, antes.media_baseline, antes.n_baseline, antes.drift) == (
        depois.sigma,
        depois.z,
        depois.media_baseline,
        depois.n_baseline,
        depois.drift,
    )


def test_drift_dispara_em_piora_nao_em_melhora() -> None:
    """A direção de piora é por dimensão (confiança/especificidade caem;
    hedging/evasão sobem). Melhora nunca é TOM_DRIFT (§13.2 é 'piora')."""
    from signals.tom import avaliar_tom_da_empresa

    base = [_p(i, per, confianca=4) for i, per in enumerate(_trimestres((2022, 1), 6), 1)]

    piora = [*base, _p(7, (2023, 3), confianca=3)]
    v = [x for x in avaliar_tom_da_empresa(piora) if x.transcript_id == 7]
    assert {x.dimensao: x.drift for x in v}["confianca"] is True

    melhora = [*base, _p(7, (2023, 3), confianca=5)]
    v = [x for x in avaliar_tom_da_empresa(melhora) if x.transcript_id == 7]
    confianca = next(x for x in v if x.dimensao == "confianca")
    assert confianca.drift is False
    assert confianca.z == pytest.approx(-2.0)  # z assinado: negativo = melhora

    sobe_hedging = [*base, _p(7, (2023, 3), notas_extra={"hedging": 3})]
    v = [x for x in avaliar_tom_da_empresa(sobe_hedging) if x.transcript_id == 7]
    assert {x.dimensao: x.drift for x in v}["hedging"] is True


def test_confirmacao_contra_baseline_congelado_do_candidato() -> None:
    """A correção central da revisão adversarial: candidato em t CONGELA o
    baseline; t+1 é avaliado contra o MESMO baseline (o ponto driftado não
    contamina a régua que o confirma — anti boiling-frog). A linha confirmada
    registra prev_transcript_id e o baseline congelado (auditável)."""
    from signals.tom import avaliar_tom_da_empresa

    notas = [5, 3, 5, 3, 5, 3, 5, 3]  # sigma real ~1,07 (acima do piso)
    pontos = [
        _p(i, per, confianca=nota)
        for i, (per, nota) in enumerate(zip(_trimestres((2022, 1), 8), notas, strict=True), 1)
    ]
    pontos.append(_p(9, (2024, 1), confianca=1))  # candidato
    pontos.append(_p(10, (2024, 2), confianca=1))  # confirmação

    por_id = {
        v.transcript_id: v for v in avaliar_tom_da_empresa(pontos) if v.dimensao == "confianca"
    }
    candidato, confirmacao = por_id[9], por_id[10]

    assert candidato.drift is True
    assert candidato.confirmado is False
    assert confirmacao.drift is True
    assert confirmacao.confirmado is True
    assert confirmacao.prev_transcript_id == 9
    # baseline da confirmação é o MESMO do candidato (congelado): não contém t9
    assert confirmacao.baseline_transcript_ids == candidato.baseline_transcript_ids
    assert 9 not in confirmacao.baseline_transcript_ids
    assert confirmacao.media_baseline == pytest.approx(candidato.media_baseline)

    # o episódio fecha após a confirmação: o próximo ponto volta à régua móvel
    pontos.append(_p(11, (2024, 3), confianca=1))
    por_id = {
        v.transcript_id: v for v in avaliar_tom_da_empresa(pontos) if v.dimensao == "confianca"
    }
    assert por_id[11].prev_transcript_id is None
    assert 9 in por_id[11].baseline_transcript_ids  # régua móvel absorve o novo normal


def test_consecutivo_com_gap_expira_o_candidato() -> None:
    """Confirmação exige adjacência na sequência observada E gap <= 2
    trimestres — um candidato de 2023T4 não é confirmado por um ponto de
    2024T3 (revisão adversarial: confirmação podre)."""
    from signals.tom import avaliar_tom_da_empresa

    notas = [5, 3, 5, 3, 5, 3, 5, 3]
    pontos = [
        _p(i, per, confianca=nota)
        for i, (per, nota) in enumerate(zip(_trimestres((2021, 4), 8), notas, strict=True), 1)
    ]
    pontos.append(_p(9, (2023, 4), confianca=1))  # candidato
    pontos.append(_p(10, (2024, 3), confianca=1))  # 3 trimestres depois

    por_id = {
        v.transcript_id: v for v in avaliar_tom_da_empresa(pontos) if v.dimensao == "confianca"
    }
    assert por_id[9].drift is True
    assert por_id[10].confirmado is False
    assert por_id[10].prev_transcript_id is None  # avaliação fresca, episódio expirou


def test_ponto_incerto_ou_degradado_usa_threshold_conservador() -> None:
    """§4.4.4: ponto incerto/degradado só dispara com 2,0 sigma (z=1,87 passa
    limpo e NÃO passa incerto); degradado sai do baseline quando a série tem
    maioria limpa; série majoritariamente degradada (Vale) computa com os
    degradados e o estado da empresa é explícito — nunca silêncio."""
    from signals.tom import avaliar_tom_da_empresa, estado_da_serie

    notas = [5, 3, 4, 4, 4, 4, 4, 4]  # media 4, sigma 0,5345 -> queda de 1: z=1,87
    base = [
        _p(i, per, confianca=nota)
        for i, (per, nota) in enumerate(zip(_trimestres((2022, 1), 8), notas, strict=True), 1)
    ]

    limpo = [*base, _p(9, (2024, 1), confianca=3)]
    v = next(
        x
        for x in avaliar_tom_da_empresa(limpo)
        if x.transcript_id == 9 and x.dimensao == "confianca"
    )
    assert v.threshold == pytest.approx(1.5)
    assert v.drift is True

    incerto = [*base, _p(9, (2024, 1), confianca=3, incerto=True)]
    v = next(
        x
        for x in avaliar_tom_da_empresa(incerto)
        if x.transcript_id == 9 and x.dimensao == "confianca"
    )
    assert v.threshold == pytest.approx(2.0)
    assert v.drift is False
    assert v.ponto_incerto is True

    # degradado fora do baseline quando a maioria é limpa
    com_degradado = [*base, _p(9, (2024, 1), confianca=1, degradado=True)]
    com_degradado.append(_p(10, (2024, 2), confianca=4))
    v = next(
        x
        for x in avaliar_tom_da_empresa(com_degradado)
        if x.transcript_id == 10 and x.dimensao == "confianca"
    )
    assert 9 not in v.baseline_transcript_ids

    # série 100% degradada computa MESMO ASSIM (threshold 2,0) e estado explícito
    vale = [
        _p(i, per, confianca=nota, degradado=True)
        for i, (per, nota) in enumerate(
            zip(_trimestres((2025, 1), 5), [4, 4, 4, 4, 2], strict=True), 1
        )
    ]
    v = next(
        x
        for x in avaliar_tom_da_empresa(vale)
        if x.transcript_id == 5 and x.dimensao == "confianca"
    )
    assert v.n_baseline == 4
    assert v.threshold == pytest.approx(2.0)
    assert v.drift is True  # queda de 2 pontos: z=4 passa até o conservador
    assert estado_da_serie(vale) == "degradado"
    assert estado_da_serie(base) == "ok"
    assert estado_da_serie(base[:3]) == "em_formacao"


def test_troca_porta_voz_acha_os_2_casos_reais_sem_falso_positivo() -> None:
    """O corpus tem exatamente 2 trocas reais (Iguatemi: Betts→Ciro em 2025T1;
    Direcional: Paim sai após 2023T4, Paulo entra em 2022T2) e 2 controles
    negativos (Ricardo e Guido constantes). O detector precisa achar os 2 e
    NADA mais; a call degradada/não-mapeada (Iguatemi 4T24) não conta como
    ausência nem como presença."""
    from signals.tom import detectar_trocas_porta_voz, preparar_pontos

    saidas_e_entradas: dict[str, list[tuple[str, str, str, str]]] = {}
    for empresa in _CODIGO_POR_EMPRESA:
        pontos = preparar_pontos(_pontos_reais(empresa))
        trocas = detectar_trocas_porta_voz(pontos)
        saidas_e_entradas[empresa] = sorted(
            (t.tipo, t.speaker, t.periodo, t.status) for t in trocas
        )

    assert saidas_e_entradas["IGUATEMI S.A"] == [
        ("entrada", "Ciro Neto", "2025T1", "detectado"),
        ("saida", "Cristina Betts", "2025T1", "detectado"),
    ]
    assert saidas_e_entradas["DIRECIONAL"] == [
        ("entrada", "Paulo Souza", "2022T2", "detectado"),
        ("saida", "Henrique Paim", "2024T1", "detectado"),
    ]
    assert saidas_e_entradas["WEG"] == []
    assert saidas_e_entradas["GRUPO MATEUS"] == []
    assert saidas_e_entradas["VALE"] == []  # 100% degradada: nenhum evento válido

    # cargo vem do seed (marcador do dossiê §16.1)
    trocas_igti = detectar_trocas_porta_voz(preparar_pontos(_pontos_reais("IGUATEMI S.A")))
    cargos = {t.speaker: t.cargo for t in trocas_igti}
    assert cargos == {"Cristina Betts": "CEO", "Ciro Neto": "CEO"}


# ------------------------------------------------------------- promessas


def _evento(transcript_id: int, periodo: tuple[int, int], **kwargs: object) -> EventoCall:
    return EventoCall(
        transcript_id=transcript_id,
        periodo=Periodo(*periodo),
        event_type=str(kwargs.get("event_type", "tri")),
        degradado=bool(kwargs.get("degradado", False)),
    )


def _guidance(
    transcript_id: int,
    periodo: tuple[int, int],
    metrica: str,
    valor: str | None = None,
    **kwargs: object,
) -> GuidanceObservada:
    return GuidanceObservada(
        transcript_id=transcript_id,
        periodo=Periodo(*periodo),
        event_type=str(kwargs.get("event_type", "tri")),
        metrica_bruta=metrica,
        valor=valor,
        prazo=prazo if isinstance(prazo := kwargs.get("prazo"), str) else None,
        trecho=str(kwargs.get("trecho", f"guidance de {metrica}")),
        timestamp_inicio_seg=123.4,
    )


def _corpus_real_de_promessas(
    empresa: str,
) -> tuple[list[EventoCall], list[GuidanceObservada]]:
    """Cola real: eventos (do fixture de tom) + guidances (do fixture de payloads)."""
    import json

    from signals.periodo import periodo_da_call

    info_por_transcript: dict[int, tuple[Periodo, str, bool]] = {}
    for t in _tone_scores_reais():
        if t["empresa"] != empresa:
            continue
        p = periodo_da_call(str(t["titulo"]))
        assert p is not None
        tid = int(str(t["transcript_id"]))
        degradado = bool(t["fonte_degradada"]) or info_por_transcript.get(tid, (0, "", False))[2]
        info_por_transcript[tid] = (p, str(t["event_type"]), degradado)

    eventos = [
        EventoCall(transcript_id=tid, periodo=p, event_type=et, degradado=deg)
        for tid, (p, et, deg) in info_por_transcript.items()
    ]

    payloads = json.loads((FIXTURES / "sinais_guidances.json").read_text(encoding="utf-8"))
    guidances: list[GuidanceObservada] = []
    for call in payloads:
        if call["empresa"] != empresa or int(call["transcript_id"]) not in info_por_transcript:
            continue
        p, et, _deg = info_por_transcript[int(call["transcript_id"])]
        for g in call["guidances"]:
            guidances.append(
                GuidanceObservada(
                    transcript_id=int(call["transcript_id"]),
                    periodo=p,
                    event_type=et,
                    metrica_bruta=str(g["metrica"]),
                    valor=g.get("valor"),
                    prazo=g.get("prazo"),
                    trecho=str(g["trecho"]["texto"]),
                    timestamp_inicio_seg=float(g["trecho"]["timestamp_inicio_seg"]),
                )
            )
    return eventos, guidances


def test_promessas_agrupam_metricas_reais() -> None:
    """As 247 guidances reais agrupadas com o seed curado: as 9 variantes de
    'margem bruta' da Direcional viram UMA promessa longitudinal; casefold
    junta 'Taxa de ocupação'/'taxa de ocupação' sem seed; agrupamento é
    CONSERVADOR — o que não está no seed não é mesclado."""
    from signals.identidade import carregar_seed_speakers
    from signals.promessas import carregar_seed_metricas, rastrear_promessas

    versao, seed = carregar_seed_metricas()
    assert versao.startswith("v")
    assert carregar_seed_speakers()[0] == versao  # seeds andam juntos na régua

    eventos, guidances = _corpus_real_de_promessas("DIRECIONAL")
    resultado = rastrear_promessas(eventos, guidances, seed[21350])
    por_metrica = {p.metrica: p for p in resultado.promessas}

    assert "margem bruta" in por_metrica
    periodos_margem = {s.periodo for s in por_metrica["margem bruta"].statuses if s.evidencia}
    assert len(periodos_margem) >= 6  # citada em muitos trimestres = série real

    assert "VSO" in por_metrica
    periodos_vso = {s.periodo for s in por_metrica["VSO"].statuses if s.evidencia}
    assert len(periodos_vso) >= 5

    # Iguatemi: casefold agrupa sem seed; seed junta o resto
    eventos_i, guidances_i = _corpus_real_de_promessas("IGUATEMI S.A")
    _, seed_m = carregar_seed_metricas()
    resultado_i = rastrear_promessas(eventos_i, guidances_i, seed_m[8672])
    metricas_i = {p.metrica for p in resultado_i.promessas}
    assert "taxa de ocupação" in metricas_i
    assert "alavancagem (dívida líquida/EBITDA)" in metricas_i

    # Grupo Mateus: 6 guidances, seed junta só o par de ciclo de caixa -> 5 promessas
    eventos_g, guidances_g = _corpus_real_de_promessas("GRUPO MATEUS")
    resultado_g = rastrear_promessas(eventos_g, guidances_g, seed_m[25186])
    assert len(resultado_g.promessas) == 5


def test_promessa_abandonada_exige_3_citacoes_e_2_ausencias_validas() -> None:
    """§13.1: meta citada >=3 períodos que some >=2 períodos consecutivos —
    e a ausência SÓ conta em call existente, não-degradada e do mesmo
    event_type em que a métrica era citada (revisão adversarial)."""
    from signals.promessas import rastrear_promessas

    eventos = [
        _evento(1, (2024, 1)),
        _evento(2, (2024, 2)),
        _evento(3, (2024, 3)),
        _evento(4, (2024, 4), event_type="anual"),
        _evento(5, (2025, 1)),
        _evento(6, (2025, 2), degradado=True),
        _evento(7, (2025, 3)),
    ]
    guidances = [
        _guidance(1, (2024, 1), "VSO", "40%"),
        _guidance(2, (2024, 2), "VSO", "40%"),
        _guidance(3, (2024, 3), "VSO", "40%"),
    ]
    resultado = rastrear_promessas(eventos, guidances, {})
    (vso,) = resultado.promessas
    por_periodo = {s.periodo: s.status for s in vso.statuses}

    # 4T é anual (nunca citada em anual) e 2025T2 é degradada: não contam;
    # as ausências válidas são 2025T1 e 2025T3 -> abandono declarado em 2025T3
    assert por_periodo["2024T1"] == "pendente"
    assert por_periodo["2024T3"] == "pendente"
    assert "2024T4" not in por_periodo
    assert "2025T2" not in por_periodo
    assert por_periodo["2025T3"] == "abandonada_silenciosamente"
    (flag,) = resultado.flags
    assert flag.metrica == "VSO"
    assert flag.ativa is True
    assert flag.periodo_abertura == "2025T3"

    # lado negativo: 2 citações nunca abandonam
    poucas = [
        _guidance(1, (2024, 1), "capex", "1 bi"),
        _guidance(2, (2024, 2), "capex", "1 bi"),
    ]
    resultado = rastrear_promessas(eventos, poucas, {})
    (capex,) = resultado.promessas
    assert all(s.status != "abandonada_silenciosamente" for s in capex.statuses)
    assert resultado.flags == []


def test_ausencia_na_trimestral_nao_e_mascarada_por_call_extraordinaria() -> None:
    """gap-2-5: um trimestre com a call trimestral (promessa AUSENTE) E uma call
    extraordinária não pode colapsar num único event_type — senão a ausência na
    trimestral é mascarada e o abandono some. O período guarda o conjunto de
    event_types válidos; a ausência conta se um tipo já citado teve call."""
    from signals.promessas import rastrear_promessas

    eventos = [
        _evento(1, (2024, 1)),
        _evento(2, (2024, 2)),
        _evento(3, (2024, 3)),
        # extraordinária com id MENOR vence o colapso, mas a trimestral existe:
        _evento(4, (2024, 4), event_type="extraordinaria"),
        _evento(5, (2024, 4)),
        _evento(6, (2025, 1), event_type="extraordinaria"),
        _evento(7, (2025, 1)),
    ]
    guidances = [
        _guidance(1, (2024, 1), "VSO", "42%"),
        _guidance(2, (2024, 2), "VSO", "42%"),
        _guidance(3, (2024, 3), "VSO", "42%"),
    ]
    resultado = rastrear_promessas(eventos, guidances, {})
    ativas = [f for f in resultado.flags if f.ativa]
    assert len(ativas) == 1  # abandono detectado (antes: mascarado -> 0 flags)
    assert ativas[0].periodo_abertura == "2025T1"


def test_reaparicao_resolve_a_red_flag() -> None:
    """Nada é deletado: a meta que volta a ser citada resolve a flag
    (periodo_resolucao) e o status volta a pendente."""
    from signals.promessas import rastrear_promessas

    eventos = [_evento(i, per) for i, per in enumerate(_trimestres((2024, 1), 6), 1)]
    guidances = [
        _guidance(1, (2024, 1), "VSO", "40%"),
        _guidance(2, (2024, 2), "VSO", "40%"),
        _guidance(3, (2024, 3), "VSO", "40%"),
        _guidance(6, (2025, 2), "VSO", "40%"),  # reaparece após 2 ausências
    ]
    resultado = rastrear_promessas(eventos, guidances, {})
    (vso,) = resultado.promessas
    por_periodo = {s.periodo: s.status for s in vso.statuses}
    assert por_periodo["2025T1"] == "abandonada_silenciosamente"
    assert por_periodo["2025T2"] == "pendente"
    (flag,) = resultado.flags
    assert flag.ativa is False
    assert flag.periodo_abertura == "2025T1"
    assert flag.periodo_resolucao == "2025T2"


def test_flag_resolvida_aponta_evidencia_do_abandono_nao_da_reaparicao() -> None:
    # sig-prom-4: numa flag RESOLVIDA, a evidência (trecho/transcript/timestamp)
    # apontava para a citação de REAPARIÇÃO (ultima_citacao avançava até ela), e
    # não para o abandono — contradizendo o periodo_abertura exibido. Deve apontar
    # a última citação REAL antes do sumiço (2024T3), não a reaparição (2025T2).
    from signals.promessas import rastrear_promessas

    eventos = [_evento(i, per) for i, per in enumerate(_trimestres((2024, 1), 6), 1)]
    guidances = [
        _guidance(1, (2024, 1), "VSO", "40%", trecho="VSO citada T1"),
        _guidance(2, (2024, 2), "VSO", "40%", trecho="VSO citada T2"),
        _guidance(3, (2024, 3), "VSO", "40%", trecho="VSO T3 (ultima antes de sumir)"),
        _guidance(6, (2025, 2), "VSO", "40%", trecho="VSO reaparece 2025T2"),
    ]
    resultado = rastrear_promessas(eventos, guidances, {})
    (flag,) = resultado.flags
    assert flag.ativa is False and flag.periodo_abertura == "2025T1"
    assert flag.transcript_origem_id == 3  # transcript da citação de 2024T3
    assert flag.trecho == "VSO T3 (ultima antes de sumir)"  # não o da reaparição


def test_retirada_fracionaria_ignora_metricas_citadas_uma_vez() -> None:
    # sig-prom-2: o denominador da retirada fracionária contava métricas citadas
    # 1x (nunca-sustentadas, len<MINIMO_PERIODOS_CITADA) como 'ativas', afogando a
    # fração. 2 promessas REAIS sustentadas e abandonadas juntas devem gerar a
    # RetiradaGeral em bloco mesmo com várias métricas de 1 citação no histórico
    # (antes: 2/7 = 0,29 < 0,5 -> nenhuma retirada).
    from signals.promessas import rastrear_promessas

    eventos = [_evento(i, per) for i, per in enumerate(_trimestres((2024, 1), 5), 1)]
    guidances = [
        # 2 promessas sustentadas (3 citações) que somem juntas em 2025T1
        *[_guidance(t, (2024, t), "VSO", "40%") for t in (1, 2, 3)],
        *[_guidance(t, (2024, t), "margem_bruta", "30%") for t in (1, 2, 3)],
        # 5 métricas citadas UMA vez — nunca são promessas, não podem inflar o
        # denominador
        _guidance(1, (2024, 1), "capex", "100"),
        _guidance(1, (2024, 1), "dividendos", "1"),
        _guidance(1, (2024, 1), "receita", "2"),
        _guidance(1, (2024, 1), "ebitda", "3"),
        _guidance(1, (2024, 1), "payout", "4"),
    ]
    resultado = rastrear_promessas(eventos, guidances, {})
    retiradas = [r for r in resultado.retiradas if r.periodo == "2025T1"]
    assert len(retiradas) == 1  # retirada em bloco emitida (n=2 sobre 2 sustentadas)
    assert len(retiradas[0].metricas) == 2


def test_revisada_so_com_valor_numerico_parseavel_dos_dois_lados() -> None:
    """'R$ 2,0-2,2 bi' vs 'R$ 2 a 2,2 bilhões' NÃO é revisão (mesmos números);
    42% -> 45% É; texto sem número nunca marca revisada (anti-tempestade de
    falsas revisões — revisão adversarial)."""
    from signals.promessas import rastrear_promessas

    eventos = [_evento(i, per) for i, per in enumerate(_trimestres((2024, 1), 4), 1)]

    mesmo_numero = [
        _guidance(1, (2024, 1), "dividendos", "R$ 2,0-2,2 bi"),
        _guidance(2, (2024, 2), "dividendos", "R$ 2 a 2,2 bilhões"),
    ]
    resultado = rastrear_promessas(eventos, mesmo_numero, {})
    statuses = {s.periodo: s.status for s in resultado.promessas[0].statuses}
    assert statuses["2024T2"] == "pendente"

    numero_mudou = [
        _guidance(1, (2024, 1), "margem", "42%"),
        _guidance(2, (2024, 2), "margem", "45%"),
    ]
    resultado = rastrear_promessas(eventos, numero_mudou, {})
    statuses = {s.periodo: s.status for s in resultado.promessas[0].statuses}
    assert statuses["2024T2"] == "revisada"

    sem_numero = [
        _guidance(1, (2024, 1), "estratégia", "no limite superior"),
        _guidance(2, (2024, 2), "estratégia", "acima do teto"),
    ]
    resultado = rastrear_promessas(eventos, sem_numero, {})
    statuses = {s.periodo: s.status for s in resultado.promessas[0].statuses}
    assert statuses["2024T2"] == "pendente"


def _call_completa(
    sessao: Session,
    company_id: int,
    titulo: str,
    url: str,
    speakers: list[tuple[str, int]],
    metricas: list[str],
    versao_fonte: str,
) -> int:
    """Asset + transcript + tone_scores + extraction de call (payload mínimo real)."""
    from core.models import Extraction, ToneScore
    from extraction.call import derivar_event_type

    tid = _evento_de_call(sessao, url)
    sessao.execute(
        sa.text(
            "UPDATE media_assets SET titulo = :t WHERE id ="
            " (SELECT media_asset_id FROM transcripts WHERE id = :tid)"
        ),
        {"t": titulo, "tid": tid},
    )
    event_type = derivar_event_type(titulo)
    for nome, confianca in speakers:
        sessao.add(
            ToneScore(
                company_id=company_id,
                transcript_id=tid,
                speaker=nome,
                event_type=event_type,
                dim_confianca=confianca,
                dim_hedging=2,
                dim_evasao=2,
                dim_especificidade=4,
                incerto=False,
                fonte_degradada=False,
                versao_pipeline=versao_fonte,
                data_evento=None,
                data_entrega=date(2026, 7, 14),
                criado_em=datetime.now(tz=UTC),
            )
        )
    payload = {
        "participantes": [],
        "guidances": [
            {
                "metrica": m,
                "valor": "40%",
                "prazo": None,
                "trecho": {"texto": f"guidance de {m} de 40%", "timestamp_inicio_seg": 60.0},
            }
            for m in metricas
        ],
        "qa": [],
        "tom_por_speaker": [],
        "mencoes_alavancagem": [],
        "red_flags_candidatas": [],
    }
    sessao.add(
        Extraction(
            transcript_id=tid,
            schema_type="call",
            schema_versao=1,
            versao_pipeline=versao_fonte,
            passada=1,
            payload=payload,
            divergencia=False,
            criado_em=datetime.now(tz=UTC),
        )
    )
    return tid


@pytest.mark.integration
def test_job_sinais_recompute_idempotente_soft_supersede_e_versao_nova(banco: sa.Engine) -> None:
    """O job recomputa tudo, é idempotente (2 runs = mesmas linhas), inativa o
    que deixou de ser gerado (soft-supersede — nada é deletado) e versão nova
    de régua convive; pipeline_runs registrado com custo_llm=0 e a fila de
    curadoria (speakers não-mapeados) em erros."""
    from decimal import Decimal

    from core.models import PipelineRun, Promise, RedFlag, SpeakerAlias, ToneDrift
    from signals.computar_sinais import executar_sinais, versao_pipeline_sinais
    from signals.identidade import carregar_seed_speakers as _seed

    fonte = "call-v1/claude-sonnet-5"
    assert versao_pipeline_sinais(fonte, "v1") == "sinais-v1+seed-v1+call-v1/claude-sonnet-5"
    versao = versao_pipeline_sinais(fonte, _seed()[0])  # régua vem do seed vigente

    # série real-mínima: 6 trimestres, VSO citada 3x e depois some (abandono),
    # queda de confiança no último ponto (candidato a drift)
    with Session(banco) as sessao, sessao.begin():
        from core.models import Company

        sessao.add(
            Company(
                codigo_cvm=21350,
                cnpj="0" * 14,
                nome_pregao="DIRECIONAL",
                situacao="ATIVO",
            )
        )
        titulos = ["1T24", "2T24", "3T24", "4T24", "1T25", "2T25"]
        notas = [4, 4, 4, 4, 4, 3]
        for i, (t, nota) in enumerate(zip(titulos, notas, strict=True)):
            metricas = ["VSO"] if i < 3 else []
            _call_completa(
                sessao,
                1,
                f"Resultados {t} Petro",
                f"https://youtu.be/sinais-job-{i}",
                [("Alice Prado", nota)],
                metricas,
                fonte,
            )

    resultado = executar_sinais(banco, versao_fonte=fonte)
    assert resultado.empresas == 1
    assert resultado.drifts == 24  # 6 eventos x 4 dimensões
    assert resultado.drifts_candidatos >= 1
    assert resultado.promessas == 1
    assert resultado.flags == 1

    with Session(banco) as sessao:
        # o seed materializa só p/ empresas presentes no banco (Direcional);
        # os 4 códigos ausentes ficam listados em erros
        assert sessao.query(SpeakerAlias).count() == 13
        drifts = sessao.query(ToneDrift).filter_by(versao_pipeline=versao, vigente=True)
        assert drifts.count() == 24
        (flag,) = sessao.query(RedFlag).filter_by(versao_pipeline=versao).all()
        assert flag.tipo == "promessa_abandonada"
        assert flag.ativa is True
        # 4T24 é ANUAL e a métrica só foi citada em tri: não conta ausência
        assert flag.periodo_abertura == "2025T2"
        run = (
            sessao.query(PipelineRun)
            .filter_by(job="computar_sinais", status="sucesso")
            .order_by(PipelineRun.id.desc())
            .first()
        )
        assert run is not None
        assert run.custo_llm == Decimal(0)
        assert run.erros is not None
        assert "Alice Prado" in str(run.erros.get("speakers_nao_mapeados", ""))
        # os 4 códigos do seed sem empresa no banco de teste ficam listados
        assert sorted(run.erros.get("seed_sem_empresa", [])) == [4170, 5410, 8672, 25186]

    # idempotência: rodar de novo não duplica nada
    executar_sinais(banco, versao_fonte=fonte)
    with Session(banco) as sessao:
        assert sessao.query(ToneDrift).filter_by(versao_pipeline=versao).count() == 24
        assert sessao.query(Promise).filter_by(versao_pipeline=versao).count() == 1

    # soft-supersede: a métrica muda de nome no payload -> a promessa antiga
    # não é regenerada e vira NÃO-vigente (linha fica; nada é deletado)
    with Session(banco) as sessao, sessao.begin():
        sessao.execute(
            sa.text(
                "UPDATE extractions SET payload ="
                " replace(payload::text, '\"VSO\"', '\"capex\"')::jsonb"
                " WHERE schema_type = 'call'"
            )
        )
    resultado = executar_sinais(banco, versao_fonte=fonte)
    assert resultado.superseded >= 1
    with Session(banco) as sessao:
        antiga = sessao.query(Promise).filter_by(metrica="VSO", versao_pipeline=versao).one()
        assert antiga.vigente is False
        assert antiga.superseded_em is not None
        nova = sessao.query(Promise).filter_by(metrica="capex", versao_pipeline=versao).one()
        assert nova.vigente is True

    # régua nova convive: rodar com outra versão de fonte não toca as linhas antigas
    resultado = executar_sinais(banco, versao_fonte="call-v2/claude-sonnet-5")
    assert resultado.empresas == 0
    with Session(banco) as sessao:
        assert sessao.query(Promise).filter_by(metrica="capex", vigente=True).count() == 1


def test_retirada_geral_agrega_em_um_evento() -> None:
    """>=3 promessas abandonadas no MESMO período = UM corporate_event
    agregador (a taxonomia §13.1 é fechada; as flags individuais continuam)."""
    from signals.promessas import rastrear_promessas

    eventos = [_evento(i, per) for i, per in enumerate(_trimestres((2024, 1), 5), 1)]
    guidances = []
    for metrica in ("VSO", "capex", "margem"):
        guidances += [
            _guidance(1, (2024, 1), metrica, "40%"),
            _guidance(2, (2024, 2), metrica, "40%"),
            _guidance(3, (2024, 3), metrica, "40%"),
        ]
    resultado = rastrear_promessas(eventos, guidances, {})
    assert len(resultado.flags) == 3
    (retirada,) = resultado.retiradas
    assert retirada.periodo == "2025T1"
    assert set(retirada.metricas) == {"VSO", "capex", "margem"}
