"""Etapa 11, ciclo 11.1 — read-model do dossiê §16.1 (API FastAPI).

A API NUNCA recomputa sinal em request: serve as tabelas persistidas com as
réguas vigentes (filtro duplo versao_pipeline + vigente). A série de tom reusa
as MESMAS funções puras do job (preparar_pontos/estado_da_serie) — dedup e
identidade nunca divergem do sinal. TestClient hermético.
"""

from datetime import UTC, date, datetime

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.models import (
    CorporateEvent,
    Document,
    Extraction,
    FreDoc,
    FreFator,
    FreFatorCasamento,
    FreParDiff,
    MediaAsset,
    Promise,
    PromiseStatus,
    RedFlag,
    ToneDrift,
    ToneScore,
    Transcript,
)
from extraction.schemas import (
    AvaliacaoDimensaoLocalizada,
    ExtracaoCall,
    Participante,
    TomSpeakerLocalizado,
    TrechoCall,
)
from signals.computar_diff_fre import versao_pipeline_diff
from signals.computar_sinais import VERSAO_FONTE_PADRAO, versao_pipeline_sinais
from signals.identidade import carregar_seed_speakers

pytestmark = pytest.mark.integration

VERSAO_SINAIS_ATUAL = versao_pipeline_sinais(VERSAO_FONTE_PADRAO, carregar_seed_speakers()[0])
VERSAO_DIFF_ATUAL = versao_pipeline_diff("claude-sonnet-5")
AGORA = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)


def _cliente(banco: sa.Engine) -> TestClient:
    from api.app import criar_app
    from core.config import Settings

    return TestClient(criar_app(banco, settings=Settings()))


def _empresa(sessao: Session) -> tuple[int, int]:
    from core.models import Company

    c = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
    assert c is not None
    return c.id, c.codigo_cvm


def _call(
    sessao: Session,
    company_id: int,
    *,
    titulo: str | None,
    url: str,
    fonte: str = "youtube",
    idioma: str | None = "pt",
    origem: str = "propria",
    event_date: date | None = None,
    degradada: bool = False,
) -> int:
    ma = MediaAsset(
        company_id=company_id,
        tipo="call_video",
        fonte=fonte,
        url_origem=url,
        titulo=titulo,
        idioma=idioma,
        event_date=event_date,
        status="transcrito",
        criado_em=AGORA,
    )
    sessao.add(ma)
    sessao.flush()
    t = Transcript(
        media_asset_id=ma.id,
        origem=origem,
        modelo_transcricao="whisperx-large-v3",
        versao_pipeline="asr-v1",
        texto="t",
        segments=[],
        diarizado=True,
        fonte_degradada=degradada,
        criado_em=AGORA,
    )
    sessao.add(t)
    sessao.flush()
    return t.id


def _tone(
    sessao: Session,
    company_id: int,
    transcript_id: int,
    speaker: str,
    *,
    versao: str = VERSAO_FONTE_PADRAO,
    degradado: bool = False,
    data_evento: date | None = None,
) -> None:
    sessao.add(
        ToneScore(
            company_id=company_id,
            transcript_id=transcript_id,
            speaker=speaker,
            event_type="tri",
            dim_confianca=4,
            dim_hedging=2,
            dim_evasao=2,
            dim_especificidade=4,
            incerto=False,
            fonte_degradada=degradado,
            versao_pipeline=versao,
            data_evento=data_evento,
            data_entrega=AGORA,
            criado_em=AGORA,
        )
    )


def test_saude_lista_reguas_e_empresas_do_universo(banco: sa.Engine) -> None:
    cliente = _cliente(banco)
    saude = cliente.get("/api/saude").json()
    assert saude["ok"] is True
    assert set(saude["versoes"]) == {"sinais", "fonte", "diff", "fr"}

    empresas = cliente.get("/api/empresas").json()
    nomes = {e["nome_pregao"] for e in empresas}
    assert any("PETRO" in n or "PETRÓLEO" in n for n in nomes)
    assert {"codigo_cvm", "setor", "situacao", "na_carteira"} <= set(empresas[0])


def test_saude_expoe_cobertura_real_e_empresas_marcam_tem_calls(banco: sa.Engine) -> None:
    """ "Temos todas as empresas? Todas as fontes?" se responde NA interface,
    com contagens vindas do banco — nunca prosa estática que envelhece."""
    from decimal import Decimal

    from core.models import Financial

    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        tid = _call(sessao, company_id, titulo="Teleconferência 1T26", url="https://y/cob")
        _tone(sessao, company_id, tid, "Paulo Sousa")
        sessao.add(
            Document(
                company_id=company_id,
                protocolo_enet=900201,
                categoria="Fato Relevante",
                data_entrega=AGORA,
                versao=1,
                link_download="https://www.rad.cvm.gov.br/doc?p=900201",
                status="descoberto",
            )
        )
        sessao.add(
            Financial(
                company_id=company_id,
                doc_type="ITR",
                dt_refer=date(2026, 3, 31),
                dt_entrega=AGORA,
                versao=1,
                consolidado=True,
                demonstracao="DRE",
                moeda="BRL",
                escala_aplicada=True,
                dt_ini_exerc=date(2026, 1, 1),
                dt_fim_exerc=date(2026, 3, 31),
                coluna_df=None,
                cd_conta="3.01",
                ds_conta="Receita",
                vl_conta=Decimal("100"),
            )
        )

    cliente = _cliente(banco)
    cobertura = cliente.get("/api/saude").json()["cobertura"]
    empresas = cliente.get("/api/empresas").json()
    assert cobertura["empresas"] == len(empresas)
    assert cobertura["empresas"] > 1  # universo inteiro, não só quem tem cobertura
    assert cobertura["com_documentos"] == 1
    assert cobertura["com_balancos"] == 1
    assert cobertura["com_calls"] == 1
    por_codigo = {e["codigo_cvm"]: e for e in empresas}
    assert por_codigo[codigo]["tem_calls"] is True
    assert sum(1 for e in empresas if e["tem_calls"]) == 1


def test_dossie_cabecalho_com_situacao_ultima_atualizacao_e_disclaimer(
    banco: sa.Engine,
) -> None:
    """§16.1(1): situação cadastral da CVM + última atualização por fonte +
    o disclaimer FIXO (a MESMA string do e-mail — core/textos.py)."""
    from core.textos import DISCLAIMER

    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        sessao.add(
            Document(
                company_id=company_id,
                protocolo_enet=900101,
                categoria="Fato Relevante",
                data_entrega=datetime(2026, 7, 15, 3, 0, tzinfo=UTC),
                versao=1,
                link_download="https://www.rad.cvm.gov.br/doc?p=900101",
                status="descoberto",
            )
        )

    resposta = _cliente(banco).get(f"/api/empresas/{codigo}/dossie")
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["situacao"]
    assert corpo["ultima_atualizacao"]["documentos"] is not None
    assert corpo["disclaimer"] == DISCLAIMER

    assert _cliente(banco).get("/api/empresas/999999/dossie").status_code == 404


def test_recencia_por_fonte_no_cabecalho_e_na_saude(banco: sa.Engine) -> None:
    """Caso DIRR3: o dossiê parecia fresco com a última call de 4 meses atrás.
    A idade do dado é a do EVENTO/fonte (call de 11/03), não a da ingestão; e
    preços/insider entram no mapa de recência. A carteira ganha o 'base até'
    global via /api/saude."""
    from decimal import Decimal

    from core.models import InsiderMove, Price

    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        tid = _call(sessao, company_id, titulo="4T25", url="https://y/rec9")
        _tone(sessao, company_id, tid, "Paulo Sousa", data_evento=date(2026, 3, 11))
        sessao.add(
            Price(
                company_id=company_id,
                simbolo="TST3",
                data=date(2026, 7, 16),
                fechamento=Decimal("12.39"),
                fechamento_ajustado=Decimal("12.39"),
                volume=1000,
                fonte="yahoo",
                atualizado_em=AGORA,
            )
        )
        sessao.add(
            InsiderMove(
                company_id=company_id,
                data_referencia=date(2025, 12, 1),
                versao=1,
                data_entrega=date(2026, 1, 12),
                tipo_cargo="Controlador ou Vinculado",
                tipo_movimentacao="Venda à vista",
                tipo_operacao=None,
                tipo_ativo="Ações",
                caracteristica="ON",
                quantidade=Decimal("1000"),
                hash_linha="recencia-hash-1",
                criado_em=AGORA,
            )
        )

    corpo = _cliente(banco).get(f"/api/empresas/{codigo}/dossie").json()
    assert corpo["ultima_atualizacao"]["tom"] == "2026-03-11"  # data do evento
    assert corpo["ultima_atualizacao"]["precos"] == "2026-07-16"
    assert corpo["ultima_atualizacao"]["insider"] == "2026-01-12"  # quando o mercado soube

    saude = _cliente(banco).get("/api/saude").json()
    assert saude["base_ate"]["precos"] == "2026-07-16"
    assert saude["base_ate"]["documentos"] is None  # nenhum documento no cenário


def test_tom_serie_dedup_por_periodo_regua_vigente_e_quarentena_contada(
    banco: sa.Engine,
) -> None:
    """Captura dupla do MESMO trimestre (EN + PT) vira UM ponto (preferência
    PT — dedup do job via preparar_pontos); régua antiga não entra; transcript
    sem período vira contagem de quarentena, nunca silêncio."""
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        t_en = _call(
            sessao, company_id, titulo="1Q26 Earnings Call", url="https://y/en1", idioma="en"
        )
        t_pt = _call(sessao, company_id, titulo="Teleconferência 1T26", url="https://y/pt1")
        t_old = _call(sessao, company_id, titulo="Teleconferência 4T25", url="https://y/pt0")
        t_sem = _call(sessao, company_id, titulo="Áudio sem trimestre", url="https://y/x")
        for t in (t_en, t_pt, t_old):
            _tone(sessao, company_id, t, "Paulo Sousa")
        _tone(sessao, company_id, t_sem, "Paulo Sousa")
        # régua antiga convive no banco e NÃO pode aparecer
        _tone(sessao, company_id, t_pt, "Fantasma", versao="call-v0/antigo")

    corpo = _cliente(banco).get(f"/api/empresas/{codigo}/tom").json()
    periodos = [p["periodo"] for p in corpo["serie"]]
    assert periodos == ["2025T4", "2026T1"]  # ordenado; 1 ponto por período
    ponto_2026 = corpo["serie"][-1]
    assert ponto_2026["idioma"] == "pt"  # PT venceu o dedup
    assert ponto_2026["speaker"] == "Paulo Sousa"
    assert {"confianca", "hedging", "evasao", "especificidade"} <= set(ponto_2026)
    assert corpo["quarentenas"] == 1
    assert "Fantasma" not in {p["speaker"] for p in corpo["serie"]}
    assert corpo["estado"] in {"ok", "em_formacao", "degradado"}


def test_tom_marcadores_troca_speaker_troca_fonte_e_drift_confirmado(
    banco: sa.Engine,
) -> None:
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        t1 = _call(sessao, company_id, titulo="3T25", url="https://y/a")
        t2 = _call(
            sessao,
            company_id,
            titulo="4T25",
            url="https://y/b",
            origem="mz",
            degradada=True,
        )
        _tone(sessao, company_id, t1, "Paulo Sousa")
        _tone(sessao, company_id, t2, "Paulo Sousa", degradado=True)
        sessao.add(
            CorporateEvent(
                company_id=company_id,
                tipo="troca_porta_voz_saida",
                periodo="4T25",
                descricao="Carlos Mendes deixou a série",
                referencia="saida:carlos mendes",
                status="detectado",
                vigente=True,
                versao_pipeline=VERSAO_SINAIS_ATUAL,
                criado_em=AGORA,
            )
        )
        for dim, periodo in (("hedging", "2025T4"), ("evasao", "2022T1")):
            sessao.add(
                ToneDrift(
                    company_id=company_id,
                    transcript_id=t2,
                    speaker="Paulo Sousa",
                    cargo=None,
                    dimensao=dim,
                    periodo=periodo,
                    event_type="tri",
                    nota=4,
                    media_baseline=2.0,
                    sigma=0.5,
                    n_baseline=8,
                    tier_baseline="mesmo_tipo",
                    z=4.0,
                    threshold=2.0,
                    drift=True,
                    confirmado=True,
                    prev_transcript_id=t1,
                    ponto_incerto=False,
                    ponto_degradado=True,
                    dedup_speakers=False,
                    vigente=True,
                    versao_pipeline=VERSAO_SINAIS_ATUAL,
                    criado_em=AGORA,
                )
            )

    corpo = _cliente(banco).get(f"/api/empresas/{codigo}/tom").json()
    tipos = {m["tipo"] for m in corpo["marcadores"]}
    assert tipos == {"troca_speaker", "troca_fonte", "drift_confirmado"}
    drifts = [m for m in corpo["marcadores"] if m["tipo"] == "drift_confirmado"]
    assert any("hedging" in m["descricao"] and "Paulo Sousa" in m["descricao"] for m in drifts)
    # honestidade-3: sem "σ" fabricado (sigma tem piso/pooled, não é desvio-padrão
    # gaussiano) — o marcador fala a régua real: nota atual vs base das últimas calls
    assert all("σ" not in m["descricao"] for m in drifts)
    assert any("nota 4" in m["descricao"] and "base 2,0" in m["descricao"] for m in drifts)
    # gap-3-2: o marcador carrega a recência calculada no servidor (mesma régua do
    # placar) — o drift de 2022 NÃO é "atenção agora"; o de 2025T4 é.
    por_periodo = {m["periodo"]: m["recente"] for m in drifts}
    assert por_periodo["2025T4"] is True
    assert por_periodo["2022T1"] is False


def test_tom_detalhe_clicavel_traz_trecho_por_dimensao_e_link_com_timestamp(
    banco: sa.Engine,
) -> None:
    """§16.1: todo insight clicável abre o trecho na fonte — a citação mora no
    payload da extração; link de YouTube ganha âncora &t=."""
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        t1 = _call(sessao, company_id, titulo="1T26", url="https://www.youtube.com/watch?v=q1")
        _tone(sessao, company_id, t1, "Paulo Sousa")

        def dim(nota: int, ts: float) -> AvaliacaoDimensaoLocalizada:
            return AvaliacaoDimensaoLocalizada(
                justificativa="densidade de qualificadores",
                trecho=TrechoCall(
                    texto="esperamos, se o mercado permitir", timestamp_inicio_seg=ts
                ),
                nota=nota,
            )

        extracao = ExtracaoCall(
            participantes=[
                Participante(nome="Paulo Sousa", cargo="DP", speaker_label="SPEAKER_00")
            ],
            guidances=[],
            qa=[],
            tom_por_speaker=[
                TomSpeakerLocalizado(
                    speaker_label="SPEAKER_00",
                    confianca=dim(4, 100.0),
                    hedging=dim(2, 734.0),
                    evasao=dim(2, 200.0),
                    especificidade=dim(4, 300.0),
                )
            ],
            mencoes_alavancagem=[],
            red_flags_candidatas=[],
        )
        sessao.add(
            Extraction(
                transcript_id=t1,
                schema_type="call",
                schema_versao=1,
                versao_pipeline=VERSAO_FONTE_PADRAO,
                passada=1,
                payload=extracao.model_dump(mode="json"),
                divergencia=False,
                criado_em=AGORA,
            )
        )

    corpo = _cliente(banco).get(f"/api/empresas/{codigo}/tom/{t1}/speakers/Paulo Sousa").json()
    assert corpo["dimensoes"]["hedging"]["trecho"] == "esperamos, se o mercado permitir"
    assert corpo["dimensoes"]["hedging"]["timestamp_inicio_seg"] == 734.0
    assert corpo["link"] == "https://www.youtube.com/watch?v=q1"


def test_empresa_sem_calls_devolve_serie_vazia_sem_erro(banco: sa.Engine) -> None:
    """91/96 empresas não têm cobertura de calls — o dossiê declara, não quebra."""
    from core.models import Company

    with Session(banco) as sessao:
        codigo = (
            sessao.execute(sa.select(Company.codigo_cvm).order_by(Company.id.desc()))
            .scalars()
            .first()
        )
    corpo = _cliente(banco).get(f"/api/empresas/{codigo}/tom").json()
    assert corpo["serie"] == []
    assert corpo["estado"] == "em_formacao"


def test_promessas_com_status_atual_historico_e_evidencia_linkada(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        t1 = _call(sessao, company_id, titulo="2T24", url="https://www.youtube.com/watch?v=pr1")
        p = Promise(
            company_id=company_id,
            metrica="entregas",
            texto_original="entregar 12 mil unidades",
            transcript_origem_id=t1,
            trecho="entregar 12 mil unidades",
            timestamp_inicio_seg=90.0,
            periodo_origem="2024T2",
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=AGORA,
        )
        sessao.add(p)
        sessao.flush()
        for periodo, status in (("2024T3", "pendente"), ("2025T1", "abandonada_silenciosamente")):
            sessao.add(
                PromiseStatus(
                    promise_id=p.id,
                    periodo=periodo,
                    status=status,
                    detalhe=None,
                    vigente=True,
                    versao_pipeline=VERSAO_SINAIS_ATUAL,
                    criado_em=AGORA,
                )
            )

    corpo = _cliente(banco).get(f"/api/empresas/{codigo}/promessas").json()
    (item,) = corpo
    assert item["metrica"] == "entregas"
    assert item["status_atual"] == "abandonada_silenciosamente"
    assert [h["periodo"] for h in item["historico"]] == ["2024T3", "2025T1"]
    assert item["evidencia"]["link"] == "https://www.youtube.com/watch?v=pr1&t=90s"


def test_confronto_de_guidance_respeita_o_hoje_parametrizado(
    banco: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # api-1: promessas(hoje=X) passava X a todos os pilares MENOS ao confronto de
    # guidance, que re-derivava date.today() (look-ahead as-of + teste que passa
    # por sorte do relógio de parede). O confronto tem de usar o `hoje` recebido.
    from typing import Any

    import api.dossie as dossie_mod
    from alerts.gerar_alertas import versoes_padrao
    from api.dossie import promessas
    from core.config import Settings
    from core.models import Company, Promise, PromiseTarget

    versoes = versoes_padrao(Settings().extraction_modelo)
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        t = _call(sessao, company_id, titulo="3T20", url="https://www.youtube.com/watch?v=g1")
        p = Promise(
            company_id=company_id,
            metrica="margem bruta",
            texto_original="margem bruta entre 33% e 34%",
            transcript_origem_id=t,
            trecho="margem bruta entre 33% e 34%",
            timestamp_inicio_seg=1.0,
            periodo_origem="2020T3",
            vigente=True,
            versao_pipeline=versoes.sinais,
            criado_em=AGORA,
        )
        sessao.add(p)
        sessao.flush()
        sessao.add(
            PromiseTarget(
                promise_id=p.id,
                schema_versao=1,
                versao_pipeline=versoes.guidance,
                passada=1,
                payload={
                    "conta_mapeavel": "margem_bruta",
                    "direcao": "faixa",
                    "valor_alvo": None,
                    "valor_min": 33.0,
                    "valor_max": 34.0,
                    "unidade": "pct",
                    "periodo_alvo": "2025",
                    "justificativa": "guidance explícito",
                },
                divergencia=False,
                criado_em=AGORA,
            )
        )

    capturado: dict[str, object] = {}
    real_confrontar = dossie_mod.confrontar  # type: ignore[attr-defined]

    def espia(alvo: Any, series: Any, hoje: date, **kw: Any) -> Any:
        capturado["hoje"] = hoje
        return real_confrontar(alvo, series, hoje, **kw)

    monkeypatch.setattr(dossie_mod, "confrontar", espia)

    passado = date(2025, 6, 1)
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        promessas(sessao, company, versoes, com_confronto=True, hoje=passado)
    assert capturado["hoje"] == passado  # não o date.today() do relógio de parede


def test_guidance_datada_com_prazo_vencido_e_encerrada_nao_conta_como_viva(
    banco: sa.Engine,
) -> None:
    """A promessa de VSO "~20% em 2021" (Direcional, dita em 2020T3) NÃO segue
    aberta em 2026: prazo vencido → encerrada e fora da contagem de vivas, mesmo
    que o TEMA continue sendo citado call a call (continuidade ≠ guidance viva)."""
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        t = _call(sessao, company_id, titulo="3T20", url="https://www.youtube.com/watch?v=vso")
        p = Promise(
            company_id=company_id,
            metrica="VSO",
            texto_original="continuidade no crescimento da VSO para números mais próximos de 20%",
            transcript_origem_id=t,
            trecho="números mais próximos de 20%",
            timestamp_inicio_seg=10.0,
            periodo_origem="2020T3",
            prazo_declarado="ao longo do ano de 2021",
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=AGORA,
        )
        sessao.add(p)
        sessao.flush()
        # o TEMA segue citado até hoje (continuidade), mas o guide era de 2021
        for periodo in ("2020T3", "2025T4"):
            sessao.add(
                PromiseStatus(
                    promise_id=p.id,
                    periodo=periodo,
                    status="pendente",
                    detalhe=None,
                    vigente=True,
                    versao_pipeline=VERSAO_SINAIS_ATUAL,
                    criado_em=AGORA,
                )
            )

    corpo = _cliente(banco).get(f"/api/empresas/{codigo}/promessas").json()
    (item,) = corpo
    assert item["vencida"] is True
    assert item["prazo_fim"] == "2021-12-31"
    # e não infla a contagem de promessas vivas do cabeçalho
    cab = _cliente(banco).get(f"/api/empresas/{codigo}/dossie").json()
    assert cab["contagens"]["promessas_vivas"] == 0


def test_faxina_flags_recentes_e_promessas_adormecidas(banco: sa.Engine) -> None:
    """Evento antigo não é pendência: flag aberta há ~2 anos fica histórica
    (recente=False) e fora da contagem de topo; promessa sem menção nos últimos
    4 trimestres da empresa fica adormecida. Read-model apenas — o dado (§13)
    não muda: red_flags_ativas continua contando a semântica do banco."""
    from datetime import timedelta

    hoje = datetime.now(UTC).date()
    ano_antigo = str(hoje.year - 2)
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        t = _call(sessao, company_id, titulo="Teleconferência 1T26", url="https://y/fx1")
        sessao.add(
            RedFlag(
                company_id=company_id,
                tipo="mudanca_fator_risco",
                severidade="media",
                transcript_origem_id=t,
                trecho="risco velho",
                referencia=f"{ano_antigo}:x",
                ativa=True,
                periodo_abertura=ano_antigo,
                vigente=True,
                versao_pipeline=VERSAO_DIFF_ATUAL,
                criado_em=AGORA,
            )
        )
        sessao.add(
            RedFlag(
                company_id=company_id,
                tipo="troca_auditor",
                severidade="alta",
                transcript_origem_id=t,
                trecho="troca agora",
                referencia="aud:1",
                ativa=True,
                periodo_abertura=f"{hoje.year}T1",
                data_abertura=hoje - timedelta(days=30),
                vigente=True,
                versao_pipeline=VERSAO_SINAIS_ATUAL,
                criado_em=AGORA,
            )
        )
        viva = Promise(
            company_id=company_id,
            metrica="viva",
            texto_original="x",
            transcript_origem_id=t,
            trecho="x",
            timestamp_inicio_seg=1.0,
            periodo_origem="2025T3",
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=AGORA,
        )
        adormecida = Promise(
            company_id=company_id,
            metrica="adormecida",
            texto_original="y",
            transcript_origem_id=t,
            trecho="y",
            timestamp_inicio_seg=2.0,
            periodo_origem="2023T1",
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=AGORA,
        )
        sessao.add_all([viva, adormecida])
        sessao.flush()
        for promessa, periodo in ((viva, "2026T1"), (adormecida, "2023T2")):
            sessao.add(
                PromiseStatus(
                    promise_id=promessa.id,
                    periodo=periodo,
                    status="pendente",
                    detalhe=None,
                    vigente=True,
                    versao_pipeline=VERSAO_SINAIS_ATUAL,
                    criado_em=AGORA,
                )
            )

    cliente = _cliente(banco)
    flags = {f["tipo"]: f for f in cliente.get(f"/api/empresas/{codigo}/red-flags").json()}
    assert flags["troca_auditor"]["recente"] is True
    assert flags["mudanca_fator_risco"]["recente"] is False
    # rótulo HUMANO servido para todo tipo (o front não deve exibir enum cru):
    # reusa o dicionário curado dos alertas (core/textos.py)
    assert flags["troca_auditor"]["resumo"] == "troca de auditor independente"

    promessas = {p["metrica"]: p for p in cliente.get(f"/api/empresas/{codigo}/promessas").json()}
    assert promessas["viva"]["dormente"] is False
    assert promessas["adormecida"]["dormente"] is True

    contagens = cliente.get(f"/api/empresas/{codigo}/dossie").json()["contagens"]
    assert contagens["red_flags_recentes"] == 1  # só a troca de auditor
    assert contagens["red_flags_ativas"] == 2  # semântica do banco intocada
    assert contagens["promessas_vivas"] == 1
    assert contagens["promessas_vigentes"] == 2


def test_red_flags_ativas_com_fallback_de_periodo_e_link_por_origem(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        fre = FreDoc(
            company_id=company_id,
            dt_refer=date(2024, 12, 31),
            versao=1,
            id_doc=888001,
            dt_receb=datetime(2026, 7, 10, 12, 0, tzinfo=UTC),
            link_download="https://www.rad.cvm.gov.br/fre?d=888001",
            status="parseado",
            criado_em=AGORA,
        )
        sessao.add(fre)
        sessao.flush()
        sessao.add(
            RedFlag(
                company_id=company_id,
                tipo="mudanca_fator_risco",
                severidade="media",
                fre_doc_origem_id=fre.id,
                trecho="[2025] risco novo…",
                referencia="2024->2025:beef",
                ativa=True,
                periodo_abertura="2025",
                vigente=True,
                versao_pipeline=VERSAO_DIFF_ATUAL,
                criado_em=AGORA,
            )
        )
        sessao.add(
            RedFlag(
                company_id=company_id,
                tipo="promessa_abandonada",
                severidade="alta",
                transcript_origem_id=_call(sessao, company_id, titulo="1T25", url="https://y/fr2"),
                trecho="meta sumiu",
                referencia="margem",
                ativa=False,  # resolvida: só aparece sem ?ativas=1
                periodo_abertura="2025T1",
                periodo_resolucao="2025T3",
                vigente=True,
                versao_pipeline=VERSAO_SINAIS_ATUAL,
                criado_em=AGORA,
            )
        )

    cliente = _cliente(banco)
    ativas = cliente.get(f"/api/empresas/{codigo}/red-flags", params={"ativas": 1}).json()
    (flag,) = ativas
    assert flag["tipo"] == "mudanca_fator_risco"
    assert flag["quando"] == "2025"  # fallback: sem data_abertura, mostra período
    assert flag["link"] == "https://www.rad.cvm.gov.br/fre?d=888001"

    todas = cliente.get(f"/api/empresas/{codigo}/red-flags").json()
    assert {f["tipo"] for f in todas} == {"mudanca_fator_risco", "promessa_abandonada"}


def test_red_flag_de_fre_ganha_manchete_com_titulo_e_o_que_mudou(banco: sa.Engine) -> None:
    """Eventos legíveis: a flag de FRE mostra 'Fator de risco novo: <título>',
    não o hunk cru — título e status recuperados dos fatores já persistidos."""
    hash16 = "beefbeefbeefbeef"
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        doc_a = FreDoc(
            company_id=company_id,
            dt_refer=date(2023, 12, 31),
            versao=1,
            id_doc=990023,
            dt_receb=datetime(2025, 5, 1, 12, 0, tzinfo=UTC),
            link_download="https://www.rad.cvm.gov.br/fre?d=990023",
            status="parseado",
            criado_em=AGORA,
        )
        doc_b = FreDoc(
            company_id=company_id,
            dt_refer=date(2024, 12, 31),
            versao=1,
            id_doc=990024,
            dt_receb=datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
            link_download="https://www.rad.cvm.gov.br/fre?d=990024",
            status="parseado",
            criado_em=AGORA,
        )
        sessao.add_all([doc_a, doc_b])
        sessao.flush()
        fator = FreFator(
            fre_doc_id=doc_b.id,
            secao="4.1",
            bucket="fator",
            categoria="Riscos de mercado",
            titulo="Endividamento e alavancagem",
            corpo="A companhia possui endividamento relevante...",
            hash="h" * 40,
            hash_mascarado=hash16 + "0" * 24,
            ordem=3,
            offset_inicio=0,
            offset_fim=100,
            parser_versao="p1",
            criado_em=AGORA,
        )
        sessao.add(fator)
        sessao.flush()
        par = FreParDiff(
            company_id=company_id,
            ano_a=2023,
            ano_b=2024,
            fre_doc_a_id=doc_a.id,
            fre_doc_b_id=doc_b.id,
            versao_a=1,
            versao_b=1,
            parser_versao="p1",
            matcher_versao="m1",
            status="ok",
            vigente=True,
            versao_pipeline=VERSAO_DIFF_ATUAL,
            criado_em=AGORA,
        )
        sessao.add(par)
        sessao.flush()
        sessao.add(
            FreFatorCasamento(
                par_id=par.id,
                fator_b_id=fator.id,
                status="novo",
                mudanca_categoria=False,
                vigente=True,
                criado_em=AGORA,
            )
        )
        sessao.add(
            RedFlag(
                company_id=company_id,
                tipo="mudanca_fator_risco",
                severidade="media",
                fre_doc_origem_id=doc_b.id,
                trecho="a companhia possui endividamento relevante…",
                referencia=f"2023->2024:{hash16}",
                ativa=True,
                periodo_abertura="2024",
                vigente=True,
                versao_pipeline=VERSAO_DIFF_ATUAL,
                criado_em=AGORA,
            )
        )

    cliente = _cliente(banco)
    (flag,) = cliente.get(f"/api/empresas/{codigo}/red-flags").json()
    assert flag["resumo"] == "Fator de risco novo: Endividamento e alavancagem"
    assert flag["trecho"]  # a evidência literal continua disponível


def test_documentos_filtra_pagina_e_expoe_cadeia_de_versoes_e_fre(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        docs = []
        for i, (categoria, assunto) in enumerate(
            [
                ("Fato Relevante", "Aquisição da unidade X"),
                ("Fato Relevante", "Guidance 2026"),
                ("Comunicado ao Mercado", "Esclarecimento sobre notícia"),
            ]
        ):
            d = Document(
                company_id=company_id,
                protocolo_enet=910000 + i,
                categoria=categoria,
                assunto=assunto,
                data_entrega=datetime(2026, 7, 10 + i, 3, 0, tzinfo=UTC),
                versao=1,
                link_download=f"https://rad/doc{i}",
                status="descoberto",
            )
            sessao.add(d)
            docs.append(d)
        sessao.flush()
        docs[0].substituido_por_id = docs[1].id  # cadeia de versão visível
        sessao.add(
            FreDoc(
                company_id=company_id,
                dt_refer=date(2025, 12, 31),
                versao=3,
                id_doc=888002,
                dt_receb=datetime(2026, 7, 14, 12, 0, tzinfo=UTC),
                link_download="https://rad/fre2",
                status="parseado",
                criado_em=AGORA,
            )
        )

    cliente = _cliente(banco)
    pagina = cliente.get(f"/api/empresas/{codigo}/documentos").json()
    assert pagina["total"] == 4  # 3 IPE + 1 FRE na mesma linha do tempo
    categorias = {i["categoria"] for i in pagina["itens"]}
    assert "FRE" in categorias
    substituido = next(i for i in pagina["itens"] if i["assunto"] == "Aquisição da unidade X")
    assert substituido["substituido"] is True

    so_fr = cliente.get(
        f"/api/empresas/{codigo}/documentos", params={"categoria": "Fato Relevante"}
    ).json()
    assert so_fr["total"] == 2
    busca = cliente.get(f"/api/empresas/{codigo}/documentos", params={"q": "guidance"}).json()
    assert busca["total"] == 1 and busca["itens"][0]["assunto"] == "Guidance 2026"


def test_app_serve_spa_com_fallback_quando_dist_existe(banco: sa.Engine, tmp_path: object) -> None:
    """Build do web/ servido pelo próprio FastAPI: rota profunda desconhecida
    devolve o index.html (SPA), mas /api continua API."""
    from pathlib import Path

    from api.app import criar_app
    from core.config import Settings

    dist = Path(str(tmp_path)) / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body>analista-spa</body></html>", encoding="utf-8")
    app = criar_app(banco, settings=Settings(), dist_dir=dist)
    cliente = TestClient(app)
    assert "analista-spa" in cliente.get("/empresas/9512").text
    assert cliente.get("/api/saude").json()["ok"] is True


def test_spa_nao_serve_arquivo_fora_do_dist(banco: sa.Engine, tmp_path: object) -> None:
    # gap-3-3: o fallback SPA fazia `dist / caminho` sem contenção — um cliente que
    # não normaliza `..` (curl --path-as-is /../segredo.txt) lia arquivo fora de
    # web/dist. A rota nunca pode servir nada fora da raiz do build.
    from pathlib import Path

    from api.app import criar_app
    from core.config import Settings

    base = Path(str(tmp_path))
    segredo = base / "segredo.txt"
    segredo.write_text("ANTHROPIC_API_KEY=nao-vaze-isto", encoding="utf-8")
    dist = base / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>analista-spa</html>", encoding="utf-8")
    (dist / "app.js").write_text("console.log('ok')", encoding="utf-8")

    cliente = TestClient(criar_app(banco, settings=Settings(), dist_dir=dist))
    # arquivo legítimo dentro do dist continua servido
    assert cliente.get("/app.js").text == "console.log('ok')"
    # travessia para fora do dist NÃO vaza o segredo — cai no fallback do index.
    # dots percent-encoded (%2e%2e): o httpx não normaliza no cliente e o servidor
    # decodifica para `..` (o vetor real do curl --path-as-is).
    vazou = cliente.get("/%2e%2e/segredo.txt")
    assert "nao-vaze-isto" not in vazou.text
    assert "analista-spa" in vazou.text
