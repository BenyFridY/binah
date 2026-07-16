"""P3.2 — Placar Binah v0: score determinístico com breakdown explicável.

O placar É a soma dos descontos (filosofia da citação §7.1): empresa limpa
vale 100; cada sinal RECENTE (12 meses; FR material: 90 dias) desconta pontos
com o achado ao lado. Pesos v0 EM CALIBRAÇÃO — a distribuição nas 96 empresas
reais é apresentada ao Beny antes de fixar (mesma disciplina do limiar
insider = P90 real).
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.models import (
    Company,
    Document,
    Extraction,
    InsiderMove,
    MediaAsset,
    Promise,
    PromiseStatus,
    RedFlag,
    ToneDrift,
    Transcript,
)
from extraction.fato_relevante import SCHEMA_TYPE_FR, SCHEMA_VERSAO_FR
from extraction.fato_relevante import versao_pipeline as versao_pipeline_fr
from extraction.schemas import ExtracaoFatoRelevante, Materialidade, Trecho
from signals.computar_diff_fre import versao_pipeline_diff
from signals.computar_sinais import VERSAO_FONTE_PADRAO, versao_pipeline_sinais
from signals.identidade import carregar_seed_speakers
from signals.placar import (
    CAP_FR_MATERIAIS,
    CAP_INSIDER_MESES,
    PESO_FR_MATERIAL,
    PESO_INSIDER_VENDA,
    PESO_PROMESSA_ABANDONADA,
    PESO_TOM_DRIFT,
    PESOS_RED_FLAG,
    Desconto,
    calcular_placar,
)

pytestmark = pytest.mark.integration

VERSAO_SINAIS_ATUAL = versao_pipeline_sinais(VERSAO_FONTE_PADRAO, carregar_seed_speakers()[0])
VERSAO_DIFF_ATUAL = versao_pipeline_diff("claude-sonnet-5")
VERSAO_FR_ATUAL = versao_pipeline_fr("claude-sonnet-5")
AGORA = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)
HOJE = date(2026, 7, 16)
_contador = 0


# ---------------------------------------------------------------------------
# função pura
# ---------------------------------------------------------------------------


def test_empresa_limpa_vale_100() -> None:
    placar = calcular_placar([])
    assert placar.valor == 100
    assert placar.descontos == ()


def test_breakdown_fecha_com_o_total() -> None:
    descontos = [
        Desconto("tom_drift", "piora de hedging", "2026T1", -PESO_TOM_DRIFT),
        Desconto("red_flag", "troca de auditor", "2026-06-01", -PESOS_RED_FLAG["alta"]),
    ]
    placar = calcular_placar(descontos)
    assert placar.valor == 100 + sum(d.pontos for d in descontos)
    assert placar.valor == 100 - PESO_TOM_DRIFT - PESOS_RED_FLAG["alta"]


def test_placar_tem_piso_zero() -> None:
    descontos = [Desconto("red_flag", f"flag {i}", "2026T1", -15) for i in range(10)]
    assert calcular_placar(descontos).valor == 0


# ---------------------------------------------------------------------------
# coleta dos descontos (seeds nos padrões dos testes de dossiê/alertas)
# ---------------------------------------------------------------------------


def _empresa(sessao: Session) -> tuple[int, int]:
    empresa = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
    assert empresa is not None
    return empresa.id, empresa.codigo_cvm


def _call(sessao: Session, company_id: int, *, titulo: str, url: str) -> int:
    ma = MediaAsset(
        company_id=company_id,
        tipo="call_video",
        fonte="youtube",
        url_origem=url,
        titulo=titulo,
        idioma="pt",
        event_date=None,
        status="transcrito",
        criado_em=AGORA,
    )
    sessao.add(ma)
    sessao.flush()
    t = Transcript(
        media_asset_id=ma.id,
        origem="propria",
        modelo_transcricao="whisperx-large-v3",
        versao_pipeline="asr-v1",
        texto="t",
        segments=[],
        diarizado=True,
        fonte_degradada=False,
        criado_em=AGORA,
    )
    sessao.add(t)
    sessao.flush()
    return t.id


def _drift(
    sessao: Session,
    company_id: int,
    transcript_id: int,
    *,
    speaker: str,
    periodo: str,
    dimensao: str = "hedging",
) -> None:
    sessao.add(
        ToneDrift(
            company_id=company_id,
            transcript_id=transcript_id,
            speaker=speaker,
            cargo=None,
            dimensao=dimensao,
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
            prev_transcript_id=None,
            ponto_incerto=False,
            ponto_degradado=False,
            dedup_speakers=False,
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=AGORA,
        )
    )


def _promessa_abandonada(
    sessao: Session,
    company_id: int,
    transcript_id: int,
    *,
    metrica: str,
    periodo_origem: str,
    periodo_abandono: str,
) -> None:
    p = Promise(
        company_id=company_id,
        metrica=metrica,
        texto_original=f"meta de {metrica}",
        transcript_origem_id=transcript_id,
        trecho=f"meta de {metrica}",
        timestamp_inicio_seg=1.0,
        periodo_origem=periodo_origem,
        vigente=True,
        versao_pipeline=VERSAO_SINAIS_ATUAL,
        criado_em=AGORA,
    )
    sessao.add(p)
    sessao.flush()
    sessao.add(
        PromiseStatus(
            promise_id=p.id,
            periodo=periodo_abandono,
            status="abandonada_silenciosamente",
            detalhe=None,
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_ATUAL,
            criado_em=AGORA,
        )
    )


def _mov(
    sessao: Session,
    company_id: int,
    *,
    mes: date,
    tipo: str,
    quantidade: str,
    cargo: str = "Diretor ou Vinculado",
) -> None:
    global _contador
    _contador += 1
    sessao.add(
        InsiderMove(
            company_id=company_id,
            data_referencia=mes,
            versao=1,
            data_entrega=None,
            tipo_cargo=cargo,
            tipo_movimentacao=tipo,
            tipo_operacao=None,
            tipo_ativo="Ações",
            caracteristica="ON",
            quantidade=Decimal(quantidade),
            hash_linha=f"placar-hash-{_contador}",
            criado_em=AGORA,
        )
    )


def _venda_relevante(sessao: Session, company_id: int, mes: date) -> None:
    _mov(sessao, company_id, mes=mes, tipo="Saldo Inicial", quantidade="10000")
    _mov(sessao, company_id, mes=mes, tipo="Venda à vista", quantidade="2500")  # 25% >= P90


def _fr_material(
    sessao: Session, company_id: int, *, protocolo: int, data_entrega: datetime, nivel: str = "alta"
) -> None:
    doc = Document(
        company_id=company_id,
        protocolo_enet=protocolo,
        categoria="Fato Relevante",
        data_entrega=data_entrega,
        versao=1,
        link_download=f"https://rad.cvm.gov.br/?p={protocolo}",
        status="extraido",
    )
    sessao.add(doc)
    sessao.flush()
    extracao = ExtracaoFatoRelevante(
        tipo_evento="ma",
        resumo="Aquisição de participação societária relevante.",
        materialidade=Materialidade(nivel=nivel, justificativa="porte relevante"),
        entidades=["Contraparte S.A."],
        trecho_chave=Trecho(texto="celebrou contrato de compra e venda", pagina=1),
    )
    sessao.add(
        Extraction(
            document_id=doc.id,
            schema_type=SCHEMA_TYPE_FR,
            schema_versao=SCHEMA_VERSAO_FR,
            versao_pipeline=VERSAO_FR_ATUAL,
            passada=1,
            payload=extracao.model_dump(mode="json"),
            divergencia=False,
            criado_em=AGORA,
        )
    )


def _descontos(banco: sa.Engine, company_id: int) -> list[Desconto]:
    from alerts.gerar_alertas import versoes_padrao
    from api.placar import descontos_da_empresa
    from core.config import Settings

    versoes = versoes_padrao(Settings().extraction_modelo)
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        return descontos_da_empresa(sessao, company, versoes, hoje=HOJE)


def test_drift_recente_desconta_uma_vez_por_periodo_e_dimensao(banco: sa.Engine) -> None:
    """Dois speakers no MESMO tri/dimensão = 1 desconto (o episódio é um só);
    drift de 2 anos atrás não é pendência de hoje."""
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        t = _call(sessao, company_id, titulo="1T26", url="https://y/pl1")
        _drift(sessao, company_id, t, speaker="Paulo Sousa", periodo="2026T1")
        _drift(sessao, company_id, t, speaker="Ana Lima", periodo="2026T1")
        t_antigo = _call(sessao, company_id, titulo="2T24", url="https://y/pl2")
        _drift(sessao, company_id, t_antigo, speaker="Paulo Sousa", periodo="2024T2")
    descontos = _descontos(banco, company_id)
    drifts = [d for d in descontos if d.tipo == "tom_drift"]
    assert len(drifts) == 1
    assert drifts[0].pontos == -PESO_TOM_DRIFT
    assert drifts[0].quando == "2026T1"


def test_promessa_abandonada_viva_desconta_e_dormente_nao(banco: sa.Engine) -> None:
    """Abandono recente desconta; promessa velha sem menção há 4+ tris (contra
    o relógio da empresa) está adormecida — não é pendência do placar."""
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        t = _call(sessao, company_id, titulo="1T26", url="https://y/pl3")
        _promessa_abandonada(
            sessao,
            company_id,
            t,
            metrica="margem",
            periodo_origem="2025T3",
            periodo_abandono="2026T1",
        )
        _promessa_abandonada(
            sessao,
            company_id,
            t,
            metrica="capex",
            periodo_origem="2023T1",
            periodo_abandono="2023T2",
        )
    descontos = _descontos(banco, company_id)
    promessas = [d for d in descontos if d.tipo == "promessa_abandonada"]
    assert len(promessas) == 1
    assert promessas[0].pontos == -PESO_PROMESSA_ABANDONADA
    assert "margem" in promessas[0].descricao


def test_red_flag_recente_por_severidade_sem_contar_promessa_duas_vezes(
    banco: sa.Engine,
) -> None:
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        t = _call(sessao, company_id, titulo="1T26", url="https://y/pl4")
        sessao.add(
            RedFlag(
                company_id=company_id,
                tipo="troca_auditor",
                severidade="alta",
                transcript_origem_id=t,
                trecho="trocou o auditor",
                referencia="aud:1",
                ativa=True,
                periodo_abertura="2026T2",
                data_abertura=HOJE - timedelta(days=30),
                vigente=True,
                versao_pipeline=VERSAO_SINAIS_ATUAL,
                criado_em=AGORA,
            )
        )
        sessao.add(  # antiga: evento de 2 anos atrás, não pendência de hoje
            RedFlag(
                company_id=company_id,
                tipo="mudanca_fator_risco",
                severidade="media",
                transcript_origem_id=t,
                trecho="risco velho",
                referencia="2024:x",
                ativa=True,
                periodo_abertura="2024",
                vigente=True,
                versao_pipeline=VERSAO_DIFF_ATUAL,
                criado_em=AGORA,
            )
        )
        sessao.add(  # flag-espelho de promessa: o desconto vem do bucket de promessas
            RedFlag(
                company_id=company_id,
                tipo="promessa_abandonada",
                severidade="alta",
                transcript_origem_id=t,
                trecho="meta sumiu",
                referencia="margem",
                ativa=True,
                periodo_abertura="2026T1",
                vigente=True,
                versao_pipeline=VERSAO_SINAIS_ATUAL,
                criado_em=AGORA,
            )
        )
    descontos = _descontos(banco, company_id)
    flags = [d for d in descontos if d.tipo == "red_flag"]
    assert len(flags) == 1
    assert flags[0].pontos == -PESOS_RED_FLAG["alta"]
    assert "troca_auditor" in flags[0].descricao or "auditor" in flags[0].descricao


def test_mudancas_de_fator_de_risco_do_mesmo_fre_contam_uma_vez(banco: sa.Engine) -> None:
    """A entrega anual do FRE muda N fatores de risco de uma vez — é UM evento,
    não N pendências (a faxina e o estudo P1 já mostraram: sazonal, não
    direcional). Sem agrupar, um FRE zera o placar de qualquer empresa."""
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        t = _call(sessao, company_id, titulo="1T26", url="https://y/pl5")
        for indice in range(3):
            sessao.add(
                RedFlag(
                    company_id=company_id,
                    tipo="mudanca_fator_risco",
                    severidade="media",
                    transcript_origem_id=t,
                    trecho=f"risco {indice}",
                    referencia=f"2025->2026:{indice}",
                    ativa=True,
                    periodo_abertura="2026",
                    data_abertura=HOJE - timedelta(days=60),
                    vigente=True,
                    versao_pipeline=VERSAO_DIFF_ATUAL,
                    criado_em=AGORA,
                )
            )
    descontos = _descontos(banco, company_id)
    flags = [d for d in descontos if d.tipo == "red_flag"]
    assert len(flags) == 1
    assert flags[0].pontos == -PESOS_RED_FLAG["media"]
    assert "3" in flags[0].descricao  # a contagem é declarada, nunca escondida


def test_insider_vendas_relevantes_com_cap_explicito(banco: sa.Engine) -> None:
    """4 meses de venda relevante na janela → só CAP descontam, e o corte é
    DECLARADO no breakdown (no silent caps); mês de 2 anos atrás não conta."""
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        for mes in (date(2026, 3, 1), date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)):
            _venda_relevante(sessao, company_id, mes)
        _venda_relevante(sessao, company_id, date(2024, 5, 1))
    descontos = _descontos(banco, company_id)
    vendas = [d for d in descontos if d.tipo == "insider_venda"]
    assert len(vendas) == CAP_INSIDER_MESES
    assert all(v.pontos == -PESO_INSIDER_VENDA for v in vendas)
    assert any("outros" in v.descricao for v in vendas)  # o excedente é declarado


def test_fr_material_so_na_janela_de_90_dias(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        _fr_material(sessao, company_id, protocolo=910001, data_entrega=AGORA - timedelta(days=10))
        _fr_material(sessao, company_id, protocolo=910002, data_entrega=AGORA - timedelta(days=200))
        _fr_material(
            sessao,
            company_id,
            protocolo=910003,
            data_entrega=AGORA - timedelta(days=5),
            nivel="media",
        )
    descontos = _descontos(banco, company_id)
    frs = [d for d in descontos if d.tipo == "fato_relevante"]
    assert len(frs) == 1
    assert frs[0].pontos == -PESO_FR_MATERIAL
    assert CAP_FR_MATERIAIS >= 1  # constante existe e é positiva (usada no corte)


def test_endpoint_placar_e_ranking(banco: sa.Engine) -> None:
    from api.app import criar_app
    from core.config import Settings

    with Session(banco) as sessao, sessao.begin():
        company_id, codigo = _empresa(sessao)
        t = _call(sessao, company_id, titulo="1T26", url="https://y/pl9")
        _drift(sessao, company_id, t, speaker="Paulo Sousa", periodo="2026T1")

    cliente = TestClient(criar_app(banco, settings=Settings()))
    corpo = cliente.get(f"/api/empresas/{codigo}/placar").json()
    assert corpo["valor"] == 100 - PESO_TOM_DRIFT
    assert len(corpo["descontos"]) == 1
    assert corpo["descontos"][0]["tipo"] == "tom_drift"
    assert corpo["nota"]

    ranking = cliente.get("/api/placares").json()
    por_codigo = {item["codigo_cvm"]: item["valor"] for item in ranking}
    assert por_codigo[codigo] == 100 - PESO_TOM_DRIFT
    assert len(ranking) >= 2  # universo de teste inteiro, empresa limpa = 100
    assert set(por_codigo.values()) <= {100, 100 - PESO_TOM_DRIFT}
