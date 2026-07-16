"""Job de sinais longitudinais (Etapa 9.1) — recompute-all determinístico.

Lê o que as Etapas 4-8 já produziram (tone_scores + guidances dos payloads de
call) e materializa os sinais: tone_drifts (§7.3/§13.2), corporate_events
(trocas de porta-voz §7.3, retirada geral de guidance), promises/promise_status
(§13.3) e red_flags PROMESSA_ABANDONADA (§13.1). Sem rede e sem LLM —
custo_llm = 0 (§14: LLM nunca faz trabalho que código faz melhor).

Desenho (registrado no plano aprovado da etapa):
- **Recompute-all autocorretivo** (precedente financials_derived): cada run
  reprocessa o corpus inteiro por (versao_pipeline); barato — centenas de
  linhas. Idempotente por upsert nas chaves naturais.
- **Soft-supersede**: linha da MESMA versão que deixou de ser gerada vira
  `vigente=False` + `superseded_em` — nunca apagada (nada é deletado; sem
  isso red flag zumbi viraria lixo para o motor da Etapa 10).
- **versao_pipeline = "sinais-v1+seed-vN+<régua da fonte>"** — trocar a régua
  de tom (call-v2) ou editar um seed re-pendencia os sinais automaticamente
  (§7.4); os DOIS seeds andam na mesma versão (o loader recusa divergência).
- **Quarentena explícita**: transcript sem período derivável (título sem
  trimestre E sem data) fica FORA da série e contado em pipeline_runs.erros;
  título x data discrepantes são contados (detector de re-upload/typo).
- **Fila de curadoria**: speakers não-mapeados pelo seed+fallback são
  listados em pipeline_runs.erros por empresa.
- Falha em uma empresa vira carta na DLQ (referência = codigo_cvm) e o job
  segue para as demais (§18).
"""

import argparse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import (
    Company,
    CorporateEvent,
    Extraction,
    MediaAsset,
    Promise,
    PromiseStatus,
    RedFlag,
    SpeakerAlias,
    ToneDrift,
    ToneScore,
    Transcript,
)
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from signals.identidade import (
    ORIGEM_NAO_MAPEADO,
    Identidade,
    canonicalizar,
    carregar_seed_speakers,
)
from signals.periodo import Periodo, discrepancia_titulo_data, periodo_da_call, periodo_da_data
from signals.promessas import (
    EventoCall,
    GuidanceObservada,
    carregar_seed_metricas,
    rastrear_promessas,
)
from signals.tom import (
    PontoTom,
    avaliar_tom_da_empresa,
    detectar_trocas_porta_voz,
    estado_da_serie,
)

JOB_SINAIS = "computar_sinais"
VERSAO_SINAIS = "sinais-v1"
VERSAO_FONTE_PADRAO = "call-v1/claude-sonnet-5"
SCHEMA_TYPE_CALL = "call"
SEVERIDADE_PROMESSA_ABANDONADA = "alta"  # §13.2
TIPO_TROCA_SAIDA = "troca_porta_voz_saida"
TIPO_TROCA_ENTRADA = "troca_porta_voz_entrada"
TIPO_RETIRADA_GERAL = "retirada_geral_guidance"


def versao_pipeline_sinais(versao_fonte: str, versao_seed: str) -> str:
    """Régua completa dos sinais: regras + seeds + régua da fonte (§7.4)."""
    return f"{VERSAO_SINAIS}+seed-{versao_seed}+{versao_fonte}"


@dataclass(frozen=True)
class ResultadoSinais:
    empresas: int
    drifts: int
    drifts_candidatos: int
    drifts_confirmados: int
    trocas: int
    promessas: int
    statuses: int
    flags: int
    retiradas: int
    quarentenas: int
    superseded: int


@dataclass(frozen=True)
class _DadosEmpresa:
    company: Company
    pontos: list[PontoTom]
    eventos: list[EventoCall]
    guidances: list[GuidanceObservada]
    nao_mapeados: list[str]
    quarentenas: list[int]
    discrepancias: list[int]


def _periodo_do_evento(titulo: str | None, data: Any) -> tuple[Periodo | None, bool]:
    """(período, discrepância título x data) — quarentena quando não deriva."""
    periodo = periodo_da_call(titulo)
    if periodo is not None:
        return periodo, discrepancia_titulo_data(periodo, data)
    if data is not None:
        return periodo_da_data(data), False
    return None, False


def montar_pontos_tom(
    linhas: Iterable[tuple[ToneScore, str | None, Any, str | None]],
    identidades: Mapping[str, Identidade],
) -> tuple[list[PontoTom], list[int], list[int]]:
    """(ToneScore, titulo, event_date, idioma) → série de PontoTom.

    Compartilhado entre o job de sinais e o read-model do dossiê (§16.1):
    período do título com fallback de data e identidade canônica IDÊNTICOS —
    a tela nunca diverge do sinal. Retorna (pontos, quarentenas,
    discrepancias) com transcript_ids possivelmente repetidos (chamador
    deduplica como precisar).
    """
    pontos: list[PontoTom] = []
    quarentenas: list[int] = []
    discrepancias: list[int] = []
    for score, titulo, data, idioma in linhas:
        periodo, discrepante = _periodo_do_evento(titulo, data)
        if periodo is None:
            quarentenas.append(score.transcript_id)
            continue
        if discrepante:
            discrepancias.append(score.transcript_id)
        identidade = identidades[score.speaker]
        pontos.append(
            PontoTom(
                transcript_id=score.transcript_id,
                periodo=periodo,
                event_type=score.event_type,
                speaker=identidade.canonico,
                cargo=identidade.cargo,
                notas={
                    "confianca": score.dim_confianca,
                    "hedging": score.dim_hedging,
                    "evasao": score.dim_evasao,
                    "especificidade": score.dim_especificidade,
                },
                incerto=score.incerto,
                degradado=score.fonte_degradada,
                idioma=idioma,
            )
        )
    return pontos, quarentenas, discrepancias


def _carregar_empresas(
    engine: sa.Engine,
    versao_fonte: str,
    seed_speakers: dict[int, dict[str, tuple[str, str | None]]],
) -> list[_DadosEmpresa]:
    with Session(engine) as sessao:
        linhas_tom = sessao.execute(
            sa.select(ToneScore, MediaAsset.titulo, MediaAsset.event_date, MediaAsset.idioma)
            .join(Transcript, Transcript.id == ToneScore.transcript_id)
            .join(MediaAsset, MediaAsset.id == Transcript.media_asset_id)
            .where(ToneScore.versao_pipeline == versao_fonte)
        ).all()
        linhas_call = sessao.execute(
            sa.select(
                Extraction.transcript_id,
                Extraction.payload,
                MediaAsset.company_id,
                MediaAsset.titulo,
                MediaAsset.event_date,
                Transcript.fonte_degradada,
            )
            .join(Transcript, Transcript.id == Extraction.transcript_id)
            .join(MediaAsset, MediaAsset.id == Transcript.media_asset_id)
            .where(
                Extraction.schema_type == SCHEMA_TYPE_CALL,
                Extraction.passada == 1,
                Extraction.versao_pipeline == versao_fonte,
            )
        ).all()
        ids_empresas = {t[0].company_id for t in linhas_tom} | {c.company_id for c in linhas_call}
        companies = {
            c.id: c
            for c in sessao.execute(
                sa.select(Company).where(Company.id.in_(ids_empresas))
            ).scalars()
        }

    # tom degradado por transcript (a flag final da Etapa 8 mora em tone_scores)
    degradado_por_transcript: dict[int, bool] = {}
    for score, _titulo, _data, _idioma in linhas_tom:
        anterior = degradado_por_transcript.get(score.transcript_id, False)
        degradado_por_transcript[score.transcript_id] = anterior or score.fonte_degradada
    event_type_por_transcript = {
        score.transcript_id: score.event_type for score, _t, _d, _i in linhas_tom
    }

    dados: list[_DadosEmpresa] = []
    for company_id, company in sorted(companies.items()):
        tone_da_empresa = [
            (score, titulo, data, idioma)
            for score, titulo, data, idioma in linhas_tom
            if score.company_id == company_id
        ]
        identidades = canonicalizar(
            sorted({score.speaker for score, _t, _d, _i in tone_da_empresa}),
            seed_speakers.get(company.codigo_cvm, {}),
        )
        nao_mapeados = sorted(
            {nome for nome, ident in identidades.items() if ident.origem == ORIGEM_NAO_MAPEADO}
        )

        pontos, quarentenas, discrepancias = montar_pontos_tom(tone_da_empresa, identidades)

        eventos: list[EventoCall] = []
        guidances: list[GuidanceObservada] = []
        for linha in linhas_call:
            if linha.company_id != company_id:
                continue
            periodo, _disc = _periodo_do_evento(linha.titulo, linha.event_date)
            if periodo is None:
                quarentenas.append(linha.transcript_id)
                continue
            degradado = degradado_por_transcript.get(linha.transcript_id, linha.fonte_degradada)
            event_type = event_type_por_transcript.get(linha.transcript_id, "tri")
            eventos.append(
                EventoCall(
                    transcript_id=linha.transcript_id,
                    periodo=periodo,
                    event_type=event_type,
                    degradado=degradado,
                )
            )
            for g in linha.payload.get("guidances", []):
                guidances.append(
                    GuidanceObservada(
                        transcript_id=linha.transcript_id,
                        periodo=periodo,
                        event_type=event_type,
                        metrica_bruta=g["metrica"],
                        valor=g.get("valor"),
                        prazo=g.get("prazo"),
                        trecho=g["trecho"]["texto"],
                        timestamp_inicio_seg=g["trecho"].get("timestamp_inicio_seg"),
                    )
                )
        dados.append(
            _DadosEmpresa(
                company=company,
                pontos=pontos,
                eventos=eventos,
                guidances=guidances,
                nao_mapeados=nao_mapeados,
                quarentenas=sorted(set(quarentenas)),
                discrepancias=sorted(set(discrepancias)),
            )
        )
    return dados


def _materializar_seed_speakers(
    sessao: Session,
    seed: dict[int, dict[str, tuple[str, str | None]]],
    brutos_por_codigo: dict[int, list[tuple[str, str, str | None]]],
    versao_seed: str,
) -> list[int]:
    """Grava o seed curado em speaker_aliases; devolve códigos sem empresa."""
    codigos = sorted(seed)
    empresas = {
        c.codigo_cvm: c.id
        for c in sessao.execute(sa.select(Company).where(Company.codigo_cvm.in_(codigos))).scalars()
    }
    sem_empresa = [codigo for codigo in codigos if codigo not in empresas]
    agora = datetime.now(tz=UTC)
    for codigo, linhas in brutos_por_codigo.items():
        if codigo not in empresas:
            continue
        for alias, canonico, cargo in linhas:
            sessao.execute(
                insert(SpeakerAlias)
                .values(
                    company_id=empresas[codigo],
                    alias=alias,
                    canonico=canonico,
                    cargo=cargo,
                    versao_seed=versao_seed,
                    criado_em=agora,
                )
                .on_conflict_do_update(
                    index_elements=["company_id", "alias", "versao_seed"],
                    set_={"canonico": canonico, "cargo": cargo},
                )
            )
    return sem_empresa


def _seed_speakers_bruto(caminho: Any = None) -> dict[int, list[tuple[str, str, str | None]]]:
    """Linhas cruas do seed (alias como escrito) para materializar na tabela."""
    import csv
    from pathlib import Path

    from signals.identidade import _SEED_PADRAO

    arquivo: Path = caminho or _SEED_PADRAO
    corpo = [
        linha
        for linha in arquivo.read_text(encoding="utf-8").splitlines()
        if linha and not linha.startswith("#")
    ]
    saida: dict[int, list[tuple[str, str, str | None]]] = {}
    for registro in csv.DictReader(corpo, delimiter=";"):
        saida.setdefault(int(registro["codigo_cvm"]), []).append(
            (registro["alias"], registro["canonico"], registro["cargo"] or None)
        )
    return saida


def _supersede(
    sessao: Session,
    modelo: type,
    versao: str,
    vivos: set[tuple[Any, ...]],
    chave: tuple[str, ...],
    agora: datetime,
) -> int:
    """Inativa linhas da MESMA versão que não foram regeneradas nesta run."""
    linhas: list[Any] = list(
        sessao.execute(
            sa.select(modelo).where(
                modelo.versao_pipeline == versao,  # type: ignore[attr-defined]
                modelo.vigente.is_(True),  # type: ignore[attr-defined]
            )
        ).scalars()
    )
    superseded = 0
    for linha in linhas:
        if tuple(getattr(linha, campo) for campo in chave) not in vivos:
            linha.vigente = False
            linha.superseded_em = agora
            superseded += 1
    return superseded


def executar_sinais(
    engine: sa.Engine, *, versao_fonte: str = VERSAO_FONTE_PADRAO
) -> ResultadoSinais:
    """Recomputa todos os sinais derivados das calls (idempotente, custo 0)."""
    versao_seed_speakers, seed_speakers = carregar_seed_speakers()
    versao_seed_metricas, seed_metricas = carregar_seed_metricas()
    if versao_seed_speakers != versao_seed_metricas:
        msg = (
            "seeds com versões divergentes: speakers "
            f"{versao_seed_speakers} x metricas {versao_seed_metricas} — "
            "a régua é uma só (§7.4)"
        )
        raise ValueError(msg)
    versao = versao_pipeline_sinais(versao_fonte, versao_seed_speakers)
    agora = datetime.now(tz=UTC)

    with registrar_execucao(engine, JOB_SINAIS) as execucao:
        dados = _carregar_empresas(engine, versao_fonte, seed_speakers)

        totais = {
            "drifts": 0,
            "candidatos": 0,
            "confirmados": 0,
            "trocas": 0,
            "promessas": 0,
            "statuses": 0,
            "flags": 0,
            "retiradas": 0,
            "superseded": 0,
        }
        erros: dict[str, Any] = {
            "estados": {},
            "speakers_nao_mapeados": {},
            "quarentena_transcripts": [],
            "discrepancia_titulo_data": [],
        }

        vivos_drift: set[tuple[Any, ...]] = set()
        vivos_evento: set[tuple[Any, ...]] = set()
        vivos_flag: set[tuple[Any, ...]] = set()
        vivos_promessa: set[tuple[Any, ...]] = set()
        vivos_status: set[tuple[Any, ...]] = set()
        falhas: list[int] = []

        with Session(engine) as sessao, sessao.begin():
            sem_empresa = _materializar_seed_speakers(
                sessao, seed_speakers, _seed_speakers_bruto(), versao_seed_speakers
            )
            if sem_empresa:
                erros["seed_sem_empresa"] = sem_empresa

        for empresa in dados:
            company = empresa.company
            try:
                with Session(engine) as sessao, sessao.begin():
                    vereditos = avaliar_tom_da_empresa(empresa.pontos)
                    trocas = detectar_trocas_porta_voz(empresa.pontos)
                    resultado_promessas = rastrear_promessas(
                        empresa.eventos,
                        empresa.guidances,
                        seed_metricas.get(company.codigo_cvm, {}),
                    )

                    for v in vereditos:
                        chave = (v.transcript_id, v.speaker, v.dimensao)
                        vivos_drift.add(chave)
                        valores = {
                            "company_id": company.id,
                            "cargo": v.cargo,
                            "periodo": v.periodo,
                            "event_type": v.event_type,
                            "nota": v.nota,
                            "media_baseline": v.media_baseline,
                            "sigma": v.sigma,
                            "n_baseline": v.n_baseline,
                            "tier_baseline": v.tier_baseline,
                            "baseline_transcript_ids": list(v.baseline_transcript_ids),
                            "z": v.z,
                            "threshold": v.threshold,
                            "drift": v.drift,
                            "confirmado": v.confirmado,
                            "prev_transcript_id": v.prev_transcript_id,
                            "ponto_incerto": v.ponto_incerto,
                            "ponto_degradado": v.ponto_degradado,
                            "dedup_speakers": v.dedup_speakers,
                            "vigente": True,
                            "superseded_em": None,
                        }
                        sessao.execute(
                            insert(ToneDrift)
                            .values(
                                transcript_id=v.transcript_id,
                                speaker=v.speaker,
                                dimensao=v.dimensao,
                                versao_pipeline=versao,
                                criado_em=agora,
                                **valores,
                            )
                            .on_conflict_do_update(
                                index_elements=[
                                    "transcript_id",
                                    "speaker",
                                    "dimensao",
                                    "versao_pipeline",
                                ],
                                set_=valores,
                            )
                        )
                    totais["drifts"] += len(vereditos)
                    totais["candidatos"] += sum(v.drift for v in vereditos)
                    totais["confirmados"] += sum(v.confirmado for v in vereditos)

                    for troca in trocas:
                        tipo = TIPO_TROCA_SAIDA if troca.tipo == "saida" else TIPO_TROCA_ENTRADA
                        chave = (company.id, tipo, troca.speaker)
                        vivos_evento.add(chave)
                        cargo = f" ({troca.cargo})" if troca.cargo else ""
                        verbo = (
                            "deixa de aparecer nas calls a partir de"
                            if troca.tipo == "saida"
                            else "passa a aparecer nas calls em"
                        )
                        valores_evento = {
                            "data": None,
                            "periodo": troca.periodo,
                            "descricao": f"{troca.speaker}{cargo} {verbo} {troca.periodo}",
                            "fonte_transcript_id": troca.fonte_transcript_id,
                            "detalhe": dict(troca.detalhe),
                            "status": troca.status,
                            "vigente": True,
                            "superseded_em": None,
                        }
                        sessao.execute(
                            insert(CorporateEvent)
                            .values(
                                company_id=company.id,
                                tipo=tipo,
                                referencia=troca.speaker,
                                versao_pipeline=versao,
                                criado_em=agora,
                                **valores_evento,
                            )
                            .on_conflict_do_update(
                                index_elements=[
                                    "company_id",
                                    "tipo",
                                    "referencia",
                                    "versao_pipeline",
                                ],
                                set_=valores_evento,
                            )
                        )
                    totais["trocas"] += len(trocas)

                    for retirada in resultado_promessas.retiradas:
                        chave = (company.id, TIPO_RETIRADA_GERAL, retirada.periodo)
                        vivos_evento.add(chave)
                        valores_evento = {
                            "data": None,
                            "periodo": retirada.periodo,
                            "descricao": (
                                f"{len(retirada.metricas)} metas somem do discurso em "
                                f"{retirada.periodo}: {', '.join(retirada.metricas)}"
                            ),
                            "fonte_transcript_id": retirada.fonte_transcript_id,
                            "detalhe": dict(retirada.detalhe),
                            "status": "detectado",
                            "vigente": True,
                            "superseded_em": None,
                        }
                        sessao.execute(
                            insert(CorporateEvent)
                            .values(
                                company_id=company.id,
                                tipo=TIPO_RETIRADA_GERAL,
                                referencia=retirada.periodo,
                                versao_pipeline=versao,
                                criado_em=agora,
                                **valores_evento,
                            )
                            .on_conflict_do_update(
                                index_elements=[
                                    "company_id",
                                    "tipo",
                                    "referencia",
                                    "versao_pipeline",
                                ],
                                set_=valores_evento,
                            )
                        )
                    totais["retiradas"] += len(resultado_promessas.retiradas)

                    ids_promessas: dict[str, int] = {}
                    for promessa in resultado_promessas.promessas:
                        vivos_promessa.add((company.id, promessa.metrica))
                        valores_promessa = {
                            "texto_original": promessa.texto_original,
                            "prazo_declarado": promessa.prazo_declarado,
                            "transcript_origem_id": promessa.transcript_origem_id,
                            "trecho": promessa.texto_original,
                            "timestamp_inicio_seg": promessa.timestamp_inicio_seg,
                            "periodo_origem": promessa.periodo_origem,
                            "vigente": True,
                            "superseded_em": None,
                        }
                        linha_promessa = sessao.execute(
                            insert(Promise)
                            .values(
                                company_id=company.id,
                                metrica=promessa.metrica,
                                versao_pipeline=versao,
                                criado_em=agora,
                                **valores_promessa,
                            )
                            .on_conflict_do_update(
                                index_elements=["company_id", "metrica", "versao_pipeline"],
                                set_=valores_promessa,
                            )
                            .returning(Promise.id)
                        )
                        ids_promessas[promessa.metrica] = linha_promessa.scalar_one()

                        promise_id = ids_promessas[promessa.metrica]
                        for status in promessa.statuses:
                            vivos_status.add((promise_id, status.periodo))
                            valores_status = {
                                "status": status.status,
                                "evidencia_transcript_id": status.transcript_id,
                                "valor": status.valor,
                                "trecho": status.trecho,
                                "timestamp_inicio_seg": status.timestamp_inicio_seg,
                                "detalhe": dict(status.detalhe) or None,
                                "vigente": True,
                                "superseded_em": None,
                                "versao_pipeline": versao,
                            }
                            sessao.execute(
                                insert(PromiseStatus)
                                .values(
                                    promise_id=promise_id,
                                    periodo=status.periodo,
                                    criado_em=agora,
                                    **valores_status,
                                )
                                .on_conflict_do_update(
                                    index_elements=["promise_id", "periodo"],
                                    set_=valores_status,
                                )
                            )
                            totais["statuses"] += 1
                    totais["promessas"] += len(resultado_promessas.promessas)

                    for flag in resultado_promessas.flags:
                        chave = (company.id, "promessa_abandonada", flag.metrica)
                        vivos_flag.add(chave)
                        valores_flag = {
                            "severidade": SEVERIDADE_PROMESSA_ABANDONADA,
                            "transcript_origem_id": flag.transcript_origem_id,
                            "trecho": flag.trecho,
                            "timestamp_inicio_seg": flag.timestamp_inicio_seg,
                            "ativa": flag.ativa,
                            "periodo_abertura": flag.periodo_abertura,
                            "periodo_resolucao": flag.periodo_resolucao,
                            "vigente": True,
                            "superseded_em": None,
                        }
                        sessao.execute(
                            insert(RedFlag)
                            .values(
                                company_id=company.id,
                                tipo="promessa_abandonada",
                                referencia=flag.metrica,
                                versao_pipeline=versao,
                                criado_em=agora,
                                **valores_flag,
                            )
                            .on_conflict_do_update(
                                index_elements=[
                                    "company_id",
                                    "tipo",
                                    "referencia",
                                    "versao_pipeline",
                                ],
                                set_=valores_flag,
                            )
                        )
                    totais["flags"] += len(resultado_promessas.flags)

                    resolver_carta_dlq(sessao, JOB_SINAIS, str(company.codigo_cvm))

                erros["estados"][company.nome_pregao] = estado_da_serie(empresa.pontos)
                if empresa.nao_mapeados:
                    erros["speakers_nao_mapeados"][company.nome_pregao] = empresa.nao_mapeados
                erros["quarentena_transcripts"] += empresa.quarentenas
                erros["discrepancia_titulo_data"] += empresa.discrepancias
            except Exception as exc:  # falha isolada vira carta (§18)
                falhas.append(company.codigo_cvm)
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_SINAIS, str(company.codigo_cvm), repr(exc))

        if falhas:
            # empresa com falha não regenerou as linhas dela: inativá-las seria
            # mentir — o supersede fica para a próxima run limpa (autocorretivo)
            erros["empresas_com_falha"] = sorted(falhas)
        else:
            with Session(engine) as sessao, sessao.begin():
                totais["superseded"] += _supersede(
                    sessao,
                    ToneDrift,
                    versao,
                    vivos_drift,
                    ("transcript_id", "speaker", "dimensao"),
                    agora,
                )
                totais["superseded"] += _supersede(
                    sessao,
                    CorporateEvent,
                    versao,
                    vivos_evento,
                    ("company_id", "tipo", "referencia"),
                    agora,
                )
                totais["superseded"] += _supersede(
                    sessao,
                    RedFlag,
                    versao,
                    vivos_flag,
                    ("company_id", "tipo", "referencia"),
                    agora,
                )
                totais["superseded"] += _supersede(
                    sessao,
                    Promise,
                    versao,
                    vivos_promessa,
                    ("company_id", "metrica"),
                    agora,
                )
                totais["superseded"] += _supersede(
                    sessao,
                    PromiseStatus,
                    versao,
                    vivos_status,
                    ("promise_id", "periodo"),
                    agora,
                )

        execucao.docs_processados = (
            totais["drifts"]
            + totais["trocas"]
            + totais["promessas"]
            + totais["statuses"]
            + totais["flags"]
            + totais["retiradas"]
        )
        execucao.erros = erros
        execucao.custo_llm = Decimal(0)

        return ResultadoSinais(
            empresas=len(dados),
            drifts=totais["drifts"],
            drifts_candidatos=totais["candidatos"],
            drifts_confirmados=totais["confirmados"],
            trocas=totais["trocas"],
            promessas=totais["promessas"],
            statuses=totais["statuses"],
            flags=totais["flags"],
            retiradas=totais["retiradas"],
            quarentenas=len(erros["quarentena_transcripts"]),
            superseded=totais["superseded"],
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Computa os sinais longitudinais (Etapa 9.1)")
    parser.add_argument(
        "--versao-fonte",
        default=VERSAO_FONTE_PADRAO,
        help="régua da fonte (versao_pipeline das extrações de call)",
    )
    args = parser.parse_args()

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    resultado = executar_sinais(engine, versao_fonte=args.versao_fonte)
    print(
        f"sinais: {resultado.empresas} empresas | tone_drifts {resultado.drifts} "
        f"({resultado.drifts_candidatos} candidatos, {resultado.drifts_confirmados} "
        f"confirmados) | trocas de porta-voz {resultado.trocas} | promessas "
        f"{resultado.promessas} ({resultado.statuses} statuses, {resultado.flags} "
        f"flags, {resultado.retiradas} retiradas gerais) | quarentena "
        f"{resultado.quarentenas} | superseded {resultado.superseded} | custo US$ 0"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
