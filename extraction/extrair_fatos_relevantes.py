"""Job da Etapa 6: Fatos Relevantes 'parseado' → extractions + status 'extraido'.

Fluxo por documento (transação própria — interrupção não perde progresso):
texto vigente (docling > pymupdf4llm, parsing/textos.py) → DUAS passadas
independentes no LLM (§6.5) → divergência calculada por CÓDIGO (tipo_evento ou
materialidade.nivel diferentes) → grava as 2 linhas em extractions com o
payload validado e citação paginada.

Idempotente e autocorretivo: pendente = FR com texto e SEM extração na
(schema_versao, versao_pipeline) vigentes — trocar prompt ou modelo
re-pendencia o corpus e as linhas antigas FICAM (§7.4/§18). Falha de
validação (retry 1x já dentro da passada, §14) ou erro de API vira carta na
DLQ com status intocado; o doc sai dos pendentes até `--reprocessar-falhas`.
`pipeline_runs.custo_llm` registra o gasto real em US$ (tentativas perdidas
inclusive).

Uso:

    uv run python -m extraction.extrair_fatos_relevantes --limite 20
    uv run python -m extraction.extrair_fatos_relevantes --reprocessar-falhas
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
from core.models import DeadLetter, Document, DocumentText, Extraction
from extraction.fato_relevante import (
    SCHEMA_TYPE_FR,
    SCHEMA_VERSAO_FR,
    ExtracaoInvalida,
    RespostaComUso,
    ResultadoExtracao,
    chamador_api,
    divergem,
    extrair_fato_relevante,
    versao_pipeline,
)
from extraction.observabilidade import Observabilidade
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from parsing.textos import texto_vigente

JOB_EXTRAIR_FR = "extrair_fatos_relevantes"
CATEGORIA_FR = "Fato Relevante"
PASSADAS = 2  # dupla passada (§6.5): estabilidade da leitura vira sinal, não fé

# USD por milhão de tokens (entrada, saída) — preço de tabela do modelo pinado.
# O introdutório do Sonnet 5 (até 2026-08-31) cobra MENOS que isto: o registro
# nunca subestima o gasto. Modelo fora da tabela → custo 0 (não se inventa preço).
PRECOS_USD_POR_MTOKEN: dict[str, tuple[Decimal, Decimal]] = {
    "claude-sonnet-5": (Decimal("3.00"), Decimal("15.00")),
}

FabricaChamador = Callable[[int, str], Callable[[], RespostaComUso]]


@dataclass(frozen=True)
class ResultadoJobExtracao:
    extraidos: int  # docs com as 2 passadas gravadas + status='extraido'
    divergencias: int  # subconjunto onde as passadas discordaram (revisão, Etapa 10)
    falhas: int  # falhas desta execução (carta na dlq; status intocado)
    sem_texto: int  # anomalia: selecionado sem texto vigente (não deveria ocorrer)
    custo_usd: Decimal


def executar_extracao(
    engine: sa.Engine,
    *,
    modelo: str,
    fabrica_chamador: FabricaChamador,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
) -> ResultadoJobExtracao:
    """Extrai os FRs pendentes (mais recentes primeiro), registrando em pipeline_runs.

    `fabrica_chamador(protocolo, texto)` produz a chamada de UMA passada — os
    testes injetam um dublê com payloads reais; a produção usa a API da
    Anthropic (main). A gravação usa on_conflict_do_nothing: dois jobs com
    pendentes sobrepostos nunca duplicam nem se derrubam.
    """
    vigencia = versao_pipeline(modelo)
    with registrar_execucao(engine, JOB_EXTRAIR_FR) as execucao:
        pendentes = _pendentes(engine, vigencia, limite, reprocessar_falhas)
        extraidos = divergencias = falhas = sem_texto = 0
        tokens_entrada = tokens_saida = 0
        for doc in pendentes:
            with engine.connect() as conn:
                vigente = texto_vigente(conn, doc.id)
            if vigente is None:
                sem_texto += 1  # anti-join já exige texto; contado por segurança
                continue
            chamar = fabrica_chamador(doc.protocolo_enet, vigente.texto)
            passadas: list[ResultadoExtracao] = []
            falha: Exception | None = None
            for _ in range(PASSADAS):
                try:
                    passadas.append(extrair_fato_relevante(chamar, vigente.texto, vigente.paginas))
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
                _registrar_falha(engine, doc.protocolo_enet, falha)
                continue
            divergente = divergem(passadas[0].extracao, passadas[1].extracao)
            divergencias += int(divergente)
            _gravar_extracoes(engine, doc.id, doc.protocolo_enet, passadas, vigencia, divergente)
            extraidos += 1

        custo = _custo_usd(modelo, tokens_entrada, tokens_saida)
        execucao.docs_processados = extraidos
        execucao.custo_llm = custo
        anomalias = {
            "falhas_extracao": falhas,
            "sem_texto": sem_texto,
            "divergencias": divergencias,
        }
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoJobExtracao(extraidos, divergencias, falhas, sem_texto, custo)


def _pendentes(
    engine: sa.Engine,
    vigencia: str,
    limite: int | None,
    reprocessar_falhas: bool,
) -> Sequence[sa.Row[tuple[int, int]]]:
    """FRs com texto e sem extração na (schema_versao, versao_pipeline) vigentes.

    Inclui 'extraido' de propósito: mudar prompt/modelo deixa a versão vigente
    ausente e o corpus volta a ser pendente (autocorretivo, como o parse).
    Carta aberta exclui o doc — retry é decisão explícita, não loop.
    """
    tem_texto = sa.exists().where(DocumentText.document_id == Document.id)
    ja_extraido = sa.exists().where(
        Extraction.document_id == Document.id,
        Extraction.schema_type == SCHEMA_TYPE_FR,
        Extraction.schema_versao == SCHEMA_VERSAO_FR,
        Extraction.versao_pipeline == vigencia,
    )
    consulta = (
        sa.select(Document.id, Document.protocolo_enet)
        .where(
            Document.categoria == CATEGORIA_FR,
            Document.status.in_(("parseado", "extraido")),
            tem_texto,
            ~ja_extraido,
        )
        .order_by(Document.data_entrega.desc(), Document.protocolo_enet.desc())
    )
    if not reprocessar_falhas:
        carta_aberta = sa.exists().where(
            DeadLetter.job == JOB_EXTRAIR_FR,
            DeadLetter.referencia == sa.cast(Document.protocolo_enet, sa.String),
            DeadLetter.resolvido_em.is_(None),
        )
        consulta = consulta.where(~carta_aberta)
    if limite is not None:
        consulta = consulta.limit(limite)
    with engine.connect() as conn:
        return conn.execute(consulta).all()


def _gravar_extracoes(
    engine: sa.Engine,
    doc_id: int,
    protocolo_enet: int,
    passadas: list[ResultadoExtracao],
    vigencia: str,
    divergente: bool,
) -> None:
    agora = datetime.now(UTC)
    with Session(engine) as sessao, sessao.begin():
        sessao.execute(
            insert(Extraction)
            .values(
                [
                    {
                        "document_id": doc_id,
                        "schema_type": SCHEMA_TYPE_FR,
                        "schema_versao": SCHEMA_VERSAO_FR,
                        "versao_pipeline": vigencia,
                        "passada": indice + 1,
                        "payload": passada.extracao.model_dump(mode="json"),
                        "divergencia": divergente,
                        "criado_em": agora,
                    }
                    for indice, passada in enumerate(passadas)
                ]
            )
            .on_conflict_do_nothing()
        )
        sessao.execute(sa.update(Document).where(Document.id == doc_id).values(status="extraido"))
        resolver_carta_dlq(sessao, JOB_EXTRAIR_FR, str(protocolo_enet))


def _registrar_falha(engine: sa.Engine, protocolo_enet: int, excecao: Exception) -> None:
    with Session(engine) as sessao, sessao.begin():
        registrar_carta_dlq(sessao, JOB_EXTRAIR_FR, str(protocolo_enet), str(excecao))


def _custo_usd(modelo: str, tokens_entrada: int, tokens_saida: int) -> Decimal:
    precos = PRECOS_USD_POR_MTOKEN.get(modelo)
    if precos is None:
        return Decimal("0")
    return (tokens_entrada * precos[0] + tokens_saida * precos[1]) / Decimal(1_000_000)


def _fabrica_producao(
    cliente: anthropic.Anthropic, modelo: str, observabilidade: Observabilidade
) -> FabricaChamador:
    def fabrica(protocolo_enet: int, texto: str) -> Callable[[], RespostaComUso]:
        base = chamador_api(cliente, modelo, texto)

        def chamar() -> RespostaComUso:
            with observabilidade.geracao(f"fr/{protocolo_enet}", modelo, texto) as geracao:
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
    parser = argparse.ArgumentParser(description="Extração de Fatos Relevantes (Etapa 6)")
    parser.add_argument(
        "--limite", type=int, default=None, help="máximo de documentos nesta execução"
    )
    parser.add_argument(
        "--reprocessar-falhas",
        action="store_true",
        help="inclui documentos com carta aberta na dlq",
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
        resultado = executar_extracao(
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
        f"extração: {resultado.extraidos} extraídos ({resultado.divergencias} divergentes), "
        f"{resultado.falhas} falhas (dlq), {resultado.sem_texto} sem texto, "
        f"custo US$ {resultado.custo_usd:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
