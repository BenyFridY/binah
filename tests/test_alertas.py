"""Etapa 10 — alertas: migração, motor de regras §13.2, fila de revisão.

Fixtures seguem o formato REAL dos payloads de produção (extractions de call
e de fato relevante, sinais da Etapa 9) — nunca dado inventado que "parece"
o formato (CLAUDE.md). O motor é 100% determinístico (§14): estes testes
não tocam LLM nem rede.
"""

from datetime import UTC, date, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Alert
from extraction.fato_relevante import (
    SCHEMA_TYPE_FR,
    SCHEMA_VERSAO_FR,
)
from extraction.fato_relevante import (
    versao_pipeline as versao_pipeline_fr,
)
from extraction.schemas import (
    AvaliacaoDimensaoLocalizada,
    ExtracaoCall,
    ExtracaoFatoRelevante,
    Materialidade,
    Participante,
    TomSpeakerLocalizado,
    Trecho,
    TrechoCall,
)
from signals.computar_diff_fre import versao_pipeline_diff
from signals.computar_sinais import SCHEMA_TYPE_CALL, VERSAO_FONTE_PADRAO, versao_pipeline_sinais
from signals.identidade import carregar_seed_speakers

pytestmark = pytest.mark.integration

VERSAO_SINAIS_ATUAL = versao_pipeline_sinais(VERSAO_FONTE_PADRAO, carregar_seed_speakers()[0])
VERSAO_DIFF_ATUAL = versao_pipeline_diff("claude-sonnet-5")
VERSAO_FR_ATUAL = versao_pipeline_fr("claude-sonnet-5")
CORTE_ANTIGO = date(2020, 1, 1)  # corte lá atrás: nos testes de regra, nada é filtrado
AGORA = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)


def _alerta(**kwargs: object) -> Alert:
    """Linha válida de alerts; kwargs sobrescrevem campos."""
    base: dict[str, object] = {
        "company_id": 1,
        "tipo": "red_flag_nova",
        "severidade": "media_alta",
        "titulo": "Novo fator de risco no FRE 2025 da Petrobras",
        "corpo": "O FRE 2025 traz um fator de risco que não existia em 2024.",
        "evidencias": [
            {
                "rotulo": "FRE 2025, seção 4.1",
                "trecho": "riscos cibernéticos podem afetar as operações",
                "link": "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?x=1",
                "pagina": None,
            }
        ],
        "referencia": "mudanca_fator_risco:2024->2025:abcd1234efgh5678",
        "status": "pendente_revisao",
        "detalhe": {"red_flag_id": 1},
        "data_evento": None,
        "criado_em": datetime.now(tz=UTC),
        "versao_pipeline": "alertas-v1",
    }
    base.update(kwargs)
    return Alert(**base)


def test_migracao_cria_tabela_alerts(banco: sa.Engine) -> None:
    """Tabela alerts (§12.2 + desvios registrados): colunas, CHECKs REAIS de
    enum no banco (tipo §13.2, severidade própria, status da fila, feedback),
    e a UNIQUE (company_id, tipo, referencia) SEM versao_pipeline — recompute
    com régua nova NÃO re-alerta (ledger point-in-time)."""
    inspector = sa.inspect(banco)
    colunas = {c["name"] for c in inspector.get_columns("alerts")}
    assert {
        "company_id",
        "tipo",
        "severidade",
        "titulo",
        "corpo",
        "evidencias",
        "referencia",
        "status",
        "detalhe",
        "data_evento",
        "criado_em",
        "revisado_por",
        "revisado_em",
        "enviado_em",
        "feedback",
        "versao_pipeline",
    } <= colunas

    with Session(banco) as sessao, sessao.begin():
        sessao.add(_alerta())

    # CHECK de enum é DO BANCO (não só do ORM): INSERT cru com valor fora da
    # taxonomia é barrado — camada 2 do padrão da Etapa 9.
    for coluna, lixo in (("tipo", "tipo_inventado"), ("severidade", "urgente"), ("status", "ok")):
        params: dict[str, object] = {
            "tipo": "tom_drift",
            "severidade": "alta",
            "status": "pendente_revisao",
            coluna: lixo,
        }
        with (
            pytest.raises(sa.exc.IntegrityError, match=f"ck_alerts_alert_{coluna}"),
            banco.begin() as conn,
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO alerts (company_id, tipo, severidade, titulo, corpo,"
                    " evidencias, referencia, status, criado_em, versao_pipeline)"
                    " VALUES (1, :tipo, :severidade, 't', 'c', '[]'::jsonb, 'ref-cru',"
                    " :status, now(), 'alertas-v1')"
                ),
                params,
            )

    # UNIQUE (company_id, tipo, referencia): mesmo alerta sob OUTRA
    # versao_pipeline colide — a chave deliberadamente não inclui a versão.
    with (
        pytest.raises(sa.exc.IntegrityError, match="uq_alerts_company_id"),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(_alerta(versao_pipeline="alertas-v2"))

    # feedback é enum com CHECK e nasce NULL (botões útil/não útil, Etapa 11).
    with (
        pytest.raises(sa.exc.IntegrityError, match="ck_alerts_alert_feedback"),
        banco.begin() as conn,
    ):
        conn.execute(
            sa.text(
                "INSERT INTO alerts (company_id, tipo, severidade, titulo, corpo,"
                " evidencias, referencia, status, criado_em, versao_pipeline, feedback)"
                " VALUES (1, 'tom_drift', 'alta', 't', 'c', '[]'::jsonb, 'ref-fb',"
                " 'pendente_revisao', now(), 'alertas-v1', 'talvez')"
            )
        )


# ---------------------------------------------------------------------------
# Textos §16.2 (puros — título de 1 linha com direção; corpo de 2-3 frases
# com o contexto longitudinal). O LLM não escreve alerta: é tudo template.
# ---------------------------------------------------------------------------


def _frases(corpo: str) -> int:
    return len([f for f in corpo.split(". ") if f.strip()])


def test_textos_seguem_formato_16_2() -> None:
    from alerts.textos import (
        DriftSpeaker,
        texto_fato_relevante,
        texto_promessa_abandonada,
        texto_red_flag_nova,
        texto_tom_drift,
    )

    # TOM_DRIFT — valores no formato real da série (tone_drifts da Etapa 9).
    titulo, corpo = texto_tom_drift(
        empresa="DIRECIONAL ENGENHARIA S.A.",
        periodo="2026T1",
        dimensao="hedging",
        speakers=[
            DriftSpeaker(
                speaker="Paulo Sousa",
                cargo="Diretor Presidente",
                nota=4,
                media_baseline=2.1,
                sigma=0.6,
                n_baseline=8,
                tier_baseline="mesmo_tipo",
                z=3.2,
                periodo_anterior="2025T4",
                degradado=False,
            )
        ],
    )
    assert "\n" not in titulo and len(titulo) < 140
    assert "em alta" in titulo  # direção: hedging piora SUBINDO
    assert "2026T1" in titulo
    assert 2 <= _frases(corpo) <= 4
    for pedaco in ("Paulo Sousa", "2,1", "0,6", "8 eventos", "3,2σ", "2025T4"):
        assert pedaco in corpo, pedaco
    assert "degradada" not in corpo

    # fonte degradada e dimensão que piora CAINDO mudam direção e adicionam aviso
    titulo2, corpo2 = texto_tom_drift(
        empresa="VALE S.A.",
        periodo="2025T2",
        dimensao="confianca",
        speakers=[
            DriftSpeaker(
                speaker="Gustavo Pimenta",
                cargo=None,
                nota=2,
                media_baseline=4.0,
                sigma=0.5,
                n_baseline=6,
                tier_baseline="todos",
                z=4.0,
                periodo_anterior="2025T1",
                degradado=True,
            )
        ],
    )
    assert "em queda" in titulo2
    assert "degradada" in corpo2

    # PROMESSA_ABANDONADA — contexto longitudinal completo no corpo.
    titulo3, corpo3 = texto_promessa_abandonada(
        empresa="DIRECIONAL ENGENHARIA S.A.",
        metrica="entregas",
        texto_original="devemos entregar 12 mil unidades no ano",
        periodo_origem="2024T2",
        periodos_citados=4,
        ausencias=2,
        ultima_citacao="2025T3",
    )
    assert "\n" not in titulo3 and "entregas" in titulo3
    assert 2 <= _frases(corpo3) <= 4
    for pedaco in ("4 períodos", "2 calls", "2025T3", "2024T2"):
        assert pedaco in corpo3, pedaco

    # RED_FLAG_NOVA (mudanca_fator_risco) — anos extraídos da referência.
    titulo4, corpo4 = texto_red_flag_nova(
        empresa="WEG S.A.",
        tipo_flag="mudanca_fator_risco",
        periodo_abertura="2023",
        referencia_flag="2022->2023:a1b2c3d4e5f60718",
    )
    assert "FRE" in titulo4 and "\n" not in titulo4
    assert "2022" in corpo4 and "2023" in corpo4
    assert 2 <= _frases(corpo4) <= 4

    # FATO_RELEVANTE_MATERIAL — resumo truncado no título; divergência declarada.
    resumo = (
        "A Petróleo Brasileiro S.A. comunica a assinatura de contrato de compra e "
        "venda para aquisição da totalidade das ações de refino da unidade X por "
        "US$ 1,8 bilhão, sujeita às condições precedentes usuais."
    )
    titulo5, corpo5 = texto_fato_relevante(
        empresa="PETRÓLEO BRASILEIRO S.A.",
        tipo_evento="ma",
        resumo=resumo,
        justificativa_materialidade="aquisição relevante frente ao porte da companhia",
        divergencia=False,
        data_entrega="2026-07-15",
    )
    assert "\n" not in titulo5 and len(titulo5) <= 160
    assert "M&A" in titulo5
    assert "divergem" not in corpo5

    _, corpo6 = texto_fato_relevante(
        empresa="PETRÓLEO BRASILEIRO S.A.",
        tipo_evento="rj",
        resumo="Pedido de recuperação judicial da controlada.",
        justificativa_materialidade="evento de crédito",
        divergencia=True,
        data_entrega="2026-07-15",
    )
    assert "divergem" in corpo6  # §7.1: divergência entre passadas é declarada


# ---------------------------------------------------------------------------
# Motor de regras (R1-R4) — semeadura no formato REAL das linhas de produção
# (mesmos campos que computar_sinais/computar_diff_fre/extrair_* gravam).
# ---------------------------------------------------------------------------


def _empresa(sessao: Session) -> tuple[int, int, str]:
    """(id, codigo_cvm, nome) da primeira empresa do universo de teste."""
    from core.models import Company

    c = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
    assert c is not None
    return c.id, c.codigo_cvm, c.nome_pregao


def _media_asset(sessao: Session, company_id: int, url: str, fonte: str = "youtube") -> int:
    from core.models import MediaAsset

    ma = MediaAsset(
        company_id=company_id,
        tipo="call_video",
        fonte=fonte,
        url_origem=url,
        titulo="Teleconferência de Resultados 1T26",
        idioma="pt",
        status="transcrito",
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(ma)
    sessao.flush()
    return ma.id


def _transcript(sessao: Session, media_asset_id: int) -> int:
    from core.models import Transcript

    t = Transcript(
        media_asset_id=media_asset_id,
        origem="propria",
        modelo_transcricao="whisperx-large-v3",
        versao_pipeline="asr-v1",
        texto="transcrição de teste",
        segments=[],
        diarizado=True,
        fonte_degradada=False,
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(t)
    sessao.flush()
    return t.id


def _dim(nota: int, texto: str, ts: float) -> AvaliacaoDimensaoLocalizada:
    return AvaliacaoDimensaoLocalizada(
        justificativa="densidade alta de qualificadores",
        trecho=TrechoCall(texto=texto, timestamp_inicio_seg=ts),
        nota=nota,
    )


def _extracao_call(
    sessao: Session, transcript_id: int, falantes: list[tuple[str, str | None, str]]
) -> int:
    """Extração de call no formato REAL (ExtracaoCall): um tom por falante.

    `falantes` = [(nome, cargo, speaker_label)]; o trecho de cada dimensão é
    derivado do nome para os asserts localizarem a citação certa.
    """
    from core.models import Extraction

    extracao = ExtracaoCall(
        participantes=[
            Participante(nome=nome, cargo=cargo, speaker_label=label)
            for nome, cargo, label in falantes
        ],
        guidances=[],
        qa=[],
        tom_por_speaker=[
            TomSpeakerLocalizado(
                speaker_label=label,
                confianca=_dim(3, f"seguimos confiantes — {nome}", 700.0),
                hedging=_dim(4, f"esperamos, se as condições permitirem — {nome}", 734.0),
                evasao=_dim(3, f"vamos voltar a esse tema — {nome}", 810.0),
                especificidade=_dim(3, f"cerca de 12 mil unidades — {nome}", 900.0),
            )
            for nome, _cargo, label in falantes
        ],
        mencoes_alavancagem=[],
        red_flags_candidatas=[],
    )
    e = Extraction(
        transcript_id=transcript_id,
        schema_type=SCHEMA_TYPE_CALL,
        schema_versao=1,
        versao_pipeline=VERSAO_FONTE_PADRAO,
        passada=1,
        payload=extracao.model_dump(mode="json"),
        divergencia=False,
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(e)
    sessao.flush()
    return e.id


def _drift(
    sessao: Session,
    company_id: int,
    transcript_id: int,
    speaker: str,
    *,
    dimensao: str = "hedging",
    periodo: str = "2026T1",
    confirmado: bool = True,
    prev_transcript_id: int | None = None,
    degradado: bool = False,
    versao: str = VERSAO_SINAIS_ATUAL,
) -> int:
    from core.models import ToneDrift

    d = ToneDrift(
        company_id=company_id,
        transcript_id=transcript_id,
        speaker=speaker,
        cargo="Diretor Presidente",
        dimensao=dimensao,
        periodo=periodo,
        event_type="tri",
        nota=4,
        media_baseline=2.1,
        sigma=0.6,
        n_baseline=8,
        tier_baseline="mesmo_tipo",
        baseline_transcript_ids=None,
        z=3.2,
        threshold=1.5,
        drift=True,
        confirmado=confirmado,
        prev_transcript_id=prev_transcript_id,
        ponto_incerto=False,
        ponto_degradado=degradado,
        dedup_speakers=False,
        vigente=True,
        versao_pipeline=versao,
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(d)
    sessao.flush()
    return d.id


def _cadeia_drift(
    sessao: Session,
    *,
    falantes: list[tuple[str, str | None, str]] | None = None,
    com_extracao: bool = True,
    periodo: str = "2026T1",
    periodo_prev: str = "2025T4",
) -> tuple[int, int]:
    """Cadeia completa de um TOM_DRIFT confirmado: candidato em t1, confirmação
    em t2 com payload de call real. Devolve (transcript_prev, transcript_conf)."""
    company_id, _codigo, _nome = _empresa(sessao)
    falantes = falantes or [("Paulo Sousa", "Diretor Presidente", "SPEAKER_00")]
    ma1 = _media_asset(sessao, company_id, "https://www.youtube.com/watch?v=petrPREV1")
    ma2 = _media_asset(sessao, company_id, "https://www.youtube.com/watch?v=petrCONF2")
    t1 = _transcript(sessao, ma1)
    t2 = _transcript(sessao, ma2)
    if com_extracao:
        _extracao_call(sessao, t2, falantes)
    for nome, _cargo, _label in falantes:
        _drift(sessao, company_id, t1, nome, periodo=periodo_prev, confirmado=False)
        _drift(
            sessao, company_id, t2, nome, periodo=periodo, confirmado=True, prev_transcript_id=t1
        )
    return t1, t2


def _flag(
    sessao: Session,
    company_id: int,
    *,
    tipo: str,
    referencia: str,
    versao: str,
    severidade: str = "media",
    trecho: str | None = "trecho de evidência da flag",
    periodo_abertura: str = "2025",
    ativa: bool = True,
    **origens: object,
) -> int:
    from core.models import RedFlag

    f = RedFlag(
        company_id=company_id,
        tipo=tipo,
        severidade=severidade,
        trecho=trecho,
        referencia=referencia,
        ativa=ativa,
        periodo_abertura=periodo_abertura,
        vigente=True,
        versao_pipeline=versao,
        criado_em=datetime.now(tz=UTC),
        **origens,
    )
    sessao.add(f)
    sessao.flush()
    return f.id


def _semear_promessa(
    sessao: Session,
    *,
    metrica: str = "entregas",
    ativa: bool = True,
    periodo_abertura: str = "2025T4",
) -> int:
    """Promessa abandonada completa (promise + status + red flag), formato da 9.1."""
    company_id, _codigo, _nome = _empresa(sessao)
    from core.models import Promise, PromiseStatus

    ma = _media_asset(
        sessao, company_id, f"https://www.youtube.com/watch?v=prom{metrica}", fonte="youtube"
    )
    t = _transcript(sessao, ma)
    p = Promise(
        company_id=company_id,
        metrica=metrica,
        texto_original="devemos entregar 12 mil unidades no ano",
        transcript_origem_id=t,
        trecho="devemos entregar 12 mil unidades no ano",
        timestamp_inicio_seg=120.5,
        periodo_origem="2024T2",
        vigente=True,
        versao_pipeline=VERSAO_SINAIS_ATUAL,
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(p)
    sessao.flush()
    sessao.add(
        PromiseStatus(
            promise_id=p.id,
            periodo=periodo_abertura,
            status="abandonada_silenciosamente",
            trecho=None,
            detalhe={
                "periodos_citados": 4,
                "ausencias_consecutivas": 2,
                "ultima_citacao": "2025T3",
            },
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=datetime.now(tz=UTC),
        )
    )
    _flag(
        sessao,
        company_id,
        tipo="promessa_abandonada",
        referencia=metrica,
        versao=VERSAO_SINAIS_ATUAL,
        severidade="alta",
        trecho="devemos entregar 12 mil unidades no ano",
        periodo_abertura=periodo_abertura,
        ativa=ativa,
        transcript_origem_id=t,
        timestamp_inicio_seg=120.5,
    )
    return p.id


def _documento(
    sessao: Session, company_id: int, protocolo: int, data_entrega: datetime
) -> tuple[int, str]:
    from core.models import Document

    link = f"https://www.rad.cvm.gov.br/ENET/frmExibirArquivoIPEExterno.aspx?NumeroProtocoloEntrega={protocolo}"
    d = Document(
        company_id=company_id,
        protocolo_enet=protocolo,
        categoria="Fato Relevante",
        data_entrega=data_entrega,
        versao=1,
        link_download=link,
        status="extraido",
    )
    sessao.add(d)
    sessao.flush()
    return d.id, link


def _extracao_fr(
    sessao: Session,
    document_id: int,
    *,
    passada: int,
    nivel: str,
    tipo_evento: str = "ma",
    divergencia: bool = False,
) -> int:
    from core.models import Extraction

    extracao = ExtracaoFatoRelevante(
        tipo_evento=tipo_evento,
        resumo="Comunicado sobre aquisição de participação societária relevante.",
        materialidade=Materialidade(nivel=nivel, justificativa="porte relevante"),
        entidades=["Contraparte S.A."],
        trecho_chave=Trecho(texto="celebrou contrato de compra e venda", pagina=1),
    )
    e = Extraction(
        document_id=document_id,
        schema_type=SCHEMA_TYPE_FR,
        schema_versao=SCHEMA_VERSAO_FR,
        versao_pipeline=VERSAO_FR_ATUAL,
        passada=passada,
        payload=extracao.model_dump(mode="json"),
        divergencia=divergencia,
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(e)
    sessao.flush()
    return e.id


def _fre_doc(sessao: Session, company_id: int, id_doc: int, dt_receb: datetime) -> tuple[int, str]:
    from core.models import FreDoc

    link = f"https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?NumeroSequencialDocumento={id_doc}"
    f = FreDoc(
        company_id=company_id,
        dt_refer=date(2024, 12, 31),
        versao=1,
        id_doc=id_doc,
        dt_receb=dt_receb,
        link_download=link,
        status="parseado",
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(f)
    sessao.flush()
    return f.id, link


def _alertas(banco: sa.Engine) -> list[Alert]:
    with Session(banco) as sessao:
        return list(
            sessao.execute(
                sa.select(Alert).order_by(Alert.company_id, Alert.tipo, Alert.referencia)
            ).scalars()
        )


def test_tom_drift_confirmado_vira_alerta_com_evidencia_do_payload(banco: sa.Engine) -> None:
    """R1: drift confirmado → alerta alta com a cadeia completa de evidência
    (payload da call → trecho + timestamp; link do media_asset com &t=).
    Candidato NÃO confirmado (drift sem 2º evento) não alerta."""
    from alerts.gerar_alertas import executar_gerar_alertas

    with Session(banco) as sessao, sessao.begin():
        company_id, _codigo, _nome = _empresa(sessao)
        _t1, t2 = _cadeia_drift(sessao)
        # candidato sem confirmação em OUTRA dimensão: não vira alerta
        _drift(sessao, company_id, t2, "Paulo Sousa", dimensao="evasao", confirmado=False)

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.criados == 1
    (alerta,) = _alertas(banco)
    assert alerta.tipo == "tom_drift"
    assert alerta.severidade == "alta"
    assert alerta.status == "pendente_revisao"
    assert alerta.referencia == "2026T1:hedging"
    assert alerta.versao_pipeline == "alertas-v1"
    assert "em alta" in alerta.titulo
    assert "2025T4" in alerta.corpo  # 2º evento consecutivo, contexto longitudinal
    (ev,) = alerta.evidencias
    assert ev["trecho"] == "esperamos, se as condições permitirem — Paulo Sousa"
    assert ev["link"] == "https://www.youtube.com/watch?v=petrCONF2&t=734s"
    assert ev["timestamp_inicio_seg"] == 734.0
    assert "Paulo Sousa" in ev["rotulo"]
    assert alerta.detalhe and alerta.detalhe["tone_drift_ids"]


def test_tom_drift_dois_speakers_mesmo_tri_agregam_um_alerta(banco: sa.Engine) -> None:
    """R1: cooldown é 1/tri/empresa/dimensão (§13.2) — 2 speakers confirmados
    no mesmo (empresa, período, dimensão) agregam num ÚNICO alerta com uma
    evidência por speaker, em ordem determinística."""
    from alerts.gerar_alertas import executar_gerar_alertas

    with Session(banco) as sessao, sessao.begin():
        _cadeia_drift(
            sessao,
            falantes=[
                ("Paulo Sousa", "Diretor Presidente", "SPEAKER_00"),
                ("Carlos Mendes", "Diretor Financeiro", "SPEAKER_01"),
            ],
        )

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.criados == 1
    (alerta,) = _alertas(banco)
    assert [ev["rotulo"].split(" — ")[-1] for ev in alerta.evidencias] == [
        "Carlos Mendes",
        "Paulo Sousa",
    ]
    assert "Carlos Mendes" in alerta.corpo and "Paulo Sousa" in alerta.corpo


def test_tom_drift_sem_evidencia_no_payload_vira_carta_nao_alerta(banco: sa.Engine) -> None:
    """R1 com elo quebrado (extração da call ausente): NÃO cria alerta (§13.2
    exige evidência), vira carta DLQ e a chave NÃO é queimada — consertado o
    payload, o re-run cria o alerta e resolve a carta."""
    from alerts.gerar_alertas import JOB_ALERTAS, executar_gerar_alertas
    from core.models import DeadLetter

    with Session(banco) as sessao, sessao.begin():
        _codigo = _empresa(sessao)[1]
        _t1, t2 = _cadeia_drift(sessao, com_extracao=False)

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.criados == 0
    assert resultado.falhas == 1
    assert _alertas(banco) == []
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.select(DeadLetter).where(DeadLetter.job == JOB_ALERTAS)
        ).scalar_one()
        assert f"tom_drift:{_codigo}:2026T1:hedging" == carta.referencia
        assert carta.resolvido_em is None

    # conserto: a extração aparece (ex.: reprocessamento) → alerta + carta resolvida
    with Session(banco) as sessao, sessao.begin():
        _extracao_call(sessao, t2, [("Paulo Sousa", "Diretor Presidente", "SPEAKER_00")])
    resultado2 = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado2.criados == 1
    assert len(_alertas(banco)) == 1
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.select(DeadLetter).where(DeadLetter.job == JOB_ALERTAS)
        ).scalar_one()
        assert carta.resolvido_em is not None


def test_promessa_abandonada_vira_alerta_com_contexto_longitudinal(banco: sa.Engine) -> None:
    """R2: flag de promessa (vigente E ativa) → alerta alta com o contexto do
    rastreador (períodos citados, ausências, última citação). Flag resolvida
    (ativa=False) fica em silêncio."""
    from alerts.gerar_alertas import executar_gerar_alertas

    with Session(banco) as sessao, sessao.begin():
        _semear_promessa(sessao, metrica="entregas")
        _semear_promessa(sessao, metrica="margem bruta", ativa=False)

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.criados == 1
    (alerta,) = _alertas(banco)
    assert alerta.tipo == "promessa_abandonada"
    assert alerta.severidade == "alta"
    assert alerta.referencia == "entregas"
    for pedaco in ("4 períodos", "2025T3", "2024T2"):
        assert pedaco in alerta.corpo, pedaco
    (ev,) = alerta.evidencias
    assert ev["trecho"] == "devemos entregar 12 mil unidades no ano"
    assert ev["link"].endswith("watch?v=promentregas&t=120s")


def test_red_flag_nova_exclui_promessa_abandonada_e_linka_por_origem(banco: sa.Engine) -> None:
    """R3: flag FRE → alerta media_alta com link do fre_doc; a flag de
    promessa NÃO duplica (tem alerta próprio); flag de (tipo, versão) fora do
    dicionário de produtores é CONTADA, nunca ignorada em silêncio."""
    from alerts.gerar_alertas import executar_gerar_alertas

    with Session(banco) as sessao, sessao.begin():
        company_id, _codigo, _nome = _empresa(sessao)
        fre_id, fre_link = _fre_doc(
            sessao, company_id, 151529, datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
        )
        _flag(
            sessao,
            company_id,
            tipo="mudanca_fator_risco",
            referencia="2024->2025:aaaabbbbccccdddd",
            versao=VERSAO_DIFF_ATUAL,
            trecho="[2025] Riscos cibernéticos podem afetar as operações…",
            periodo_abertura="2025",
            fre_doc_origem_id=fre_id,
        )
        _semear_promessa(sessao, metrica="entregas")
        # flag legítima de detector futuro, versão não configurada no motor
        doc_id, _link = _documento(sessao, company_id, 990001, datetime(2026, 7, 15, tzinfo=UTC))
        _flag(
            sessao,
            company_id,
            tipo="troca_auditor",
            referencia="2026:troca",
            versao="auditor-v9/inexistente",
            doc_origem_id=doc_id,
        )

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.versao_nao_configurada == 1
    alertas = _alertas(banco)
    tipos = [a.tipo for a in alertas]
    assert tipos.count("red_flag_nova") == 1
    assert tipos.count("promessa_abandonada") == 1
    flag_alerta = next(a for a in alertas if a.tipo == "red_flag_nova")
    assert flag_alerta.severidade == "media_alta"
    assert flag_alerta.referencia == "mudanca_fator_risco:2024->2025:aaaabbbbccccdddd"
    assert "FRE" in flag_alerta.titulo
    (ev,) = flag_alerta.evidencias
    assert ev["link"] == fre_link
    assert flag_alerta.data_evento == date(2026, 7, 15)


def test_fato_relevante_material_dispara_por_materialidade_e_severidade_por_tipo(
    banco: sa.Engine,
) -> None:
    """R4: materialidade ALTA dispara; severidade mapeada por tipo_evento
    (rj→alta, ma→media_alta); baixa não dispara. Evidência = trecho_chave com
    página + link do documento."""
    from alerts.gerar_alertas import executar_gerar_alertas

    entrega = datetime(2026, 7, 15, 3, 0, tzinfo=UTC)  # meia-noite America/Sao_Paulo
    with Session(banco) as sessao, sessao.begin():
        company_id, _codigo, _nome = _empresa(sessao)
        doc_rj, link_rj = _documento(sessao, company_id, 111001, entrega)
        for passada in (1, 2):
            _extracao_fr(sessao, doc_rj, passada=passada, nivel="alta", tipo_evento="rj")
        doc_ma, _link = _documento(sessao, company_id, 111002, entrega)
        for passada in (1, 2):
            _extracao_fr(sessao, doc_ma, passada=passada, nivel="alta", tipo_evento="ma")
        doc_baixa, _link = _documento(sessao, company_id, 111003, entrega)
        for passada in (1, 2):
            _extracao_fr(sessao, doc_baixa, passada=passada, nivel="baixa", tipo_evento="outro")

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.criados == 2
    alertas = [a for a in _alertas(banco) if a.tipo == "fato_relevante_material"]
    por_ref = {a.referencia: a for a in alertas}
    assert por_ref["111001"].severidade == "alta"
    assert por_ref["111002"].severidade == "media_alta"
    assert "111003" not in por_ref
    (ev,) = por_ref["111001"].evidencias
    assert ev["trecho"] == "celebrou contrato de compra e venda"
    assert ev["pagina"] == 1
    assert ev["link"] == link_rj
    assert por_ref["111001"].data_evento == date(2026, 7, 15)


def test_fr_com_tipo_evento_nao_mapeado_nao_derruba_a_run(banco: sa.Engine) -> None:
    """alerts-2: um FR com tipo_evento fora do mapa de severidade (schema novo /
    payload legado) NÃO pode derrubar a RUN INTEIRA de alertas — o FR bom segue
    virando alerta e o ruim é isolado (§18)."""
    from alerts.gerar_alertas import executar_gerar_alertas
    from core.models import Extraction

    entrega = datetime(2026, 7, 15, 3, 0, tzinfo=UTC)
    with Session(banco) as sessao, sessao.begin():
        company_id, _codigo, _nome = _empresa(sessao)
        doc_ok, _l = _documento(sessao, company_id, 222001, entrega)
        for passada in (1, 2):
            _extracao_fr(sessao, doc_ok, passada=passada, nivel="alta", tipo_evento="ma")
        # payload CRU com tipo_evento fantasma (bypassa o enum fechado do pydantic)
        doc_bad, _l2 = _documento(sessao, company_id, 222002, entrega)
        payload_cru = {
            "tipo_evento": "tipo_fantasma",
            "resumo": "x",
            "materialidade": {"nivel": "alta", "justificativa": "y"},
            "entidades": [],
            "trecho_chave": {"texto": "z", "pagina": 1},
        }
        for passada in (1, 2):
            sessao.add(
                Extraction(
                    document_id=doc_bad,
                    schema_type=SCHEMA_TYPE_FR,
                    schema_versao=SCHEMA_VERSAO_FR,
                    versao_pipeline=VERSAO_FR_ATUAL,
                    passada=passada,
                    payload=payload_cru,
                    divergencia=False,
                    criado_em=datetime.now(tz=UTC),
                )
            )

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)  # não levanta
    assert resultado is not None
    alertas = [a for a in _alertas(banco) if a.tipo == "fato_relevante_material"]
    assert {a.referencia for a in alertas} == {"222001"}  # o bom alerta; o ruim é isolado


def test_fato_relevante_divergente_dispara_pela_passada_2_com_marca(banco: sa.Engine) -> None:
    """R4 conservador pró-superalerta: p1 média + divergência + p2 ALTA →
    dispara pela p2, com a divergência declarada no corpo e no detalhe."""
    from alerts.gerar_alertas import executar_gerar_alertas

    with Session(banco) as sessao, sessao.begin():
        company_id, _codigo, _nome = _empresa(sessao)
        doc_id, _link = _documento(
            sessao, company_id, 112001, datetime(2026, 7, 15, 3, 0, tzinfo=UTC)
        )
        _extracao_fr(sessao, doc_id, passada=1, nivel="media", tipo_evento="ma", divergencia=True)
        _extracao_fr(sessao, doc_id, passada=2, nivel="alta", tipo_evento="rj", divergencia=True)

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.criados == 1
    (alerta,) = _alertas(banco)
    assert alerta.severidade == "alta"  # tipo_evento da passada que disparou (rj)
    assert alerta.detalhe and alerta.detalhe["divergencia"] is True
    assert "divergem" in alerta.corpo


def test_corte_por_data_filtra_o_historico_e_desde_marca_historico(banco: sa.Engine) -> None:
    """Corte do go-live: sinal com tempo-de-mundo antigo NÃO gera linha (nem
    queima chave). A válvula --desde gera a janela histórica com a marca
    detalhe.historico=true."""
    from alerts.gerar_alertas import executar_gerar_alertas

    corte = date(2026, 7, 14)
    with Session(banco) as sessao, sessao.begin():
        company_id, _codigo, _nome = _empresa(sessao)
        # FR de 2025 (bem antes do corte)
        doc_id, _link = _documento(
            sessao, company_id, 113001, datetime(2025, 5, 10, 3, 0, tzinfo=UTC)
        )
        for passada in (1, 2):
            _extracao_fr(sessao, doc_id, passada=passada, nivel="alta", tipo_evento="rj")
        # promessa abandonada detectada em 2025T1 (fora até da folga de 2 tris)
        _semear_promessa(sessao, metrica="entregas", periodo_abertura="2025T1")

    resultado = executar_gerar_alertas(banco, corte=corte)
    assert resultado.criados == 0
    assert resultado.filtrados == 2
    assert _alertas(banco) == []

    resultado2 = executar_gerar_alertas(banco, corte=corte, desde=date(2025, 1, 1))
    assert resultado2.criados == 2
    assert resultado2.historico == 2
    assert all(a.detalhe and a.detalhe["historico"] is True for a in _alertas(banco))


def test_motor_idempotente_cooldown_nunca_reabre_e_alerta_e_point_in_time(
    banco: sa.Engine,
) -> None:
    """Idempotência: re-run não duplica; morto não recria (chave queimada é a
    regra do cooldown); sinal superseded DEPOIS não apaga o alerta (ledger
    point-in-time). --dry-run conta sem gravar."""
    from alerts.gerar_alertas import executar_gerar_alertas
    from core.models import Alert, ToneDrift

    with Session(banco) as sessao, sessao.begin():
        _cadeia_drift(sessao)

    ensaio = executar_gerar_alertas(banco, corte=CORTE_ANTIGO, dry_run=True)
    assert ensaio.candidatos == 1
    assert _alertas(banco) == []

    assert executar_gerar_alertas(banco, corte=CORTE_ANTIGO).criados == 1
    de_novo = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert de_novo.criados == 0
    assert de_novo.cooldown == 1
    assert len(_alertas(banco)) == 1

    with Session(banco) as sessao, sessao.begin():
        alerta = sessao.execute(sa.select(Alert)).scalar_one()
        alerta.status = "morto"
    assert executar_gerar_alertas(banco, corte=CORTE_ANTIGO).criados == 0
    alertas = _alertas(banco)
    assert len(alertas) == 1 and alertas[0].status == "morto"

    with Session(banco) as sessao, sessao.begin():
        for drift in sessao.execute(sa.select(ToneDrift)).scalars():
            drift.vigente = False
            drift.superseded_em = datetime.now(tz=UTC)
    executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert len(_alertas(banco)) == 1  # o alerta sobrevive ao recompute do sinal


def test_recompute_com_versao_nova_de_sinal_nao_realerta(banco: sa.Engine) -> None:
    """§7.4: re-régua dos sinais (versao_pipeline nova) regenera as linhas de
    sinal, mas a referência do alerta não tem versão — mesmo fato do mundo não
    re-alerta."""
    from alerts.gerar_alertas import executar_gerar_alertas
    from alerts.regras import Versoes

    with Session(banco) as sessao, sessao.begin():
        company_id, _codigo, _nome = _empresa(sessao)
        _t1, t2 = _cadeia_drift(sessao)
    assert executar_gerar_alertas(banco, corte=CORTE_ANTIGO).criados == 1

    versao_nova = VERSAO_SINAIS_ATUAL.replace("sinais-v1", "sinais-v2")
    with Session(banco) as sessao, sessao.begin():
        _drift(
            sessao,
            company_id,
            t2,
            "Paulo Sousa",
            confirmado=True,
            prev_transcript_id=_t1,
            versao=versao_nova,
        )
    resultado = executar_gerar_alertas(
        banco,
        corte=CORTE_ANTIGO,
        versoes=Versoes(
            sinais=versao_nova,
            fonte=VERSAO_FONTE_PADRAO,
            diff=VERSAO_DIFF_ATUAL,
            fr=VERSAO_FR_ATUAL,
        ),
    )
    assert resultado.candidatos == 1
    assert resultado.criados == 0
    assert resultado.cooldown == 1
    assert len(_alertas(banco)) == 1


def test_falha_em_um_candidato_vira_carta_e_o_job_segue(banco: sa.Engine) -> None:
    """Falha isolada (cadeia de evidência quebrada) NÃO derruba o job: os
    demais alertas saem, a carta fica na DLQ e o run registra os erros."""
    from alerts.gerar_alertas import JOB_ALERTAS, executar_gerar_alertas
    from core.models import DeadLetter, PipelineRun

    with Session(banco) as sessao, sessao.begin():
        _cadeia_drift(sessao, com_extracao=False)  # R1 quebrado
        _semear_promessa(sessao, metrica="entregas")  # R2 saudável

    resultado = executar_gerar_alertas(banco, corte=CORTE_ANTIGO)
    assert resultado.criados == 1
    assert resultado.falhas == 1
    assert [a.tipo for a in _alertas(banco)] == ["promessa_abandonada"]
    with Session(banco) as sessao:
        assert (
            sessao.execute(
                sa.select(sa.func.count())
                .select_from(DeadLetter)
                .where(DeadLetter.job == JOB_ALERTAS, DeadLetter.resolvido_em.is_(None))
            ).scalar_one()
            == 1
        )
        run = (
            sessao.execute(
                sa.select(PipelineRun)
                .where(PipelineRun.job == JOB_ALERTAS)
                .order_by(PipelineRun.id.desc())
            )
            .scalars()
            .first()
        )
        assert run is not None and run.status == "sucesso"
        assert run.erros and run.erros["falhas"]
