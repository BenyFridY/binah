"""P3.3a — estruturação de guidance: promessa em texto livre → alvo confrontável.

O LLM estrutura (conta mapeável, direção, valores, unidade, período) e o CÓDIGO
guarda a coerência na borda (§14): mapeável sem unidade compatível, faixa sem
min/max ou período fora do formato são falha de validação — retry 1x e DLQ,
nunca um alvo incoerente persistido. Os textos dos seeds são promessas REAIS
do banco (Direcional 33-34% de margem bruta; Iguatemi capex 140-180 mi do
guidance 2023) — o dublê devolve a estruturação esperada delas, que é
exatamente o que o mini-golden valida com o Beny antes do lote.
"""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Company, MediaAsset, Promise, PromiseTarget, Transcript
from extraction.estruturar_promessas import (
    JOB_ESTRUTURAR,
    executar_estruturacao,
)
from extraction.fato_relevante import ExtracaoInvalida
from extraction.guidance import (
    SCHEMA_VERSAO_GUIDANCE,
    AlvoIncoerente,
    GuidanceComUso,
    RespostaGuidance,
    divergem,
    estruturar_promessa,
    montar_conteudo,
    validar_coerencia,
    versao_pipeline_guidance,
)

MODELO_DUBLE = "claude-sonnet-5"
VERSAO_SINAIS_TESTE = "sinais-teste"
AGORA = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)


def _resposta(**kwargs: object) -> RespostaGuidance:
    base: dict[str, object] = {
        "conta_mapeavel": "nao_mapeavel",
        "direcao": None,
        "valor_alvo": None,
        "valor_min": None,
        "valor_max": None,
        "unidade": None,
        "periodo_alvo": None,
        "justificativa": "teste",
    }
    base.update(kwargs)
    return RespostaGuidance.model_validate(base)


FAIXA_MARGEM_BRUTA = dict(
    conta_mapeavel="margem_bruta",
    direcao="faixa",
    valor_min=33.0,
    valor_max=34.0,
    unidade="pct",
    periodo_alvo=None,
)
FAIXA_CAPEX_2023 = dict(
    conta_mapeavel="capex",
    direcao="faixa",
    valor_min=140.0,
    valor_max=180.0,
    unidade="brl_milhoes",
    periodo_alvo="2023",
)


# ---------------------------------------------------------------------------
# coerência guardada por código (§14)
# ---------------------------------------------------------------------------


def test_nao_mapeavel_ignora_periodo_alvo_malformado() -> None:
    """extr-guid-1: nao_mapeavel ignora TODOS os campos (docstring). Um período
    solto ('proximos anos') numa promessa legitimamente não-mapeável não pode
    virar AlvoIncoerente → DLQ permanente. Não deve levantar."""
    validar_coerencia(_resposta(conta_mapeavel="nao_mapeavel", periodo_alvo="proximos anos"))


def test_mapeavel_exige_unidade_compativel() -> None:
    with pytest.raises(AlvoIncoerente, match="unidade"):
        validar_coerencia(_resposta(**{**FAIXA_CAPEX_2023, "unidade": "pct"}))


def test_faixa_exige_min_e_max_ordenados() -> None:
    with pytest.raises(AlvoIncoerente, match="faixa"):
        validar_coerencia(_resposta(**{**FAIXA_MARGEM_BRUTA, "valor_max": None}))
    with pytest.raises(AlvoIncoerente, match="faixa"):
        validar_coerencia(_resposta(**{**FAIXA_MARGEM_BRUTA, "valor_min": 35.0}))


def test_minimo_maximo_e_alvo_exigem_o_valor_da_direcao() -> None:
    with pytest.raises(AlvoIncoerente, match="minimo"):
        validar_coerencia(_resposta(conta_mapeavel="margem_bruta", direcao="minimo", unidade="pct"))
    with pytest.raises(AlvoIncoerente, match="maximo"):
        validar_coerencia(
            _resposta(conta_mapeavel="aliquota_efetiva", direcao="maximo", unidade="pct")
        )
    with pytest.raises(AlvoIncoerente, match="alvo"):
        validar_coerencia(_resposta(conta_mapeavel="alavancagem", direcao="alvo", unidade="x"))


def test_contas_do_v2_aceitam_e_recusam_unidades() -> None:
    """v2 (2026-07-17): margem_ebitda/payout em pct; divida_liquida_pl em x OU pct."""
    validar_coerencia(
        _resposta(conta_mapeavel="margem_ebitda", direcao="minimo", valor_min=24.0, unidade="pct")
    )
    validar_coerencia(
        _resposta(conta_mapeavel="payout", direcao="minimo", valor_min=25.0, unidade="pct")
    )
    validar_coerencia(
        _resposta(conta_mapeavel="divida_liquida_pl", direcao="maximo", valor_max=0.5, unidade="x")
    )
    validar_coerencia(
        _resposta(
            conta_mapeavel="divida_liquida_pl", direcao="maximo", valor_max=50.0, unidade="pct"
        )
    )
    with pytest.raises(AlvoIncoerente, match="incompat"):
        validar_coerencia(
            _resposta(
                conta_mapeavel="margem_ebitda",
                direcao="minimo",
                valor_min=500.0,
                unidade="brl_milhoes",
            )
        )
    with pytest.raises(AlvoIncoerente, match="incompat"):
        validar_coerencia(
            _resposta(conta_mapeavel="payout", direcao="alvo", valor_alvo=100.0, unidade="x")
        )


def test_mapeavel_sem_direcao_e_incoerente() -> None:
    with pytest.raises(AlvoIncoerente, match="direcao"):
        validar_coerencia(
            _resposta(conta_mapeavel="capex", valor_alvo=100.0, unidade="brl_milhoes")
        )


def test_periodo_alvo_valida_formato_por_codigo() -> None:
    for valido in ("2023", "2020T4", "2023S2", None):
        validar_coerencia(_resposta(**{**FAIXA_MARGEM_BRUTA, "periodo_alvo": valido}))
    for invalido in ("2023Q4", "ano que vem", "23", "2023T5"):
        with pytest.raises(AlvoIncoerente, match="periodo_alvo"):
            validar_coerencia(_resposta(**{**FAIXA_MARGEM_BRUTA, "periodo_alvo": invalido}))


def test_nao_mapeavel_aceita_sem_numeros() -> None:
    validar_coerencia(_resposta(justificativa="KPI operacional (VSO) fora do enum"))


# ---------------------------------------------------------------------------
# divergência entre passadas (código compara, §6.5)
# ---------------------------------------------------------------------------


def test_divergem_por_conta_valores_ou_periodo() -> None:
    a = _resposta(**FAIXA_CAPEX_2023)
    assert not divergem(a, _resposta(**FAIXA_CAPEX_2023, justificativa="outra frase"))
    assert divergem(a, _resposta(**{**FAIXA_CAPEX_2023, "valor_max": 190.0}))
    assert divergem(a, _resposta(**{**FAIXA_CAPEX_2023, "periodo_alvo": "2024"}))
    assert divergem(a, _resposta())  # nao_mapeavel vs capex


def test_divergem_ignora_campos_residuais_em_nao_mapeavel() -> None:
    # extr-guid-3: duas passadas nao_mapeavel — uma com valor_alvo residual que o
    # modelo deixou solto — NÃO divergem: downstream nao_mapeavel é ignorado
    # (nao_confrontavel), então marcar divergência só inflaria o contador de
    # anomalias sem significado nenhum.
    assert not divergem(_resposta(), _resposta(valor_alvo=15.0, periodo_alvo="2025"))
    assert not divergem(_resposta(), _resposta())  # controle: idênticas
    # nao_mapeavel vs conta mapeável CONTINUA divergindo (a conta mudou de fato)
    assert divergem(_resposta(), _resposta(**FAIXA_CAPEX_2023))


# ---------------------------------------------------------------------------
# retry 1x sobre leitura incoerente (mesma semântica da citação do FR)
# ---------------------------------------------------------------------------


def test_estruturar_promessa_retry_apos_incoerencia() -> None:
    respostas = iter(
        [
            GuidanceComUso(_resposta(**{**FAIXA_CAPEX_2023, "unidade": "pct"}), 100, 10),
            GuidanceComUso(_resposta(**FAIXA_CAPEX_2023), 100, 10),
        ]
    )
    resultado = estruturar_promessa(lambda: next(respostas))
    assert resultado.resposta.unidade == "brl_milhoes"
    assert resultado.tokens_entrada == 200  # a tentativa perdida CONTA no custo
    assert resultado.tokens_saida == 20


def test_estruturar_promessa_duas_incoerencias_viram_extracao_invalida() -> None:
    incoerente = GuidanceComUso(_resposta(**{**FAIXA_CAPEX_2023, "unidade": "pct"}), 100, 10)
    with pytest.raises(ExtracaoInvalida) as erro:
        estruturar_promessa(lambda: incoerente)
    assert erro.value.tokens_entrada == 200


def test_estruturar_promessa_retenta_truncamento_e_conta_tokens() -> None:
    # gap-2-4: passada truncada (parsed_output None -> ExtracaoInvalida) NÃO pode
    # escapar o retry §14 nem sumir do custo — retenta e soma os tokens já pagos
    # (mesmo padrão do extrair_fato_relevante).
    boa = GuidanceComUso(_resposta(**FAIXA_CAPEX_2023), 100, 10)
    passos: list[object] = [
        ExtracaoInvalida("truncado (MAX_TOKENS)", tokens_entrada=100, tokens_saida=50),
        boa,
    ]

    def chamar() -> GuidanceComUso:
        item = passos.pop(0)
        if isinstance(item, ExtracaoInvalida):
            raise item
        assert isinstance(item, GuidanceComUso)
        return item

    resultado = estruturar_promessa(chamar)
    assert resultado.resposta.conta_mapeavel == "capex"
    assert resultado.tokens_entrada == 200  # 100 truncada + 100 boa (custo real)
    assert resultado.tokens_saida == 60


def test_estruturar_promessa_preserva_tokens_quando_api_falha() -> None:
    # extr-guid-2: tentativa 1 incoerente (tokens já pagos), tentativa 2 estoura
    # anthropic.APIError -> os tokens da tentativa 1 não podem sumir do custo.
    import anthropic
    import httpx

    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    incoerente = GuidanceComUso(_resposta(**{**FAIXA_CAPEX_2023, "unidade": "pct"}), 100, 10)
    passos: list[object] = [incoerente]

    def chamar() -> GuidanceComUso:
        if passos:
            item = passos.pop(0)
            assert isinstance(item, GuidanceComUso)
            return item
        raise anthropic.APIError("500 do servidor", request=req, body=None)

    with pytest.raises(anthropic.APIError) as erro:
        estruturar_promessa(chamar)
    assert getattr(erro.value, "tokens_entrada", 0) == 100  # tentativa 1 não some
    assert getattr(erro.value, "tokens_saida", 0) == 10


def test_conteudo_leva_metrica_texto_prazo_e_origem() -> None:
    conteudo = montar_conteudo(
        metrica="margem bruta",
        texto_original="margem bruta entre 33% e 34%",
        prazo_declarado=None,
        periodo_origem="2020T3",
    )
    assert "margem bruta" in conteudo
    assert "2020T3" in conteudo
    assert "não declarado" in conteudo


# ---------------------------------------------------------------------------
# job (integração): dupla passada, idempotência, DLQ, --ids
# ---------------------------------------------------------------------------


def _semear_promessas(sessao: Session) -> tuple[int, dict[int, str]]:
    empresa = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
    assert empresa is not None
    ma = MediaAsset(
        company_id=empresa.id,
        tipo="call_video",
        fonte="youtube",
        url_origem="https://youtu.be/guidance-teste",
        titulo="Teleconferência 3T20",
        idioma="pt",
        event_date=None,
        status="transcrito",
        criado_em=AGORA,
    )
    sessao.add(ma)
    sessao.flush()
    transcript = Transcript(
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
    sessao.add(transcript)
    sessao.flush()
    # textos REAIS do banco (promessas 420 e 386 do raio-X de 2026-07-16)
    reais = {
        "margem bruta": (
            "a gente tem sempre dito nos nossos calls que nós vemos a margem bruta "
            "dedirecional recorrente, mais próxima de um patamar de 34%, entre 33% e 34%."
        ),
        "capex": (
            "Voltamos, então, com esse guidance falando de crescimento da receita líquida "
            "na parte de shoppings entre 13% e 18%, [...] e um CAPEX bastante comedido de "
            "140 a 180 milhões."
        ),
    }
    ids: dict[int, str] = {}
    for metrica, texto in reais.items():
        promessa = Promise(
            company_id=empresa.id,
            metrica=metrica,
            texto_original=texto,
            transcript_origem_id=transcript.id,
            trecho=texto,
            timestamp_inicio_seg=1.0,
            periodo_origem="2022T4",
            vigente=True,
            versao_pipeline=VERSAO_SINAIS_TESTE,
            criado_em=AGORA,
        )
        sessao.add(promessa)
        sessao.flush()
        ids[promessa.id] = metrica
    return empresa.id, ids


_ESTRUTURADAS = {
    "margem bruta": FAIXA_MARGEM_BRUTA,
    "capex": FAIXA_CAPEX_2023,
}


def _fabrica_estavel(promise_id: int, conteudo: str) -> object:
    metrica = "capex" if "CAPEX" in conteudo else "margem bruta"

    def chamar() -> GuidanceComUso:
        return GuidanceComUso(_resposta(**_ESTRUTURADAS[metrica]), 500, 60)

    return chamar


@pytest.mark.integration
def test_migracao_cria_promise_targets(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    assert "promise_targets" in inspector.get_table_names()
    unicas = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("promise_targets")
    }
    assert ("promise_id", "schema_versao", "versao_pipeline", "passada") in unicas


@pytest.mark.integration
def test_job_grava_duas_passadas_por_promessa(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        _, ids = _semear_promessas(sessao)

    resultado = executar_estruturacao(
        banco,
        modelo=MODELO_DUBLE,
        versao_sinais=VERSAO_SINAIS_TESTE,
        fabrica_chamador=_fabrica_estavel,  # type: ignore[arg-type]
    )
    assert resultado.estruturadas == 2
    assert resultado.divergencias == 0
    assert resultado.custo_usd > 0

    with Session(banco) as sessao:
        alvos = sessao.execute(sa.select(PromiseTarget)).scalars().all()
        assert len(alvos) == 4  # 2 promessas x 2 passadas
        vigencia = versao_pipeline_guidance(MODELO_DUBLE)
        assert {a.versao_pipeline for a in alvos} == {vigencia}
        assert {a.schema_versao for a in alvos} == {SCHEMA_VERSAO_GUIDANCE}
        capex = [a for a in alvos if ids[a.promise_id] == "capex" and a.passada == 1]
        assert capex[0].payload["valor_min"] == 140.0
        assert capex[0].payload["periodo_alvo"] == "2023"
        assert capex[0].divergencia is False

    # idempotente: segunda rodada não encontra pendentes nem duplica linhas
    de_novo = executar_estruturacao(
        banco,
        modelo=MODELO_DUBLE,
        versao_sinais=VERSAO_SINAIS_TESTE,
        fabrica_chamador=_fabrica_estavel,  # type: ignore[arg-type]
    )
    assert de_novo.estruturadas == 0
    with Session(banco) as sessao:
        assert sessao.execute(sa.select(sa.func.count(PromiseTarget.id))).scalar_one() == 4


@pytest.mark.integration
def test_job_marca_divergencia_quando_passadas_discordam(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        _semear_promessas(sessao)

    def fabrica(promise_id: int, conteudo: str) -> object:
        respostas = iter(
            [
                GuidanceComUso(_resposta(**FAIXA_CAPEX_2023), 500, 60),
                GuidanceComUso(_resposta(**{**FAIXA_CAPEX_2023, "periodo_alvo": "2024"}), 500, 60),
            ]
        )
        return lambda: next(respostas)

    resultado = executar_estruturacao(
        banco,
        modelo=MODELO_DUBLE,
        versao_sinais=VERSAO_SINAIS_TESTE,
        fabrica_chamador=fabrica,  # type: ignore[arg-type]
    )
    assert resultado.estruturadas == 2
    assert resultado.divergencias == 2
    with Session(banco) as sessao:
        alvos = sessao.execute(sa.select(PromiseTarget)).scalars().all()
        assert all(a.divergencia for a in alvos)


@pytest.mark.integration
def test_falha_vira_carta_dlq_e_promessa_sai_dos_pendentes(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        _semear_promessas(sessao)

    incoerente = GuidanceComUso(_resposta(**{**FAIXA_CAPEX_2023, "unidade": "pct"}), 100, 10)

    resultado = executar_estruturacao(
        banco,
        modelo=MODELO_DUBLE,
        versao_sinais=VERSAO_SINAIS_TESTE,
        fabrica_chamador=lambda promise_id, conteudo: lambda: incoerente,
    )
    assert resultado.estruturadas == 0
    assert resultado.falhas == 2
    assert resultado.custo_usd > 0  # dinheiro gasto em tentativa perdida não some

    with Session(banco) as sessao:
        cartas = sessao.execute(
            sa.text("SELECT referencia FROM dlq WHERE job = :j AND resolvido_em IS NULL"),
            {"j": JOB_ESTRUTURAR},
        ).all()
        assert len(cartas) == 2

    # com carta aberta, a promessa sai dos pendentes (retry é decisão explícita)
    de_novo = executar_estruturacao(
        banco,
        modelo=MODELO_DUBLE,
        versao_sinais=VERSAO_SINAIS_TESTE,
        fabrica_chamador=_fabrica_estavel,  # type: ignore[arg-type]
    )
    assert de_novo.estruturadas == 0

    # --reprocessar-falhas reabre, resolve as cartas e estrutura
    final = executar_estruturacao(
        banco,
        modelo=MODELO_DUBLE,
        versao_sinais=VERSAO_SINAIS_TESTE,
        fabrica_chamador=_fabrica_estavel,  # type: ignore[arg-type]
        reprocessar_falhas=True,
    )
    assert final.estruturadas == 2
    with Session(banco) as sessao:
        abertas = sessao.execute(
            sa.text("SELECT count(*) FROM dlq WHERE job = :j AND resolvido_em IS NULL"),
            {"j": JOB_ESTRUTURAR},
        ).scalar_one()
        assert abertas == 0


@pytest.mark.integration
def test_ids_seleciona_subconjunto_mini_golden(banco: sa.Engine) -> None:
    with Session(banco) as sessao, sessao.begin():
        _, ids = _semear_promessas(sessao)
    id_capex = next(pid for pid, metrica in ids.items() if metrica == "capex")

    resultado = executar_estruturacao(
        banco,
        modelo=MODELO_DUBLE,
        versao_sinais=VERSAO_SINAIS_TESTE,
        fabrica_chamador=_fabrica_estavel,  # type: ignore[arg-type]
        ids=[id_capex],
    )
    assert resultado.estruturadas == 1
    with Session(banco) as sessao:
        alvos = sessao.execute(sa.select(PromiseTarget)).scalars().all()
        assert {a.promise_id for a in alvos} == {id_capex}
