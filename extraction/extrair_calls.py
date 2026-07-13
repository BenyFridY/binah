"""Job da Etapa 8: transcripts diarizados → extractions (call) + tone_scores.

Fluxo por call (transação própria — interrupção não perde progresso): o LLM
vê o transcript formatado com speakers → DUAS passadas independentes (§6.5) →
divergência calculada por CÓDIGO (§7.2: |Δdim| ≥ 2 por speaker OU ≥1/3 dos
pares de Q&A mudando de tipo) → grava as 2 linhas em extractions (payload com
timestamps derivados) e as linhas de tone_scores da passada 1 (dims do LLM;
speaker/event_type/fonte_degradada/incerto/datas derivados por código, §12.2).

Idempotente e autocorretivo: pendente = transcript diarizado da versão de
transcrição vigente SEM extração na (schema_versao, versao_pipeline) — trocar
prompt/modelo re-pendencia o corpus e as linhas antigas FICAM (§7.4). Falha
de validação (retry 1x dentro da passada, §14) ou erro de API vira carta na
DLQ (referência = transcript_id); o item sai dos pendentes até
`--reprocessar-falhas`. `pipeline_runs.custo_llm` registra o gasto real.

Uso (rubrica v1 aprovada pelo Beny em 2026-07-13):

    uv run python -m extraction.extrair_calls --limite 2
    uv run python -m extraction.extrair_calls --reprocessar-falhas
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import anthropic
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.models import DeadLetter, Extraction, MediaAsset, ToneScore, Transcript
from extraction.call import (
    SCHEMA_TYPE_CALL,
    SCHEMA_VERSAO_CALL,
    RespostaCallComUso,
    ResultadoExtracaoCall,
    chamador_api_call,
    derivar_event_type,
    derivar_tone_scores,
    divergem_call,
    extrair_call,
    formatar_transcript_prompt,
    tom_fonte_degradada,
    versao_pipeline_call,
)
from extraction.extrair_fatos_relevantes import PRECOS_USD_POR_MTOKEN
from extraction.fato_relevante import ExtracaoInvalida
from extraction.observabilidade import Observabilidade
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from parsing.transcrever_calls import MODELO_PINADO, versao_pipeline

JOB_EXTRAIR_CALLS = "extrair_calls"
PASSADAS = 2  # dupla passada (§6.5): estabilidade da leitura vira sinal, não fé

# A versão de transcrição cuja extração está vigente: a passada diarizada da
# Etapa 7 (o tom por speaker EXIGE diarização, §7.3). Re-transcrição futura
# (wx-v2) muda esta régua deliberadamente, nunca por acidente.
TRANSCRICAO_VIGENTE = versao_pipeline(MODELO_PINADO, diarizado=True)

FabricaChamadorCall = Callable[[int, str], Callable[[str | None], RespostaCallComUso]]


@dataclass(frozen=True)
class ResultadoJobCalls:
    extraidas: int  # calls com as 2 passadas gravadas
    divergencias: int  # subconjunto onde as passadas discordaram (§7.2)
    falhas: int  # falhas desta execução (carta na dlq)
    tone_scores_gravados: int
    custo_usd: Decimal


def executar_extracao_calls(
    engine: sa.Engine,
    *,
    modelo: str,
    fabrica_chamador: FabricaChamadorCall,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
    transcricao_vigente: str = TRANSCRICAO_VIGENTE,
) -> ResultadoJobCalls:
    """Extrai as calls pendentes (mais recentes primeiro), com pipeline_runs.

    `fabrica_chamador(transcript_id, texto_formatado)` produz a chamada de UMA
    passada — testes injetam um dublê com citações reais; a produção usa a API.
    """
    vigencia = versao_pipeline_call(modelo)
    with registrar_execucao(engine, JOB_EXTRAIR_CALLS) as execucao:
        pendentes = _pendentes(engine, vigencia, transcricao_vigente, limite, reprocessar_falhas)
        extraidas = divergencias = falhas = scores = 0
        tokens_entrada = tokens_saida = 0
        for linha in pendentes:
            chamar = fabrica_chamador(linha.id, formatar_transcript_prompt(linha.segments))
            passadas: list[ResultadoExtracaoCall] = []
            falha: Exception | None = None
            for _ in range(PASSADAS):
                try:
                    passadas.append(extrair_call(chamar, linha.texto, linha.segments))
                except ExtracaoInvalida as excecao:
                    tokens_entrada += excecao.tokens_entrada
                    tokens_saida += excecao.tokens_saida
                    falha = excecao
                    break
                except anthropic.APIError as excecao:
                    falha = excecao
                    break
            tokens_entrada += sum(p.tokens_entrada for p in passadas)
            tokens_saida += sum(p.tokens_saida for p in passadas)
            if falha is not None:
                falhas += 1
                _registrar_falha(engine, linha.id, falha)
                continue
            scores_da_call, divergente = _gravar_call(engine, linha, passadas, vigencia)
            scores += scores_da_call
            divergencias += int(divergente)
            extraidas += 1

        custo = _custo_usd(modelo, tokens_entrada, tokens_saida)
        execucao.docs_processados = extraidas
        execucao.custo_llm = custo
        anomalias = {
            "falhas_extracao": falhas,
            "divergencias": divergencias,
            "tone_scores": scores,
        }
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoJobCalls(extraidas, divergencias, falhas, scores, custo)


def _pendentes(
    engine: sa.Engine,
    vigencia: str,
    transcricao_vigente: str,
    limite: int | None,
    reprocessar_falhas: bool,
) -> Sequence[sa.Row[Any]]:
    """Transcripts diarizados vigentes sem extração na (schema, versão) vigente.

    Carta aberta exclui o item — retry é decisão explícita, não loop.
    """
    ja_extraida = sa.exists().where(
        Extraction.transcript_id == Transcript.id,
        Extraction.schema_type == SCHEMA_TYPE_CALL,
        Extraction.schema_versao == SCHEMA_VERSAO_CALL,
        Extraction.versao_pipeline == vigencia,
    )
    consulta = (
        sa.select(
            Transcript.id,
            Transcript.texto,
            Transcript.segments,
            Transcript.fonte_degradada,
            Transcript.criado_em,
            MediaAsset.company_id,
            MediaAsset.titulo,
            MediaAsset.event_date,
        )
        .join(MediaAsset, MediaAsset.id == Transcript.media_asset_id)
        .where(
            Transcript.diarizado.is_(True),
            Transcript.versao_pipeline == transcricao_vigente,
            ~ja_extraida,
        )
        .order_by(MediaAsset.event_date.desc().nulls_last(), Transcript.id.desc())
    )
    if not reprocessar_falhas:
        carta_aberta = sa.exists().where(
            DeadLetter.job == JOB_EXTRAIR_CALLS,
            DeadLetter.referencia == sa.cast(Transcript.id, sa.String),
            DeadLetter.resolvido_em.is_(None),
        )
        consulta = consulta.where(~carta_aberta)
    if limite is not None:
        consulta = consulta.limit(limite)
    with engine.connect() as conn:
        return conn.execute(consulta).all()


def _gravar_call(
    engine: sa.Engine,
    linha: sa.Row[Any],
    passadas: list[ResultadoExtracaoCall],
    vigencia: str,
) -> tuple[int, bool]:
    """Grava extractions (2 passadas) + tone_scores derivados; resolve a carta.

    on_conflict_do_nothing nos dois: jobs concorrentes nunca duplicam. Devolve
    (tone_scores gravados, houve divergência entre as passadas).
    """
    divergencia = divergem_call(passadas[0].resposta, passadas[1].resposta)
    derivados = derivar_tone_scores(passadas[0].extracao, divergencia)
    degradada = bool(linha.fonte_degradada) or tom_fonte_degradada(linha.segments)
    agora = datetime.now(UTC)
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(
            insert(Extraction)
            .values(
                [
                    {
                        "transcript_id": linha.id,
                        "schema_type": SCHEMA_TYPE_CALL,
                        "schema_versao": SCHEMA_VERSAO_CALL,
                        "versao_pipeline": vigencia,
                        "passada": indice + 1,
                        "payload": passada.extracao.model_dump(mode="json"),
                        "divergencia": divergencia.divergente,
                        "criado_em": agora,
                    }
                    for indice, passada in enumerate(passadas)
                ]
            )
            .on_conflict_do_nothing()
        )
        if derivados:
            sessao.execute(
                insert(ToneScore)
                .values(
                    [
                        {
                            "company_id": linha.company_id,
                            "transcript_id": linha.id,
                            "speaker": derivado.speaker,
                            "event_type": derivar_event_type(linha.titulo),
                            "dim_confianca": derivado.dim_confianca,
                            "dim_hedging": derivado.dim_hedging,
                            "dim_evasao": derivado.dim_evasao,
                            "dim_especificidade": derivado.dim_especificidade,
                            "incerto": derivado.incerto,
                            "fonte_degradada": degradada,
                            "versao_pipeline": vigencia,
                            "data_evento": linha.event_date,
                            "data_entrega": linha.criado_em.date(),
                            "criado_em": agora,
                        }
                        for derivado in derivados
                    ]
                )
                .on_conflict_do_nothing()
            )
        resolver_carta_dlq(sessao, JOB_EXTRAIR_CALLS, str(linha.id))
    return len(derivados), divergencia.divergente


def _registrar_falha(engine: sa.Engine, transcript_id: int, excecao: Exception) -> None:
    with Session(engine) as sessao, sessao.begin():
        registrar_carta_dlq(sessao, JOB_EXTRAIR_CALLS, str(transcript_id), str(excecao))


def _custo_usd(modelo: str, tokens_entrada: int, tokens_saida: int) -> Decimal:
    precos = PRECOS_USD_POR_MTOKEN.get(modelo)
    if precos is None:
        return Decimal("0")
    return (tokens_entrada * precos[0] + tokens_saida * precos[1]) / Decimal(1_000_000)


def _fabrica_producao(
    cliente: anthropic.Anthropic, modelo: str, observabilidade: Observabilidade
) -> FabricaChamadorCall:
    def fabrica(
        transcript_id: int, texto_formatado: str
    ) -> Callable[[str | None], RespostaCallComUso]:
        base = chamador_api_call(cliente, modelo, texto_formatado)

        def chamar(correcao: str | None = None) -> RespostaCallComUso:
            with observabilidade.geracao(
                f"call/{transcript_id}", modelo, texto_formatado
            ) as geracao:
                resposta = base(correcao)
                geracao.update(
                    output=resposta.resposta.model_dump(mode="json"),
                    usage_details={
                        "input": resposta.tokens_entrada,
                        "output": resposta.tokens_saida,
                    },
                )
                return resposta

        return chamar

    return fabrica


def main(argv: Sequence[str] | None = None) -> int:
    from core.config import Settings

    parser = argparse.ArgumentParser(description="Extração de calls + tone_scores (Etapa 8)")
    parser.add_argument("--limite", type=int, default=None, help="máximo de calls nesta execução")
    parser.add_argument(
        "--reprocessar-falhas",
        action="store_true",
        help="inclui transcripts com carta aberta na dlq",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    if not settings.anthropic_api_key:
        parser.error("defina ANTHROPIC_API_KEY no .env (chave em console.anthropic.com)")
    modelo = settings.extraction_modelo
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    observabilidade = Observabilidade(settings)
    engine = sa.create_engine(settings.database_url)
    try:
        resultado = executar_extracao_calls(
            engine,
            modelo=modelo,
            fabrica_chamador=_fabrica_producao(cliente, modelo, observabilidade),
            limite=args.limite,
            reprocessar_falhas=args.reprocessar_falhas,
        )
    finally:
        engine.dispose()
        observabilidade.encerrar()
    print(
        f"calls: {resultado.extraidas} extraídas ({resultado.divergencias} divergentes), "
        f"{resultado.tone_scores_gravados} tone_scores, {resultado.falhas} falhas (dlq), "
        f"custo US$ {resultado.custo_usd:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
