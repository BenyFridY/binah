"""Job do P3.3a: promessas vigentes → promise_targets (alvo estruturado).

Fluxo por promessa (transação própria — interrupção não perde progresso):
DUAS passadas independentes no LLM (§6.5) → divergência calculada por CÓDIGO
(tudo que o confronto usa) → grava as 2 linhas em promise_targets. Divergente
NÃO é confrontado pelo signals/guidance.py — leitura instável não vira número.

Idempotente e autocorretivo: pendente = promessa vigente (na versão de sinais
atual) SEM alvo na (schema_versao, versao_pipeline) vigentes — trocar prompt
ou modelo re-pendencia tudo e as linhas antigas FICAM (§7.4/§18). Falha de
validação (retry 1x dentro da passada, §14) ou erro de API vira carta na DLQ;
a promessa sai dos pendentes até `--reprocessar-falhas`. Custo real em US$
(tentativas perdidas inclusive) em `pipeline_runs.custo_llm`.

Uso (mini-golden ANTES do lote — disciplina do §7.1):

    uv run python -m extraction.estruturar_promessas --ids 420,386 --limite 10
    uv run python -m extraction.estruturar_promessas            # lote completo
    uv run python -m extraction.estruturar_promessas --reprocessar-falhas
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import anthropic
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import DeadLetter, Promise, PromiseTarget
from extraction.extrair_fatos_relevantes import PRECOS_USD_POR_MTOKEN
from extraction.fato_relevante import ExtracaoInvalida
from extraction.guidance import (
    SCHEMA_VERSAO_GUIDANCE,
    GuidanceComUso,
    ResultadoEstruturacao,
    chamador_api,
    divergem,
    estruturar_promessa,
    montar_conteudo,
    versao_pipeline_guidance,
)
from extraction.observabilidade import Observabilidade
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_ESTRUTURAR = "estruturar_promessas"
PASSADAS = 2  # dupla passada (§6.5): estabilidade da leitura vira sinal, não fé

FabricaChamador = Callable[[int, str], Callable[[], GuidanceComUso]]


@dataclass(frozen=True)
class ResultadoJobEstruturacao:
    estruturadas: int  # promessas com as 2 passadas gravadas
    divergencias: int  # subconjunto onde as passadas discordaram
    falhas: int  # cartas na DLQ desta execução
    custo_usd: Decimal


def executar_estruturacao(
    engine: sa.Engine,
    *,
    modelo: str,
    versao_sinais: str,
    fabrica_chamador: FabricaChamador,
    limite: int | None = None,
    ids: Sequence[int] | None = None,
    reprocessar_falhas: bool = False,
) -> ResultadoJobEstruturacao:
    """Estrutura as promessas pendentes, registrando em pipeline_runs.

    `fabrica_chamador(promise_id, conteudo)` produz a chamada de UMA passada —
    os testes injetam um dublê; a produção usa a API da Anthropic (main).
    """
    vigencia = versao_pipeline_guidance(modelo)
    with registrar_execucao(engine, JOB_ESTRUTURAR) as execucao:
        pendentes = _pendentes(engine, versao_sinais, vigencia, limite, ids, reprocessar_falhas)
        estruturadas = divergencias = falhas = 0
        tokens_entrada = tokens_saida = 0
        for promessa in pendentes:
            conteudo = montar_conteudo(
                metrica=promessa.metrica,
                texto_original=promessa.texto_original,
                prazo_declarado=promessa.prazo_declarado,
                periodo_origem=promessa.periodo_origem,
            )
            chamar = fabrica_chamador(promessa.id, conteudo)
            passadas: list[ResultadoEstruturacao] = []
            falha: Exception | None = None
            for _ in range(PASSADAS):
                try:
                    passadas.append(estruturar_promessa(chamar))
                except ExtracaoInvalida as excecao:
                    tokens_entrada += excecao.tokens_entrada
                    tokens_saida += excecao.tokens_saida
                    falha = excecao
                    break
                except anthropic.APIError as excecao:
                    tokens_entrada += getattr(excecao, "tokens_entrada", 0)
                    tokens_saida += getattr(excecao, "tokens_saida", 0)
                    falha = excecao
                    break
            tokens_entrada += sum(p.tokens_entrada for p in passadas)
            tokens_saida += sum(p.tokens_saida for p in passadas)
            if falha is not None:
                falhas += 1
                _registrar_falha(engine, promessa.id, falha)
                continue
            divergente = divergem(passadas[0].resposta, passadas[1].resposta)
            divergencias += int(divergente)
            _gravar_alvos(engine, promessa.id, passadas, vigencia, divergente)
            estruturadas += 1

        custo = _custo_usd(modelo, tokens_entrada, tokens_saida)
        execucao.docs_processados = estruturadas
        execucao.custo_llm = custo
        anomalias = {"falhas_estruturacao": falhas, "divergencias": divergencias}
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoJobEstruturacao(estruturadas, divergencias, falhas, custo)


def _pendentes(
    engine: sa.Engine,
    versao_sinais: str,
    vigencia: str,
    limite: int | None,
    ids: Sequence[int] | None,
    reprocessar_falhas: bool,
) -> Sequence[Promise]:
    """Promessas vigentes sem alvo na (schema_versao, versao_pipeline) vigentes."""
    ja_estruturada = sa.exists().where(
        PromiseTarget.promise_id == Promise.id,
        PromiseTarget.schema_versao == SCHEMA_VERSAO_GUIDANCE,
        PromiseTarget.versao_pipeline == vigencia,
    )
    consulta = (
        sa.select(Promise)
        .where(
            Promise.vigente.is_(True),
            Promise.versao_pipeline == versao_sinais,
            ~ja_estruturada,
        )
        .order_by(Promise.id)
    )
    if ids is not None:
        consulta = consulta.where(Promise.id.in_(list(ids)))
    if not reprocessar_falhas:
        carta_aberta = sa.exists().where(
            DeadLetter.job == JOB_ESTRUTURAR,
            DeadLetter.referencia == sa.cast(Promise.id, sa.String),
            DeadLetter.resolvido_em.is_(None),
        )
        consulta = consulta.where(~carta_aberta)
    if limite is not None:
        consulta = consulta.limit(limite)
    with Session(engine) as sessao:
        return sessao.execute(consulta).scalars().all()


def _gravar_alvos(
    engine: sa.Engine,
    promise_id: int,
    passadas: list[ResultadoEstruturacao],
    vigencia: str,
    divergente: bool,
) -> None:
    agora = datetime.now(UTC)
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(
            insert(PromiseTarget)
            .values(
                [
                    {
                        "promise_id": promise_id,
                        "schema_versao": SCHEMA_VERSAO_GUIDANCE,
                        "versao_pipeline": vigencia,
                        "passada": indice + 1,
                        "payload": passada.resposta.model_dump(mode="json"),
                        "divergencia": divergente,
                        "criado_em": agora,
                    }
                    for indice, passada in enumerate(passadas)
                ]
            )
            .on_conflict_do_nothing()
        )
        resolver_carta_dlq(sessao, JOB_ESTRUTURAR, str(promise_id))


def _registrar_falha(engine: sa.Engine, promise_id: int, excecao: Exception) -> None:
    with Session(engine) as sessao, sessao.begin():
        registrar_carta_dlq(sessao, JOB_ESTRUTURAR, str(promise_id), str(excecao))


def _custo_usd(modelo: str, tokens_entrada: int, tokens_saida: int) -> Decimal:
    precos = PRECOS_USD_POR_MTOKEN.get(modelo)
    if precos is None:
        return Decimal("0")
    return (tokens_entrada * precos[0] + tokens_saida * precos[1]) / Decimal(1_000_000)


def _fabrica_producao(
    cliente: anthropic.Anthropic, modelo: str, observabilidade: Observabilidade
) -> FabricaChamador:
    def fabrica(promise_id: int, conteudo: str) -> Callable[[], GuidanceComUso]:
        base = chamador_api(cliente, modelo, conteudo)

        def chamar() -> GuidanceComUso:
            with observabilidade.geracao(f"guidance/{promise_id}", modelo, conteudo) as geracao:
                resposta = base()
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
    parser = argparse.ArgumentParser(description="Estruturação de guidance (P3.3a)")
    parser.add_argument(
        "--limite", type=int, default=None, help="máximo de promessas nesta execução"
    )
    parser.add_argument(
        "--ids",
        default=None,
        help="ids de promessa separados por vírgula (mini-golden antes do lote)",
    )
    parser.add_argument(
        "--reprocessar-falhas",
        action="store_true",
        help="inclui promessas com carta aberta na dlq",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    if not settings.anthropic_api_key:
        parser.error("defina ANTHROPIC_API_KEY no .env (chave em console.anthropic.com)")
    from alerts.gerar_alertas import versoes_padrao  # import local: evita ciclo

    modelo = settings.extraction_modelo
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    observabilidade = Observabilidade(settings)
    engine = sa.create_engine(settings.database_url)
    ids = [int(parte) for parte in args.ids.split(",")] if args.ids else None
    try:
        resultado = executar_estruturacao(
            engine,
            modelo=modelo,
            versao_sinais=versoes_padrao(modelo).sinais,
            fabrica_chamador=_fabrica_producao(cliente, modelo, observabilidade),
            limite=args.limite,
            ids=ids,
            reprocessar_falhas=args.reprocessar_falhas,
        )
    finally:
        engine.dispose()
        observabilidade.encerrar()
    print(
        f"estruturação: {resultado.estruturadas} promessas ({resultado.divergencias} "
        f"divergentes), {resultado.falhas} falhas (dlq), custo US$ {resultado.custo_usd:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
