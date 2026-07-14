"""Etapa 9.1 — sinais longitudinais: migração, identidade, período, tom e promessas.

Fixtures 100% reais (dump do banco de produção em tests/fixtures/sinais_*.json):
120 tone_scores, 247 guidances e participantes das 54 calls das 5 empresas-teste.
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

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
    assert versao == "v1"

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

    # mesma call 2x no período -> fica o não-degradado; empate -> menor id
    dois_transcripts = [
        _p(20, (2025, 2), confianca=4, degradado=True),
        _p(21, (2025, 2), confianca=5),
        _p(30, (2025, 3), confianca=4),
        _p(31, (2025, 3), confianca=5),
    ]
    preparados = preparar_pontos(dois_transcripts)
    assert [(p.transcript_id, p.periodo.label) for p in preparados] == [
        (21, "2025T2"),
        (30, "2025T3"),
    ]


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
    # pool (confianca): var([4,4,4,4,3])=0,2 e var([5,3,5,3,5])=1,2, 4 gl cada -> 0,7
    # w = 4/8 -> sigma = sqrt(0,5*0 + 0,5*0,7) = 0,5916 (acima do piso)
    assert ultimo.sigma == pytest.approx(math.sqrt(0.35), abs=1e-6)
    assert ultimo.z == pytest.approx(1.0 / math.sqrt(0.35), abs=1e-4)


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
