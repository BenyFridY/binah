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

Retroativo via Batch API (§6.5, -50%), em duas fases + limpeza do rabo:

    uv run python -m extraction.extrair_fatos_relevantes --batch-enviar --limite 500
    uv run python -m extraction.extrair_fatos_relevantes --batch-coletar msgbatch_...
    uv run python -m extraction.extrair_fatos_relevantes --reprocessar-falhas

Piloto representativo antes do lote grande: --batch-enviar --limite 100
--ordem-aleatoria (amostra o corpus inteiro). A guarda BatchNaoColetado
impede enviar de novo antes de coletar (pagaria os mesmos docs em dobro).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import anthropic
import pydantic
import sqlalchemy as sa
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import DeadLetter, Document, DocumentText, Extraction
from extraction.fato_relevante import (
    MAX_TOKENS_RESPOSTA,
    PROMPT_FR_V1,
    SCHEMA_TYPE_FR,
    SCHEMA_VERSAO_FR,
    ExtracaoInvalida,
    RespostaComUso,
    ResultadoExtracao,
    TrechoNaoEncontrado,
    chamador_api,
    divergem,
    extrair_fato_relevante,
    montar_extracao,
    versao_pipeline,
)
from extraction.observabilidade import Observabilidade
from extraction.schemas import RespostaFR
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from parsing.textos import TextoVigente, texto_vigente

JOB_EXTRAIR_FR = "extrair_fatos_relevantes"
CATEGORIA_FR = "Fato Relevante"
PASSADAS = 2  # dupla passada (§6.5): estabilidade da leitura vira sinal, não fé

# USD por milhão de tokens (entrada, saída) — preço de tabela do modelo pinado.
# O introdutório do Sonnet 5 (até 2026-08-31) cobra MENOS que isto: o registro
# nunca subestima o gasto. Modelo fora da tabela → custo 0 (não se inventa preço).
PRECOS_USD_POR_MTOKEN: dict[str, tuple[Decimal, Decimal]] = {
    "claude-sonnet-5": (Decimal("3.00"), Decimal("15.00")),
}
FATOR_BATCH = Decimal("0.5")  # §6.5: o retroativo roda via Batch API com -50%

# O contrato Pydantic vira JSON Schema para o structured output do Batch (o
# caminho síncrono usa messages.parse, que faz o mesmo por dentro). Só tipos
# básicos + enums + additionalProperties=false — nada fora do suportado.
_SCHEMA_RESPOSTA_FR: dict[str, Any] = RespostaFR.model_json_schema()

FabricaChamador = Callable[[int, str], Callable[[], RespostaComUso]]


class BatchNaoColetado(Exception):
    """Guarda anti-desperdício: já existe batch enviado e não coletado.

    Enviar de novo re-submeteria os MESMOS pendentes (a coleta é quem grava
    as extrações que os tiram da fila) — pagamento em dobro garantido.
    """

    def __init__(self, batch_id: str) -> None:
        super().__init__(f"batch {batch_id} enviado e ainda não coletado")
        self.batch_id = batch_id


@dataclass(frozen=True)
class ResultadoEnvioBatch:
    batch_id: str | None  # None = nada pendente, nada submetido (nada pago)
    documentos: int
    solicitacoes: int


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
                    tokens_entrada += getattr(excecao, "tokens_entrada", 0)
                    tokens_saida += getattr(excecao, "tokens_saida", 0)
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
    ordem_aleatoria: bool = False,
) -> Sequence[sa.Row[tuple[int, int]]]:
    """FRs com texto e sem extração na (schema_versao, versao_pipeline) vigentes.

    Inclui 'extraido' de propósito: mudar prompt/modelo deixa a versão vigente
    ausente e o corpus volta a ser pendente (autocorretivo, como o parse).
    Carta aberta exclui o doc — retry é decisão explícita, não loop.
    `ordem_aleatoria` serve ao piloto do backfill: amostra o corpus inteiro
    (anos/empresas/parsers) em vez de só os mais recentes.
    """
    tem_texto = sa.exists().where(DocumentText.document_id == Document.id)
    ja_extraido = sa.exists().where(
        Extraction.document_id == Document.id,
        Extraction.schema_type == SCHEMA_TYPE_FR,
        Extraction.schema_versao == SCHEMA_VERSAO_FR,
        Extraction.versao_pipeline == vigencia,
    )
    ordem = (
        (sa.func.random(),)
        if ordem_aleatoria
        else (Document.data_entrega.desc(), Document.protocolo_enet.desc())
    )
    consulta = (
        sa.select(Document.id, Document.protocolo_enet)
        .where(
            Document.categoria == CATEGORIA_FR,
            Document.status.in_(("parseado", "extraido")),
            tem_texto,
            ~ja_extraido,
        )
        .order_by(*ordem)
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


def _batch_sem_coleta(engine: sa.Engine) -> str | None:
    """Último batch enviado (run 'sucesso') sem run de coleta correspondente."""
    consulta = sa.text(
        "SELECT enviado.erros->>'batch_enviado' "
        "FROM pipeline_runs enviado "
        "WHERE enviado.job = :job AND enviado.status = 'sucesso' "
        "  AND enviado.erros->>'batch_enviado' IS NOT NULL "
        "  AND NOT EXISTS ("
        "    SELECT 1 FROM pipeline_runs coletado "
        "    WHERE coletado.job = :job AND coletado.status = 'sucesso' "
        "      AND coletado.erros->>'batch_coletado' = enviado.erros->>'batch_enviado') "
        "ORDER BY enviado.id DESC LIMIT 1"
    )
    with engine.connect() as conn:
        aberto = conn.execute(consulta, {"job": JOB_EXTRAIR_FR}).scalar()
    return str(aberto) if aberto else None


def _solicitacao_batch(protocolo_enet: int, passada: int, modelo: str, texto: str) -> Request:
    return Request(
        custom_id=f"{protocolo_enet}-p{passada}",
        params=MessageCreateParamsNonStreaming(
            model=modelo,
            max_tokens=MAX_TOKENS_RESPOSTA,
            system=PROMPT_FR_V1,
            messages=[{"role": "user", "content": texto}],
            output_config={"format": {"type": "json_schema", "schema": _SCHEMA_RESPOSTA_FR}},
        ),
    )


def enviar_batch(
    engine: sa.Engine,
    *,
    modelo: str,
    submeter: Callable[[list[Request]], str],
    limite: int | None = None,
    reprocessar_falhas: bool = False,
    ordem_aleatoria: bool = False,
    forcar: bool = False,
) -> ResultadoEnvioBatch:
    """Submete UMA leva de pendentes como Message Batch (2 passadas por doc).

    Nada é gravado aqui: a coleta (`coletar_batch`) é quem valida citações e
    grava com a semântica do job. Recusa envio se houver batch anterior sem
    coleta (BatchNaoColetado) — re-submeter os mesmos pendentes pagaria tudo
    em dobro; `forcar=True` é operação consciente. Sem pendentes, NÃO submete
    (batch vazio não existe e nada é pago).
    """
    aberto = _batch_sem_coleta(engine)
    if aberto is not None and not forcar:
        raise BatchNaoColetado(aberto)
    vigencia = versao_pipeline(modelo)
    with registrar_execucao(engine, JOB_EXTRAIR_FR) as execucao:
        pendentes = _pendentes(engine, vigencia, limite, reprocessar_falhas, ordem_aleatoria)
        solicitacoes: list[Request] = []
        with engine.connect() as conn:
            for doc in pendentes:
                vigente = texto_vigente(conn, doc.id)
                if vigente is None:
                    continue
                for passada in range(1, PASSADAS + 1):
                    solicitacoes.append(
                        _solicitacao_batch(doc.protocolo_enet, passada, modelo, vigente.texto)
                    )
        if not solicitacoes:
            return ResultadoEnvioBatch(batch_id=None, documentos=0, solicitacoes=0)
        batch_id = submeter(solicitacoes)
        documentos = len(solicitacoes) // PASSADAS
        execucao.docs_processados = 0  # processar é papel da coleta
        execucao.erros = {
            "batch_enviado": batch_id,
            "batch_documentos": documentos,
            "batch_solicitacoes": len(solicitacoes),
        }
        return ResultadoEnvioBatch(batch_id, documentos, len(solicitacoes))


def _passada_do_resultado(
    resultado: Any, vigente: TextoVigente
) -> tuple[ResultadoExtracao | None, int, int, str | None]:
    """(extração, tokens_entrada, tokens_saida, motivo_da_falha) de UM resultado."""
    if getattr(resultado.result, "type", None) != "succeeded":
        return None, 0, 0, f"resultado do batch: {getattr(resultado.result, 'type', '?')}"
    mensagem = resultado.result.message
    entrada = int(mensagem.usage.input_tokens)
    saida = int(mensagem.usage.output_tokens)
    bloco = next((b for b in mensagem.content if getattr(b, "type", None) == "text"), None)
    if bloco is None:
        return None, entrada, saida, "resposta sem bloco de texto"
    try:
        resposta = RespostaFR.model_validate_json(bloco.text)
        extracao = montar_extracao(resposta, vigente.texto, vigente.paginas)
    except (pydantic.ValidationError, TrechoNaoEncontrado) as excecao:
        return None, entrada, saida, str(excecao)
    return (
        ResultadoExtracao(extracao, entrada, saida),
        entrada,
        saida,
        None,
    )


def coletar_batch(
    engine: sa.Engine,
    *,
    modelo: str,
    batch_id: str,
    resultados: Iterable[Any],
) -> ResultadoJobExtracao:
    """Grava os resultados de um batch terminado com a MESMA semântica do síncrono.

    Batch é UMA tentativa por passada (não há re-chamada aqui): falha de
    validação/citação vira carta e o rabo se limpa com `--reprocessar-falhas`
    síncrono, que tem o retry do §14. Idempotente: doc já extraído na vigência
    é pulado; coletar o mesmo batch duas vezes não duplica nem re-paga nada.
    Tokens de metades bem-sucedidas de docs que falharam CONTAM no custo.
    """
    vigencia = versao_pipeline(modelo)
    with registrar_execucao(engine, JOB_EXTRAIR_FR) as execucao:
        por_protocolo: dict[int, dict[int, Any]] = {}
        ignorados = 0
        for resultado in resultados:
            protocolo_txt, _, passada_txt = str(resultado.custom_id).partition("-p")
            if not protocolo_txt.isdigit() or not passada_txt.isdigit():
                ignorados += 1
                continue
            por_protocolo.setdefault(int(protocolo_txt), {})[int(passada_txt)] = resultado

        extraidos = divergencias = falhas = sem_texto = ja_extraidos = 0
        tokens_entrada = tokens_saida = 0
        for protocolo, grupo in sorted(por_protocolo.items()):
            with engine.connect() as conn:
                doc_id = conn.execute(
                    sa.select(Document.id).where(Document.protocolo_enet == protocolo)
                ).scalar_one_or_none()
                if doc_id is None:
                    ignorados += 1
                    continue
                if conn.execute(
                    sa.select(
                        sa.exists().where(
                            Extraction.document_id == doc_id,
                            Extraction.schema_type == SCHEMA_TYPE_FR,
                            Extraction.schema_versao == SCHEMA_VERSAO_FR,
                            Extraction.versao_pipeline == vigencia,
                        )
                    )
                ).scalar_one():
                    ja_extraidos += 1
                    continue
                vigente = texto_vigente(conn, doc_id)
            if vigente is None:
                sem_texto += 1
                continue

            passadas: list[ResultadoExtracao] = []
            motivo_falha: str | None = None
            for numero in range(1, PASSADAS + 1):
                resultado = grupo.get(numero)
                if resultado is None:
                    motivo_falha = f"passada {numero} ausente no batch"
                    break
                extracao, entrada, saida, motivo = _passada_do_resultado(resultado, vigente)
                tokens_entrada += entrada
                tokens_saida += saida
                if extracao is None:
                    motivo_falha = motivo
                    break
                passadas.append(extracao)
            if motivo_falha is not None:
                falhas += 1
                _registrar_falha(engine, protocolo, ExtracaoInvalida(motivo_falha))
                continue
            divergente = divergem(passadas[0].extracao, passadas[1].extracao)
            divergencias += int(divergente)
            _gravar_extracoes(engine, doc_id, protocolo, passadas, vigencia, divergente)
            extraidos += 1

        custo = _custo_usd(modelo, tokens_entrada, tokens_saida) * FATOR_BATCH
        execucao.docs_processados = extraidos
        execucao.custo_llm = custo
        anomalias = {
            "falhas_extracao": falhas,
            "sem_texto": sem_texto,
            "divergencias": divergencias,
            "ja_extraidos": ja_extraidos,
            "resultados_ignorados": ignorados,
        }
        anotacoes: dict[str, Any] = {chave: valor for chave, valor in anomalias.items() if valor}
        anotacoes["batch_coletado"] = batch_id  # libera a guarda do envio
        execucao.erros = anotacoes
        return ResultadoJobExtracao(extraidos, divergencias, falhas, sem_texto, custo)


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
    parser.add_argument(
        "--batch-enviar",
        action="store_true",
        help="submete a leva como Message Batch (-50%%; colete depois com --batch-coletar)",
    )
    parser.add_argument(
        "--batch-coletar",
        metavar="BATCH_ID",
        default=None,
        help="coleta um batch terminado e grava as extrações",
    )
    parser.add_argument(
        "--ordem-aleatoria",
        action="store_true",
        help="amostra pendentes do corpus inteiro (piloto), em vez dos mais recentes",
    )
    parser.add_argument(
        "--forcar-envio",
        action="store_true",
        help="envia mesmo com batch anterior não coletado (paga em dobro — consciente)",
    )
    args = parser.parse_args(argv)
    if args.batch_enviar and args.batch_coletar:
        parser.error("--batch-enviar e --batch-coletar são passos separados")

    settings = Settings()
    if not settings.anthropic_api_key:
        parser.error("defina ANTHROPIC_API_KEY no .env (chave em console.anthropic.com)")
    modelo = settings.extraction_modelo
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    observabilidade = Observabilidade(settings)
    engine = sa.create_engine(settings.database_url)
    try:
        if args.batch_enviar:
            try:
                envio = enviar_batch(
                    engine,
                    modelo=modelo,
                    submeter=lambda reqs: cliente.messages.batches.create(requests=reqs).id,
                    limite=args.limite,
                    reprocessar_falhas=args.reprocessar_falhas,
                    ordem_aleatoria=args.ordem_aleatoria,
                    forcar=args.forcar_envio,
                )
            except BatchNaoColetado as excecao:
                print(f"RECUSADO: {excecao} — colete antes ou use --forcar-envio")
                return 2
            if envio.batch_id is None:
                print("batch: nada pendente, nada submetido")
            else:
                print(
                    f"batch enviado: {envio.batch_id} ({envio.documentos} docs, "
                    f"{envio.solicitacoes} solicitações) — colete com "
                    f"--batch-coletar {envio.batch_id}"
                )
            return 0
        if args.batch_coletar:
            lote = cliente.messages.batches.retrieve(args.batch_coletar)
            if lote.processing_status != "ended":
                contagens = lote.request_counts
                print(
                    f"batch {args.batch_coletar} ainda {lote.processing_status} "
                    f"(processando: {contagens.processing}, ok: {contagens.succeeded}, "
                    f"erro: {contagens.errored}) — tente de novo depois"
                )
                return 3
            resultado = coletar_batch(
                engine,
                modelo=modelo,
                batch_id=args.batch_coletar,
                resultados=cliente.messages.batches.results(args.batch_coletar),
            )
        else:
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
