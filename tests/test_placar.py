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
    Financial,
    FinancialDerived,
    InsiderMove,
    MediaAsset,
    Promise,
    PromiseStatus,
    PromiseTarget,
    RedFlag,
    ToneDrift,
    ToneScore,
    Transcript,
)
from extraction.fato_relevante import SCHEMA_TYPE_FR, SCHEMA_VERSAO_FR
from extraction.fato_relevante import versao_pipeline as versao_pipeline_fr
from extraction.guidance import versao_pipeline_guidance
from extraction.schemas import ExtracaoFatoRelevante, Materialidade, Trecho
from signals.computar_diff_fre import versao_pipeline_diff
from signals.computar_sinais import VERSAO_FONTE_PADRAO, versao_pipeline_sinais
from signals.identidade import carregar_seed_speakers
from signals.placar import (
    CAP_FR_MATERIAIS,
    CAP_INSIDER_MESES,
    PESO_FATOR_RISCO_FRE,
    PESO_FR_MATERIAL,
    PESO_GUIDANCE_ESTOURADA,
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
VERSAO_GUIDANCE_ATUAL = versao_pipeline_guidance("claude-sonnet-5")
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


def _call(
    sessao: Session, company_id: int, *, titulo: str, url: str, event_date: date | None = None
) -> int:
    ma = MediaAsset(
        company_id=company_id,
        tipo="call_video",
        fonte="youtube",
        url_origem=url,
        titulo=titulo,
        idioma="pt",
        event_date=event_date,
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


def _tone(
    sessao: Session,
    company_id: int,
    transcript_id: int,
    speaker: str,
    *,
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
            fonte_degradada=False,
            versao_pipeline=VERSAO_FONTE_PADRAO,
            data_evento=data_evento,
            data_entrega=AGORA,
            criado_em=AGORA,
        )
    )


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
    data_entrega: date | None = None,
) -> None:
    global _contador
    _contador += 1
    sessao.add(
        InsiderMove(
            company_id=company_id,
            data_referencia=mes,
            versao=1,
            data_entrega=data_entrega,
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


def _venda_relevante(sessao: Session, company_id: int, mes: date, *, saldo: str = "10000") -> None:
    _mov(sessao, company_id, mes=mes, tipo="Saldo Inicial", quantidade=saldo)
    _mov(sessao, company_id, mes=mes, tipo="Venda à vista", quantidade="2500")  # >= 20% (P90)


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


def _descontos(banco: sa.Engine, company_id: int, hoje: date = HOJE) -> list[Desconto]:
    from alerts.gerar_alertas import versoes_padrao
    from api.placar import descontos_da_empresa
    from core.config import Settings

    versoes = versoes_padrao(Settings().extraction_modelo)
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        return descontos_da_empresa(sessao, company, versoes, hoje=hoje)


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


def test_insider_pesa_mais_que_diff_de_fre() -> None:
    """A lição do estudo de evento travada em teste: o insider vendendo (queda
    anormal clara, N=184) NUNCA pode voltar a pesar menos que um diff de FRE
    (CAR +1,93%, não-direcional). A inversão do v0 não se repete."""
    assert PESO_INSIDER_VENDA > PESO_FATOR_RISCO_FRE
    assert PESOS_RED_FLAG["media"] < PESO_INSIDER_VENDA


def test_diff_de_fre_vira_token_declarado(banco: sa.Engine) -> None:
    """A entrega anual do FRE muda N fatores de risco de uma vez — é UM evento,
    não N pendências, e o estudo de evento mostrou que essa classe é não-
    direcional (CAR +1,93%). No v1 o desconto vira TOKEN (PESO_FATOR_RISCO_FRE),
    distinto dos red flags discretos de governança, com a contagem declarada."""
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
    assert flags[0].pontos == -PESO_FATOR_RISCO_FRE  # token, não o peso de governança
    assert "3" in flags[0].descricao  # a contagem é declarada, nunca escondida
    assert "não" in flags[0].descricao  # "atenção, não sinal direcional"


def test_insider_vendas_relevantes_com_cap_explicito(banco: sa.Engine) -> None:
    """4 meses de venda relevante na janela → só CAP descontam, e o corte é
    DECLARADO no breakdown (no silent caps); mês de 2 anos atrás não conta."""
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        # saldos decrescem venda a venda — a guarda de consistência do saldo
        # (caso DIRR3) exige meses consecutivos que conciliem entre si
        for mes, saldo in (
            (date(2026, 3, 1), "10000"),
            (date(2026, 4, 1), "7500"),
            (date(2026, 5, 1), "5000"),
            (date(2026, 6, 1), "2500"),
        ):
            _venda_relevante(sessao, company_id, mes, saldo=saldo)
        _venda_relevante(sessao, company_id, date(2024, 5, 1))
    descontos = _descontos(banco, company_id)
    vendas = [d for d in descontos if d.tipo == "insider_venda"]
    assert len(vendas) == CAP_INSIDER_MESES
    assert all(v.pontos == -PESO_INSIDER_VENDA for v in vendas)
    assert any("outros" in v.descricao for v in vendas)  # o excedente é declarado


def test_insider_conta_meses_nao_par_mes_cargo(banco: sa.Engine) -> None:
    """gap-2-3: um mês com Diretoria E Conselho vendendo relevante é UM mês (um
    desconto da mais severa), não dois — CAP_INSIDER_MESES e o texto '+N outros
    meses' contam MESES-calendário, não pares (mês, cargo)."""
    from api.placar import _descontos_insiders

    mes = date(2026, 3, 1)
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        for cargo, qtd in (
            ("Diretor ou Vinculado", "2500"),  # 25%
            ("Conselho de Administração ou Vinculado", "3000"),  # 30% (mais severa)
        ):
            _mov(sessao, company_id, mes=mes, tipo="Saldo Inicial", quantidade="10000", cargo=cargo)
            _mov(sessao, company_id, mes=mes, tipo="Venda à vista", quantidade=qtd, cargo=cargo)
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        vendas = _descontos_insiders(sessao, company, hoje=date(2026, 4, 1))
    assert len(vendas) == 1  # UM mês -> um desconto (antes: 2)
    assert vendas[0].pontos == -PESO_INSIDER_VENDA
    assert "30%" in vendas[0].descricao  # a mais severa do mês vence (Conselho 30%)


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


# ---------------------------------------------------------------------------
# guidance estourada (P-Placar-v1a) — números REAIS da Direcional 2025:
# margem bruta 1.722.417 / receita 4.343.008 = 39,66%; a promessa era 33-34%.
# ---------------------------------------------------------------------------

_RECEITA_2025 = {
    (2025, 1): Decimal(894132000),
    (2025, 2): Decimal(1065210000),
    (2025, 3): Decimal(1157823000),
    (2025, 4): Decimal(1225843000),
}
_LUCRO_BRUTO_2025 = {
    (2025, 1): Decimal(345281000),
    (2025, 2): Decimal(414228000),
    (2025, 3): Decimal(463800000),
    (2025, 4): Decimal(499108000),
}


def _guidance_estourada_margem_bruta(sessao: Session, company_id: int) -> None:
    """Semeia margem bruta prometida 33-34% em 2025 e o realizado real (39,66%),
    de modo que o confronto determinístico dê 'estourada' — o insumo do desconto."""
    t = _call(sessao, company_id, titulo="3T20", url="https://y/guid")
    promessa = Promise(
        company_id=company_id,
        metrica="margem bruta",
        texto_original="margem bruta entre 33% e 34% em 2025",
        transcript_origem_id=t,
        trecho="margem bruta entre 33% e 34%",
        timestamp_inicio_seg=1.0,
        periodo_origem="2020T3",
        vigente=True,
        versao_pipeline=VERSAO_SINAIS_ATUAL,
        criado_em=AGORA,
    )
    sessao.add(promessa)
    sessao.flush()
    payload = {
        "conta_mapeavel": "margem_bruta",
        "direcao": "faixa",
        "valor_alvo": None,
        "valor_min": 33.0,
        "valor_max": 34.0,
        "unidade": "pct",
        "periodo_alvo": "2025",
        "justificativa": "guidance explícito",
    }
    for passada in (1, 2):
        sessao.add(
            PromiseTarget(
                promise_id=promessa.id,
                schema_versao=1,
                versao_pipeline=VERSAO_GUIDANCE_ATUAL,
                passada=passada,
                payload=payload,
                divergencia=False,
                criado_em=AGORA,
            )
        )
    entrega = datetime(2026, 5, 1, tzinfo=UTC)
    for (ano, tri), receita in _RECEITA_2025.items():
        if tri == 4:  # o 4T vem derivado (DFP - 9M), como no dado real
            continue
        fim = date(ano, tri * 3, (31, 30, 30)[tri - 1])
        ini = date(ano, tri * 3 - 2, 1)
        for conta, ds, valor in (
            ("3.01", "Receita de Venda de Bens e/ou Serviços", receita),
            ("3.03", "Resultado Bruto", _LUCRO_BRUTO_2025[(ano, tri)]),
        ):
            sessao.add(
                Financial(
                    company_id=company_id,
                    doc_type="ITR",
                    dt_refer=fim,
                    dt_entrega=entrega,
                    versao=1,
                    consolidado=True,
                    demonstracao="DRE",
                    moeda="REAL",
                    escala_aplicada=True,
                    dt_ini_exerc=ini,
                    dt_fim_exerc=fim,
                    coluna_df=None,
                    cd_conta=conta,
                    ds_conta=ds,
                    vl_conta=valor,
                )
            )
    for conta, ds, valor in (
        ("3.01", "Receita de Venda de Bens e/ou Serviços", _RECEITA_2025[(2025, 4)]),
        ("3.03", "Resultado Bruto", _LUCRO_BRUTO_2025[(2025, 4)]),
    ):
        sessao.add(
            FinancialDerived(
                company_id=company_id,
                periodo="2025T4",
                metrica=None,
                demonstracao="DRE",
                cd_conta=conta,
                ds_conta=ds,
                consolidado=True,
                valor=valor,
                metodo="derivado_4t",
                versao_pipeline="4t-v1",
            )
        )


def test_guidance_estourada_recente_desconta_com_prometido_x_entregue(banco: sa.Engine) -> None:
    """Guidance datada de período fechado e não cumprida entra no placar com o
    prometido x entregue ao lado (mesma filosofia de citação dos outros buckets)."""
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        _guidance_estourada_margem_bruta(sessao, company_id)
    descontos = _descontos(banco, company_id)
    guidance = [d for d in descontos if d.tipo == "guidance_estourada"]
    assert len(guidance) == 1
    assert guidance[0].pontos == -PESO_GUIDANCE_ESTOURADA
    assert guidance[0].quando == "2025"
    assert "33% e 34%" in guidance[0].descricao  # o prometido
    assert "39,66" in guidance[0].descricao  # o entregue, na unidade do alvo
    # a promessa não tem status de abandono → não pode contar duas vezes
    assert not [d for d in descontos if d.tipo == "promessa_abandonada"]


def test_guidance_estourada_velha_nao_desconta(banco: sa.Engine) -> None:
    """Shelf-life do placar: um miss cujo período fechou há mais de 12 meses não é
    pendência de hoje (um analista fecha o guide quando o período passa)."""
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        _guidance_estourada_margem_bruta(sessao, company_id)
    # mesmo dado estourado, mas olhando de 2028: 2025 já saiu da janela de 12m
    descontos = _descontos(banco, company_id, hoje=date(2028, 1, 1))
    assert not [d for d in descontos if d.tipo == "guidance_estourada"]


def test_cobertura_declara_pilares_sem_calls(banco: sa.Engine) -> None:
    """ALTA-4 (gap-4-1): um 100 de empresa SEM dados ingeridos não pode ler como
    'impecável'. Empresa do universo sem calls, sem insider (CVM 44), sem FR e
    sem diff de FRE: NENHUM pilar é avaliável, e cada um diz o porquê. Antes,
    insider/fato_relevante/mudanca_fator_risco vinham cravados avaliavel=True."""
    from alerts.gerar_alertas import versoes_padrao
    from api.placar import cobertura_da_empresa, descontos_da_empresa
    from core.config import Settings

    versoes = versoes_padrao(Settings().extraction_modelo)
    with Session(banco) as sessao:
        company_id, _ = _empresa(sessao)
        company = sessao.get(Company, company_id)
        assert company is not None
        placar = calcular_placar(descontos_da_empresa(sessao, company, versoes, hoje=HOJE))
        assert placar.valor == 100
        cobertura = {pilar.pilar: pilar for pilar in cobertura_da_empresa(sessao, company, versoes)}
    for pilar in (
        "insider",
        "fato_relevante",
        "mudanca_fator_risco",
        "tom",
        "promessa",
        "guidance",
    ):
        assert cobertura[pilar].avaliavel is False, pilar
        assert cobertura[pilar].motivo, pilar  # o porquê é dito, nunca mudo


def test_cobertura_insider_avaliavel_quando_ha_dado_ingerido(banco: sa.Engine) -> None:
    """ALTA-4 (gap-4-1): 'avaliável' distingue 'ingerido, nada material' de
    'nunca ingerido'. Uma empresa COM movimento de insider ingerido (mesmo só
    Saldo Inicial, sem venda relevante) tem o pilar insider avaliável e placar
    100 HONESTO — avaliado, sem desconto."""
    from alerts.gerar_alertas import versoes_padrao
    from api.placar import cobertura_da_empresa, descontos_da_empresa
    from core.config import Settings

    versoes = versoes_padrao(Settings().extraction_modelo)
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        _mov(sessao, company_id, mes=date(2026, 1, 1), tipo="Saldo Inicial", quantidade="10000")
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        cob = {p.pilar: p for p in cobertura_da_empresa(sessao, company, versoes)}
        placar = calcular_placar(descontos_da_empresa(sessao, company, versoes, hoje=HOJE))
    assert cob["insider"].avaliavel is True  # CVM 44 ingerida p/ a empresa
    assert cob["insider"].motivo is None
    assert placar.valor == 100  # nada material -> 100 honesto (avaliado, sem desconto)


def test_cobertura_exige_baseline_de_calls_para_tom_e_promessa(banco: sa.Engine) -> None:
    """S1: 1 call NÃO torna tom/promessa avaliáveis. O drift precisa de baseline
    de 5 calls/speaker e o abandono de ~5 calls — a cobertura tem que refletir a
    prontidão REAL do sinal, não a mera existência de um transcript."""
    from alerts.gerar_alertas import versoes_padrao
    from api.placar import cobertura_da_empresa
    from core.config import Settings

    versoes = versoes_padrao(Settings().extraction_modelo)
    periodos = ["3T24", "4T24", "1T25", "2T25", "3T25"]

    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        for periodo in periodos[:4]:  # 4 calls: raso demais para tom E promessa
            tid = _call(sessao, company_id, titulo=periodo, url=f"https://y/{periodo}")
            _tone(sessao, company_id, tid, "Paulo Sousa")
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        cob = {p.pilar: p for p in cobertura_da_empresa(sessao, company, versoes)}
    assert cob["tom"].avaliavel is False
    assert cob["promessa"].avaliavel is False
    assert cob["tom"].motivo and cob["promessa"].motivo

    with Session(banco) as sessao, sessao.begin():
        tid = _call(sessao, company_id, titulo=periodos[4], url="https://y/q5")
        _tone(sessao, company_id, tid, "Paulo Sousa")
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        cob = {p.pilar: p for p in cobertura_da_empresa(sessao, company, versoes)}
    assert cob["tom"].avaliavel is True  # 5 calls/speaker → estado "ok"
    assert cob["promessa"].avaliavel is True  # 5 calls → abandono é detectável


def test_cobertura_expoe_ultima_observacao_por_pilar(banco: sa.Engine) -> None:
    """Caso DIRR3: cobertura dizia 'avaliável' com a última call de 4 meses atrás
    e o dossiê parecia fresco. `ultima_observacao` expõe a IDADE do dado por
    pilar — a data da fonte, independente de o pilar ser avaliável (existir 1
    call já data a fonte, mesmo sem baseline p/ veredito)."""
    from alerts.gerar_alertas import versoes_padrao
    from api.placar import cobertura_da_empresa
    from core.config import Settings

    versoes = versoes_padrao(Settings().extraction_modelo)
    with Session(banco) as sessao, sessao.begin():
        company_id, _ = _empresa(sessao)
        tid = _call(
            sessao,
            company_id,
            titulo="4T25",
            url="https://y/rec1",
            event_date=date(2026, 3, 11),
        )
        _tone(sessao, company_id, tid, "Paulo Sousa", data_evento=date(2026, 3, 11))
        _mov(
            sessao,
            company_id,
            mes=date(2025, 12, 1),
            tipo="Saldo Inicial",
            quantidade="10000",
            data_entrega=date(2026, 1, 12),
        )
        _fr_material(
            sessao,
            company_id,
            protocolo=990101,
            data_entrega=datetime(2026, 5, 12, 3, 0, tzinfo=UTC),
        )
    with Session(banco) as sessao:
        company = sessao.get(Company, company_id)
        assert company is not None
        sem = {p.pilar: p for p in cobertura_da_empresa(sessao, company, versoes)}
        com = {
            p.pilar: p for p in cobertura_da_empresa(sessao, company, versoes, com_recencia=True)
        }
    # sem o pedido explícito (ranking O(N)), nenhuma query extra é paga
    assert all(p.ultima_observacao is None for p in sem.values())
    # a data é a da FONTE (evento/entrega), não a da ingestão
    assert com["tom"].ultima_observacao == "2026-03-11"
    assert com["promessa"].ultima_observacao == "2026-03-11"  # data da última call
    assert com["guidance"].ultima_observacao == "2026-03-11"
    assert com["insider"].ultima_observacao == "2026-01-12"  # entrega > mês de referência
    fr = com["fato_relevante"].ultima_observacao
    assert fr is not None and fr.startswith("2026-05-1")  # entrega em SP (UTC-3)
    assert com["mudanca_fator_risco"].ultima_observacao is None  # sem FRE diferenciado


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
    # a cobertura vem junto: esta empresa TEM call, logo tom é avaliável
    cobertura = {p["pilar"]: p for p in corpo["cobertura"]}
    assert cobertura["tom"]["avaliavel"] is True
    # contrato: o endpoint por empresa serve a recência por pilar (caso DIRR3)
    assert "ultima_observacao" in cobertura["tom"]

    ranking = cliente.get("/api/placares").json()
    por_codigo = {item["codigo_cvm"]: item["valor"] for item in ranking}
    assert por_codigo[codigo] == 100 - PESO_TOM_DRIFT
    assert len(ranking) >= 2  # universo de teste inteiro, empresa limpa = 100
    assert set(por_codigo.values()) <= {100, 100 - PESO_TOM_DRIFT}
    # api-3/web-3: o ranking declara a cobertura — 100-por-falta-de-dado tem que
    # ser distinguível de 100-impecável sem abrir o dossiê de cada empresa
    sem_dado = {item["codigo_cvm"]: item["pilares_sem_dado"] for item in ranking}
    assert sem_dado[codigo] < 6  # tem call + drift confirmado → tom avaliável
    outros = [v for c, v in sem_dado.items() if c != codigo]
    assert outros and all(v == 6 for v in outros)  # empresa sem nada: 6 pilares sem dado
