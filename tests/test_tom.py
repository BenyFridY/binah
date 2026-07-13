"""Etapa 8 — Score de tom v0 (§7.2, §12.2, §14): migração `tone_scores`,
contratos da call, citação com timestamp derivado por código e derivações
determinísticas (event_type do título, fonte degradada por diarização,
divergência entre passadas).

Fixtures 100% reais: output do WhisperX no clipe real da Direcional 2T23
(Etapa 7) e sequências de speaker de 3 calls reais do corpus — a call limpa
(Direcional 4T25, 14 vozes), a tradução simultânea da Vale (3 vozes de
intérprete) e a faixa EN da Iguatemi 4T24 etiquetada pt (achados da Fase 0
de 2026-07-13).
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pydantic
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

FIXTURES = Path(__file__).parent / "fixtures"


def _segments_reais() -> list[dict[str, Any]]:
    """Segments no shape do banco, a partir do output REAL do WhisperX."""
    from parsing.transcrever_calls import montar_segments

    dados: dict[str, Any] = json.loads(
        (FIXTURES / "whisperx_clipe_direcional_2t23.json").read_text(encoding="utf-8")
    )
    return montar_segments(dados)


def _resultado_diarizado_real() -> dict[str, Any]:
    """Output REAL do worker (GPU + pyannote community-1) no mesmo clipe real —
    gravado na Fase 0 da Etapa 8 (2026-07-13)."""
    dados: dict[str, Any] = json.loads(
        (FIXTURES / "whisperx_diarizado_clipe_direcional_2t23.json").read_text(encoding="utf-8")
    )
    return dados


def _texto_do_transcript(segments: list[dict[str, Any]]) -> str:
    """A MESMA concatenação de parsing.transcrever_calls.importar_resultado."""
    return "\n".join(s["texto"] for s in segments if s["texto"])


def _speakers_reais(caso: str) -> list[dict[str, Any]]:
    fixture = json.loads((FIXTURES / "speakers_calls_reais.json").read_text(encoding="utf-8"))
    return [{"speaker": s} for s in fixture[caso]["speakers_por_segmento"]]


# ---------------------------------------------------------------- migração


def test_migracao_cria_tone_scores(banco: sa.Engine) -> None:
    """§12.2: tone_scores com dims 1-5 (CHECK no banco), unique por
    (transcript_id, speaker, versao_pipeline) — re-régua convive (§7.4)."""
    from core.models import MediaAsset, ToneScore, Transcript

    inspector = sa.inspect(banco)
    colunas = {c["name"] for c in inspector.get_columns("tone_scores")}
    assert {
        "id",
        "company_id",
        "transcript_id",
        "speaker",
        "event_type",
        "dim_confianca",
        "dim_hedging",
        "dim_evasao",
        "dim_especificidade",
        "incerto",
        "fonte_degradada",
        "versao_pipeline",
        "data_evento",
        "data_entrega",
        "criado_em",
    } <= colunas
    uniques = [tuple(u["column_names"]) for u in inspector.get_unique_constraints("tone_scores")]
    assert ("transcript_id", "speaker", "versao_pipeline") in uniques

    def _tone_score(sessao: Session, speaker: str, **dims: int) -> ToneScore:
        asset = MediaAsset(
            company_id=1,
            event_date=date(2026, 3, 11),
            tipo="call_video",
            fonte="youtube",
            url_origem=f"https://www.youtube.com/watch?v=tom-{speaker}",
            status="transcrito",
            criado_em=datetime.now(tz=UTC),
        )
        sessao.add(asset)
        sessao.flush()
        transcript = Transcript(
            media_asset_id=asset.id,
            origem="propria",
            modelo_transcricao="large-v3",
            versao_pipeline=f"wx-v1/large-v3+pyannote-community-1/{speaker}",
            texto="Boa tarde a todos.",
            segments=[{"inicio": 0.0, "fim": 1.0, "texto": "Boa tarde a todos."}],
            diarizado=True,
            fonte_degradada=False,
            criado_em=datetime.now(tz=UTC),
        )
        sessao.add(transcript)
        sessao.flush()
        return ToneScore(
            company_id=1,
            transcript_id=transcript.id,
            speaker=speaker,
            event_type="anual",
            dim_confianca=dims.get("dim_confianca", 4),
            dim_hedging=dims.get("dim_hedging", 2),
            dim_evasao=dims.get("dim_evasao", 1),
            dim_especificidade=dims.get("dim_especificidade", 5),
            incerto=False,
            fonte_degradada=False,
            versao_pipeline="call-v1/claude-sonnet-5",
            data_evento=date(2026, 3, 11),
            data_entrega=date(2026, 7, 13),
            criado_em=datetime.now(tz=UTC),
        )

    with Session(banco) as sessao, sessao.begin():
        sessao.add(_tone_score(sessao, "SPEAKER_06"))

    with (
        pytest.raises(sa.exc.IntegrityError, match="dim"),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(_tone_score(sessao, "SPEAKER_10", dim_confianca=6))


# ------------------------------------------------- derivações por código


def test_event_type_derivado_do_titulo() -> None:
    """§12.2/§7.3: 4T = call anual (cobre o ano), 1-3T = tri, sem trimestre =
    extraordinária. Títulos reais do corpus (4 formatos de trimestre, §15.10)."""
    from extraction.call import derivar_event_type

    assert derivar_event_type("Apresentação de Resultados ● Direcional 4T25") == "anual"
    assert derivar_event_type("IGUATEMI - TELECONFERÊNCIA DE RESULTADOS 4T25 (IGTI11)") == "anual"
    assert derivar_event_type("WEG - TELECONFERÊNCIA DE RESULTADOS 3T25 (WEGE3)") == "tri"
    assert derivar_event_type("GRUPO MATEUS - Q1 2026 EARNINGS CONFERENCE CALL (GMAT3)") == "tri"
    assert derivar_event_type("VALE - 1Q26 RESULTS CONFERENCE CALL (VALE3)") == "tri"
    assert derivar_event_type("Áudio da Teleconferência 3T24 — Iguatemi") == "tri"
    assert derivar_event_type("Iguatemi Day 2026") == "extraordinaria"
    assert derivar_event_type(None) == "extraordinaria"


def test_fonte_degradada_por_diarizacao() -> None:
    """Achado real da Fase 0: call de resultados com <6 vozes é faixa de
    tradução simultânea (Vale: intérpretes cobrem CEO+CFO+VPs) ou diarização
    colapsada (Iguatemi 4T24: faixa EN, 1 voz com ~98% da fala) — o tom medido
    não seria do executivo. Detecção por CÓDIGO, nunca pelo LLM (§14)."""
    from extraction.call import tom_fonte_degradada

    assert tom_fonte_degradada(_speakers_reais("direcional_4t25_call_limpa")) is False
    assert tom_fonte_degradada(_speakers_reais("vale_3t25_pt_traducao_simultanea")) is True
    assert tom_fonte_degradada(_speakers_reais("iguatemi_4t24_ri_faixa_en")) is True


# ------------------------------------------ citação com timestamp derivado


def test_trecho_de_call_localizado_e_timestamp_derivado() -> None:
    """§14: trecho literal → span no texto do transcript → timestamp do
    segment via offsets acumulados, derivado por código (LLM nunca dá número)."""
    from extraction.call import localizar_trecho_call

    segments = _segments_reais()
    texto = _texto_do_transcript(segments)
    alvo = next(s for s in segments if "milhões" in s["texto"])

    trecho = localizar_trecho_call(texto, segments, alvo["texto"])
    assert trecho.texto == alvo["texto"]
    assert trecho.timestamp_inicio_seg == alvo["inicio"]

    # divergência de teclado do modelo (espaçamento) não derruba a citação —
    # o matcher da Etapa 6 vale inteiro aqui
    com_espacos = alvo["texto"].replace(" ", "  ", 3)
    assert localizar_trecho_call(texto, segments, com_espacos).texto == alvo["texto"]

    # citação atravessando a fronteira de dois segments ancora no PRIMEIRO
    indice = segments.index(alvo)
    atravessa = segments[indice]["texto"] + " " + segments[indice + 1]["texto"]
    assert localizar_trecho_call(texto, segments, atravessa).timestamp_inicio_seg == alvo["inicio"]


def test_trecho_inventado_em_call_falha_validacao() -> None:
    """Citação que não existe no transcript é falha de validação (§14) —
    retry e depois DLQ, nunca gravada como prova."""
    from extraction.call import localizar_trecho_call
    from extraction.citacao import TrechoNaoEncontrado

    segments = _segments_reais()
    texto = _texto_do_transcript(segments)
    with pytest.raises(TrechoNaoEncontrado):
        localizar_trecho_call(texto, segments, "vamos dobrar o EBITDA até 2027")


def test_matcher_generalizado_preserva_comportamento_fr() -> None:
    """O refactor para extraction/citacao.py não muda comportamento: a API da
    Etapa 6 continua exposta e o módulo novo localiza com as mesmas regras."""
    from extraction.citacao import localizar_span
    from extraction.fato_relevante import TrechoNaoEncontrado, localizar_trecho

    texto = "A Companhia comunica que o **Contrato** foi ( _assinado_ ) hoje."
    paginas = [{"pagina": 1, "inicio": 0, "fim": len(texto)}]
    trecho = localizar_trecho(texto, paginas, "o Contrato foi (assinado) hoje.")
    assert trecho.pagina == 1
    assert "**Contrato**" in trecho.texto  # span devolvido é o original

    inicio, fim = localizar_span(texto, "o Contrato foi (assinado) hoje.")
    assert texto[inicio:fim] == trecho.texto

    with pytest.raises(TrechoNaoEncontrado):
        localizar_trecho(texto, paginas, "contrato rescindido ontem")


# ------------------------------------------------------ contratos da call


def test_schema_call_rejeita_fora_do_contrato() -> None:
    """§14: enums fechados e faixas estritas — LLM não inventa categoria nem
    score fora de 1-5."""
    from extraction.schemas import ParQA, TomSpeaker

    with pytest.raises(pydantic.ValidationError):
        ParQA(
            pergunta="Qual o guidance de capex?",
            tema="capex",
            resposta_tipo="enrolada",
            trecho="A gente não dá guidance mais de alavancagem nem de dividendo.",
        )
    with pytest.raises(pydantic.ValidationError):
        TomSpeaker(
            speaker_label="SPEAKER_06",
            dim_confianca=6,
            dim_hedging=2,
            dim_evasao=1,
            dim_especificidade=5,
            justificativa="fora da régua",
            trecho="Boa tarde a todos.",
        )


def test_divergencia_de_tom_entre_passadas_marca_incerto() -> None:
    """§7.2 self-consistency por CÓDIGO: |Δdim| ≥ 2 em qualquer dimensão do
    speaker OU resposta_tipo diferente em ≥1/3 dos pares → incerto."""
    from extraction.call import divergem_call
    from extraction.schemas import ParQA, RespostaCall, TomSpeaker

    def resposta(dim_confianca: int, tipos: list[str]) -> RespostaCall:
        return RespostaCall(
            participantes=[],
            guidances=[],
            qa=[
                ParQA(pergunta=f"P{i}", tema="margem", resposta_tipo=t, trecho=f"T{i}")
                for i, t in enumerate(tipos)
            ],
            tom_por_speaker=[
                TomSpeaker(
                    speaker_label="SPEAKER_06",
                    dim_confianca=dim_confianca,
                    dim_hedging=2,
                    dim_evasao=1,
                    dim_especificidade=5,
                    justificativa="assertivo com números",
                    trecho="não tem a menor dúvida",
                )
            ],
            mencoes_alavancagem=[],
            red_flags_candidatas=[],
        )

    tipos = ["direta", "parcial", "evasiva"]
    estavel = divergem_call(resposta(4, tipos), resposta(5, tipos))
    assert estavel.divergente is False  # Δ=1 é ruído esperado, não incerteza
    assert estavel.speakers_incertos == frozenset()

    dims = divergem_call(resposta(3, tipos), resposta(5, tipos))
    assert dims.divergente is True  # Δ=2 na mesma dimensão do mesmo speaker
    assert dims.speakers_incertos == frozenset({"SPEAKER_06"})

    qa = divergem_call(resposta(4, tipos), resposta(4, ["direta", "parcial", "direta"]))
    assert qa.divergente is True  # 1 de 3 pares mudou de leitura (≥1/3)

    sumiu = divergem_call(resposta(4, tipos), resposta(4, tipos[:2]))
    assert sumiu.divergente is True  # par que some entre passadas também é instabilidade


# ------------------------------------------------------------ job (§18)


def _transcript_diarizado(banco: sa.Engine, url: str = "https://youtu.be/tom-job") -> int:
    """Asset real-shaped + transcript importado do output REAL diarizado do worker."""
    from datetime import UTC, datetime

    from core.models import MediaAsset
    from parsing.transcrever_calls import importar_resultado

    with Session(banco) as sessao, sessao.begin():
        asset = MediaAsset(
            company_id=1,
            event_date=date(2024, 7, 30),
            tipo="call_video",
            fonte="youtube",
            url_origem=url,
            titulo="Apresentação de Resultados ● DIRECIONAL 2T23",
            status="baixado",
            criado_em=datetime.now(tz=UTC),
        )
        sessao.add(asset)
        sessao.flush()
        asset_id = asset.id
    importar_resultado(banco, asset_id, _resultado_diarizado_real(), modelo="small")
    with banco.connect() as conn:
        transcript_id = conn.execute(
            sa.text("SELECT id FROM transcripts WHERE media_asset_id = :a AND diarizado"),
            {"a": asset_id},
        ).scalar_one()
    return int(transcript_id)


VIGENTE_TESTE = "wx-v1/small+pyannote-community-1"  # a versão que o import acima grava


def _resposta_call_real(dim_confianca: int = 4, tipo: str = "direta") -> Any:
    """RespostaCall citando trechos VERBATIM do transcript real diarizado."""
    from extraction.schemas import ParQA, Participante, RespostaCall, TomSpeaker
    from parsing.transcrever_calls import montar_segments

    segments = montar_segments(_resultado_diarizado_real())
    return RespostaCall(
        participantes=[
            Participante(nome="Ricardo Ribeiro", cargo="Diretor", speaker_label="SPEAKER_00")
        ],
        guidances=[],
        qa=[
            ParQA(
                pergunta="Como foi o trimestre?",
                tema="resultado",
                resposta_tipo=tipo,
                trecho=segments[2]["texto"],
            )
        ],
        tom_por_speaker=[
            TomSpeaker(
                speaker_label="SPEAKER_00",
                dim_confianca=dim_confianca,
                dim_hedging=2,
                dim_evasao=1,
                dim_especificidade=5,
                justificativa="números concretos, sem hedge",
                trecho=segments[0]["texto"],
            )
        ],
        mencoes_alavancagem=[],
        red_flags_candidatas=[],
    )


def _fabrica_duble(*respostas: Any) -> Any:
    """Fábrica de chamador: devolve as respostas na ordem (cicla a última)."""
    from extraction.call import RespostaCallComUso

    fila = list(respostas)

    def fabrica(transcript_id: int, texto_formatado: str) -> Any:
        assert "SPEAKER_00" in texto_formatado  # o LLM vê o transcript COM speakers

        def chamar() -> RespostaCallComUso:
            resposta = fila.pop(0) if len(fila) > 1 else fila[0]
            return RespostaCallComUso(resposta=resposta, tokens_entrada=1000, tokens_saida=200)

        return chamar

    return fabrica


@pytest.mark.integration
def test_job_extrai_call_dupla_passada_e_deriva_tone_scores(banco: sa.Engine) -> None:
    """§14+§12.2: 2 linhas em extractions (payload com timestamps derivados) e
    tone_scores por speaker com nome MAPEADO dos participantes, event_type do
    título, fonte degradada pela diarização (<6 vozes no clipe) e datas reais."""
    from extraction.extrair_calls import executar_extracao_calls

    _transcript_diarizado(banco)
    resultado = executar_extracao_calls(
        banco,
        modelo="claude-sonnet-5",
        fabrica_chamador=_fabrica_duble(_resposta_call_real()),
        transcricao_vigente=VIGENTE_TESTE,
    )
    assert resultado.extraidas == 1
    assert resultado.divergencias == 0
    assert resultado.tone_scores_gravados == 1

    with banco.connect() as conn:
        extracoes = conn.execute(
            sa.text(
                "SELECT passada, payload, divergencia FROM extractions"
                " WHERE schema_type = 'call' ORDER BY passada"
            )
        ).all()
        assert [e.passada for e in extracoes] == [1, 2]
        assert all(e.divergencia is False for e in extracoes)
        trecho_qa = extracoes[0].payload["qa"][0]["trecho"]
        assert trecho_qa["timestamp_inicio_seg"] > 0  # derivado por código, não LLM

        tom = conn.execute(sa.text("SELECT * FROM tone_scores")).one()
        assert tom.speaker == "Ricardo Ribeiro"  # SPEAKER_00 mapeado pelo participante
        assert tom.event_type == "tri"  # do título real "... 2T23"
        assert tom.fonte_degradada is True  # clipe tem 1 voz (<6) — detector honesto
        assert tom.incerto is False
        assert tom.dim_confianca == 4
        assert tom.versao_pipeline == "call-v1/claude-sonnet-5"
        assert str(tom.data_evento) == "2024-07-30"


@pytest.mark.integration
def test_job_calls_idempotente_e_versao_nova_convive(banco: sa.Engine) -> None:
    """Re-rodar não duplica (§18); trocar o modelo re-pendencia e CONVIVE (§7.4)."""
    from extraction.extrair_calls import executar_extracao_calls

    _transcript_diarizado(banco)
    argumentos: dict[str, Any] = {
        "fabrica_chamador": _fabrica_duble(_resposta_call_real()),
        "transcricao_vigente": VIGENTE_TESTE,
    }
    primeira = executar_extracao_calls(banco, modelo="claude-sonnet-5", **argumentos)
    segunda = executar_extracao_calls(banco, modelo="claude-sonnet-5", **argumentos)
    assert (primeira.extraidas, segunda.extraidas) == (1, 0)

    outra_regua = executar_extracao_calls(banco, modelo="claude-haiku-4-5", **argumentos)
    assert outra_regua.extraidas == 1
    with banco.connect() as conn:
        versoes = (
            conn.execute(sa.text("SELECT DISTINCT versao_pipeline FROM tone_scores ORDER BY 1"))
            .scalars()
            .all()
        )
    assert versoes == ["call-v1/claude-haiku-4-5", "call-v1/claude-sonnet-5"]


@pytest.mark.integration
def test_job_calls_falha_vira_carta_e_reprocessa(banco: sa.Engine) -> None:
    """Citação inventada → retry → carta na DLQ (§14); pendentes excluem carta
    aberta; --reprocessar-falhas com resposta boa resolve a carta."""
    from extraction.extrair_calls import JOB_EXTRAIR_CALLS, executar_extracao_calls

    _transcript_diarizado(banco)
    inventada = _resposta_call_real().model_copy(deep=True)
    inventada.qa[0] = inventada.qa[0].model_copy(
        update={"trecho": "vamos dobrar o EBITDA até 2027"}
    )
    ruim = executar_extracao_calls(
        banco,
        modelo="claude-sonnet-5",
        fabrica_chamador=_fabrica_duble(inventada),
        transcricao_vigente=VIGENTE_TESTE,
    )
    assert (ruim.extraidas, ruim.falhas) == (0, 1)
    with banco.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT referencia, resolvido_em FROM dlq WHERE job = :j"),
            {"j": JOB_EXTRAIR_CALLS},
        ).one()
        assert carta.resolvido_em is None

    de_novo = executar_extracao_calls(
        banco,
        modelo="claude-sonnet-5",
        fabrica_chamador=_fabrica_duble(_resposta_call_real()),
        transcricao_vigente=VIGENTE_TESTE,
    )
    assert de_novo.extraidas == 0  # carta aberta exclui dos pendentes

    reprocesso = executar_extracao_calls(
        banco,
        modelo="claude-sonnet-5",
        fabrica_chamador=_fabrica_duble(_resposta_call_real()),
        transcricao_vigente=VIGENTE_TESTE,
        reprocessar_falhas=True,
    )
    assert (reprocesso.extraidas, reprocesso.falhas) == (1, 0)
    with banco.connect() as conn:
        resolvida = conn.execute(
            sa.text("SELECT resolvido_em FROM dlq WHERE job = :j"), {"j": JOB_EXTRAIR_CALLS}
        ).scalar_one()
    assert resolvida is not None


@pytest.mark.integration
def test_job_calls_divergencia_entre_passadas_marca_incerto(banco: sa.Engine) -> None:
    """§7.2: passadas com |Δdim| ≥ 2 gravam divergencia=true e incerto=true."""
    from extraction.extrair_calls import executar_extracao_calls

    _transcript_diarizado(banco)
    resultado = executar_extracao_calls(
        banco,
        modelo="claude-sonnet-5",
        fabrica_chamador=_fabrica_duble(
            _resposta_call_real(dim_confianca=3), _resposta_call_real(dim_confianca=5)
        ),
        transcricao_vigente=VIGENTE_TESTE,
    )
    assert (resultado.extraidas, resultado.divergencias) == (1, 1)
    with banco.connect() as conn:
        assert conn.execute(
            sa.text("SELECT bool_and(divergencia) FROM extractions WHERE schema_type='call'")
        ).scalar_one()
        tom = conn.execute(sa.text("SELECT incerto, dim_confianca FROM tone_scores")).one()
    assert tom.incerto is True
    assert tom.dim_confianca == 3  # dims vêm da PASSADA 1; incerto marca a instabilidade


# ----------------------------------------------------- diff 5b formalizado


def test_diff_transcricao_calcula_cobertura() -> None:
    """Tarefa 5b: cobertura/precisão por alinhamento de tokens — no clipe real,
    a própria transcrição cobre ~100% e um texto alheio quase nada."""
    from evals.diff_transcricao import metricas_diff

    segments = _segments_reais()
    nossa = _texto_do_transcript(segments)

    proprio = metricas_diff(nossa, nossa)
    assert proprio.cobertura == 1.0
    assert proprio.precisao == 1.0
    assert proprio.palavras_oficial == proprio.palavras_nossa > 100

    outro = metricas_diff("O conselho aprovou a distribuição de dividendos ontem.", nossa)
    assert outro.cobertura < 0.5
