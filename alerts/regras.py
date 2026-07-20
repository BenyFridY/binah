"""Regras do motor de alertas (§13.2) — consultas determinísticas sobre sinais.

Cada regra lê a versão VIGENTE da régua do seu produtor (importada dele —
fonte única, §7.4): `vigente=true` sozinho NÃO basta, porque o soft-supersede
só atua dentro da mesma `versao_pipeline`. Zero LLM (§14): título/corpo vêm de
`alerts.textos` e a evidência é copiada POR CÓDIGO do sinal/payload — elo de
evidência quebrado vira falha honesta (carta DLQ), nunca alerta sem citação
(§13.2 exige ≥1 evidência com trecho + link).
"""

from dataclasses import dataclass
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.orm import Session

from alerts import textos
from core.models import (
    Company,
    Document,
    Extraction,
    FreDoc,
    MediaAsset,
    Promise,
    PromiseStatus,
    RedFlag,
    ToneDrift,
    Transcript,
)
from extraction.fato_relevante import SCHEMA_TYPE_FR
from signals.identidade import canonicalizar
from signals.periodo import Periodo, periodo_da_data

FUSO_SP = ZoneInfo("America/Sao_Paulo")

# A call sobre o trimestre P acontece 0-2 trimestres DEPOIS de P (mesma
# tolerância de signals.periodo). O corte por data em sinal trimestral usa a
# folga para nunca perder sinal fresco — sobra de fronteira morre na revisão
# humana (§7.6), que é o erro barato; perder alerta é o caro.
FOLGA_TRIMESTRES = 2

# Severidade de FATO_RELEVANTE_MATERIAL "conforme tipo" (§13.2). Leitura
# registrada: o parêntese da spec é exemplificativo — executivo/auditor/outro
# com materialidade alta também disparam; o feedback do piloto calibra.
SEVERIDADE_FR_POR_TIPO = {
    "rj": "alta",
    "investigacao": "alta",
    "auditor": "alta",
    "ma": "media_alta",
    "guidance": "media_alta",
    "executivo": "media_alta",
    "outro": "media",
}

SEVERIDADE_TOM_DRIFT = "alta"
SEVERIDADE_PROMESSA = "alta"
SEVERIDADE_RED_FLAG_NOVA = "media_alta"


@dataclass(frozen=True)
class Versoes:
    """Réguas vigentes dos produtores de sinal que o motor consome."""

    sinais: str  # tone_drifts / promises / red_flags de promessa (Etapa 9.1)
    fonte: str  # extração de call de onde sai a citação do tom (Etapa 8)
    diff: str  # red_flags de mudanca_fator_risco (Etapa 9.2)
    fr: str  # extração de fato relevante (Etapa 6)
    guidance: str = ""  # alvos estruturados de promessa (P3.3); "" = sem confronto


class EloQuebrado(Exception):
    """Cadeia de evidência incompleta — o candidato vira carta, nunca alerta."""


@dataclass(frozen=True)
class CandidatoAlerta:
    company_id: int
    codigo_cvm: int
    tipo: str
    severidade: str
    titulo: str
    corpo: str
    evidencias: list[dict[str, Any]]
    referencia: str
    detalhe: dict[str, Any]
    data_mundo: date | None
    periodo_mundo: Periodo | None

    @property
    def chave_dlq(self) -> str:
        return f"{self.tipo}:{self.codigo_cvm}:{self.referencia}"

    def dentro(self, limite: date) -> bool:
        """Tempo-de-mundo do sinal >= limite (data exata ou trimestre + folga)."""
        if self.data_mundo is not None:
            return self.data_mundo >= limite
        if self.periodo_mundo is not None:
            return self.periodo_mundo.ordinal >= periodo_da_data(limite).ordinal - FOLGA_TRIMESTRES
        return True  # sem tempo-de-mundo derivável: incluir (visível > silêncio)


@dataclass(frozen=True)
class FalhaCandidato:
    tipo: str
    codigo_cvm: int
    referencia: str
    erro: str

    @property
    def chave_dlq(self) -> str:
        return f"{self.tipo}:{self.codigo_cvm}:{self.referencia}"


def _parse_periodo(label: str | None) -> Periodo | None:
    """'2026T1' → Periodo; '2025' (flag anual do FRE) → 4º tri do ano."""
    if not label:
        return None
    if "T" in label:
        ano, tri = label.split("T", 1)
        if ano.isdigit() and tri.isdigit():
            return Periodo(ano=int(ano), trimestre=int(tri))
        return None
    if label.isdigit():
        return Periodo(ano=int(label), trimestre=4)
    return None


def _link_do_transcript(sessao: Session, transcript_id: int, ts: float | None) -> str | None:
    """Link clicável da origem da call; YouTube ganha âncora de tempo."""
    transcript = sessao.get(Transcript, transcript_id)
    if transcript is None:
        return None
    if transcript.media_asset_id is not None:
        asset = sessao.get(MediaAsset, transcript.media_asset_id)
        if asset is None:
            return None
        if asset.fonte == "youtube" and ts is not None:
            return f"{asset.url_origem}&t={int(ts)}s"
        return asset.url_origem
    if transcript.document_id is not None:
        doc = sessao.get(Document, transcript.document_id)
        return doc.link_download if doc is not None else None
    return None


def _link_da_flag(sessao: Session, flag: RedFlag) -> str | None:
    if flag.fre_doc_origem_id is not None:
        fre = sessao.get(FreDoc, flag.fre_doc_origem_id)
        return fre.link_download if fre is not None else None
    if flag.doc_origem_id is not None:
        doc = sessao.get(Document, flag.doc_origem_id)
        return doc.link_download if doc is not None else None
    if flag.transcript_origem_id is not None:
        return _link_do_transcript(sessao, flag.transcript_origem_id, flag.timestamp_inicio_seg)
    return None


# ---------------------------------------------------------------------------
# R1 — TOM_DRIFT (alta; cooldown 1/tri/empresa/dimensão)
# ---------------------------------------------------------------------------


def _evidencia_drift(
    sessao: Session,
    drift: ToneDrift,
    seed_empresa: dict[str, tuple[str, str | None]],
    versao_fonte: str,
) -> tuple[dict[str, Any], textos.DriftSpeaker]:
    """Cadeia de 3 saltos: drift → payload da call (via identidade canônica) →
    trecho + timestamp + link. Qualquer elo ausente levanta EloQuebrado."""
    extracao = (
        sessao.execute(
            sa.select(Extraction).where(
                Extraction.transcript_id == drift.transcript_id,
                Extraction.schema_type == "call",
                Extraction.passada == 1,
                Extraction.versao_pipeline == versao_fonte,
            )
        )
        .scalars()
        .first()
    )
    if extracao is None:
        raise EloQuebrado(
            f"extracao da call ausente (transcript {drift.transcript_id}, {versao_fonte})"
        )
    payload = extracao.payload
    nomes = {
        p["speaker_label"]: p["nome"]
        for p in payload.get("participantes", [])
        if p.get("speaker_label")
    }
    derivados: list[tuple[dict[str, Any], str]] = [
        (tom, nomes.get(tom["speaker_label"]) or tom["speaker_label"])
        for tom in payload.get("tom_por_speaker", [])
    ]
    mapa = canonicalizar([nome for _tom, nome in derivados], seed_empresa)
    alvo = next((tom for tom, nome in derivados if mapa[nome].canonico == drift.speaker), None)
    if alvo is None:
        raise EloQuebrado(f"speaker '{drift.speaker}' sem tom no payload da call")
    avaliacao = alvo[drift.dimensao]
    ts = avaliacao["trecho"]["timestamp_inicio_seg"]
    link = _link_do_transcript(sessao, drift.transcript_id, ts)
    if link is None:
        raise EloQuebrado(f"transcript {drift.transcript_id} sem link de origem")

    periodo_anterior: str | None = None
    if drift.prev_transcript_id is not None:
        periodo_anterior = (
            sessao.execute(
                sa.select(ToneDrift.periodo).where(
                    ToneDrift.transcript_id == drift.prev_transcript_id,
                    ToneDrift.speaker == drift.speaker,
                    ToneDrift.dimensao == drift.dimensao,
                    ToneDrift.versao_pipeline == drift.versao_pipeline,
                    ToneDrift.vigente.is_(True),
                )
            )
            .scalars()
            .first()
        )
    evidencia = {
        "rotulo": f"Call {drift.periodo} — {drift.speaker}",
        "trecho": avaliacao["trecho"]["texto"],
        "link": link,
        "pagina": None,
        "timestamp_inicio_seg": ts,
    }
    falante = textos.DriftSpeaker(
        speaker=drift.speaker,
        cargo=drift.cargo,
        nota=drift.nota,
        media_baseline=drift.media_baseline or 0.0,
        sigma=drift.sigma or 0.0,
        n_baseline=drift.n_baseline,
        tier_baseline=drift.tier_baseline,
        z=drift.z or 0.0,
        periodo_anterior=periodo_anterior,
        degradado=drift.ponto_degradado,
    )
    return evidencia, falante


def candidatos_tom_drift(
    sessao: Session, versoes: Versoes, seed: dict[int, dict[str, tuple[str, str | None]]]
) -> tuple[list[CandidatoAlerta], list[FalhaCandidato]]:
    linhas = sessao.execute(
        sa.select(ToneDrift, Company)
        .join(Company, ToneDrift.company_id == Company.id)
        .where(
            ToneDrift.confirmado.is_(True),
            ToneDrift.vigente.is_(True),
            ToneDrift.versao_pipeline == versoes.sinais,
        )
    ).all()

    grupos: dict[tuple[int, str, str], list[tuple[ToneDrift, Company]]] = {}
    falhas: list[FalhaCandidato] = []
    for drift, company in linhas:
        if drift.periodo is None:  # sem período não há chave de cooldown honesta
            falhas.append(
                FalhaCandidato(
                    "tom_drift",
                    company.codigo_cvm,
                    f"transcript-{drift.transcript_id}:{drift.dimensao}",
                    "drift confirmado sem período (quarentena da série furou)",
                )
            )
            continue
        grupos.setdefault((drift.company_id, drift.periodo, drift.dimensao), []).append(
            (drift, company)
        )

    candidatos: list[CandidatoAlerta] = []
    for (_company_id, periodo, dimensao), itens in sorted(grupos.items()):
        company = itens[0][1]
        referencia = f"{periodo}:{dimensao}"
        try:
            evidencias: list[dict[str, Any]] = []
            falantes: list[textos.DriftSpeaker] = []
            for drift, _c in sorted(itens, key=lambda par: par[0].speaker):
                evidencia, falante = _evidencia_drift(
                    sessao, drift, seed.get(company.codigo_cvm, {}), versoes.fonte
                )
                evidencias.append(evidencia)
                falantes.append(falante)
        except EloQuebrado as exc:
            falhas.append(FalhaCandidato("tom_drift", company.codigo_cvm, referencia, str(exc)))
            continue
        titulo, corpo = textos.texto_tom_drift(
            empresa=company.nome_pregao, periodo=periodo, dimensao=dimensao, speakers=falantes
        )
        candidatos.append(
            CandidatoAlerta(
                company_id=company.id,
                codigo_cvm=company.codigo_cvm,
                tipo="tom_drift",
                severidade=SEVERIDADE_TOM_DRIFT,
                titulo=titulo,
                corpo=corpo,
                evidencias=evidencias,
                referencia=referencia,
                detalhe={
                    "tone_drift_ids": [drift.id for drift, _c in itens],
                    "transcript_ids": sorted({drift.transcript_id for drift, _c in itens}),
                },
                data_mundo=None,
                periodo_mundo=_parse_periodo(periodo),
            )
        )
    return candidatos, falhas


# ---------------------------------------------------------------------------
# R2 — PROMESSA_ABANDONADA (alta; 1 por promessa)
# ---------------------------------------------------------------------------


def candidatos_promessa_abandonada(
    sessao: Session, versoes: Versoes
) -> tuple[list[CandidatoAlerta], list[FalhaCandidato]]:
    linhas = sessao.execute(
        sa.select(RedFlag, Company)
        .join(Company, RedFlag.company_id == Company.id)
        .where(
            RedFlag.tipo == "promessa_abandonada",
            RedFlag.vigente.is_(True),
            RedFlag.ativa.is_(True),  # abriu-e-resolveu entre runs = silêncio
            RedFlag.versao_pipeline == versoes.sinais,
        )
        .order_by(RedFlag.company_id, RedFlag.referencia)
    ).all()

    candidatos: list[CandidatoAlerta] = []
    falhas: list[FalhaCandidato] = []
    for flag, company in linhas:
        try:
            promessa = (
                sessao.execute(
                    sa.select(Promise).where(
                        Promise.company_id == company.id,
                        Promise.metrica == flag.referencia,
                        Promise.vigente.is_(True),
                        Promise.versao_pipeline == versoes.sinais,
                    )
                )
                .scalars()
                .first()
            )
            if promessa is None:
                raise EloQuebrado(f"promise vigente ausente para métrica '{flag.referencia}'")
            status = (
                sessao.execute(
                    sa.select(PromiseStatus)
                    .where(
                        PromiseStatus.promise_id == promessa.id,
                        PromiseStatus.status == "abandonada_silenciosamente",
                        PromiseStatus.vigente.is_(True),
                    )
                    .order_by(PromiseStatus.periodo.desc())
                )
                .scalars()
                .first()
            )
            if status is None or not status.detalhe:
                raise EloQuebrado("promise_status de abandono (com detalhe) ausente")
            if not flag.trecho:
                raise EloQuebrado("flag de promessa sem trecho")
            link = _link_da_flag(sessao, flag)
            if link is None:
                raise EloQuebrado("flag de promessa sem link de origem")
        except EloQuebrado as exc:
            falhas.append(
                FalhaCandidato("promessa_abandonada", company.codigo_cvm, flag.referencia, str(exc))
            )
            continue
        detalhe_status = status.detalhe
        titulo, corpo = textos.texto_promessa_abandonada(
            empresa=company.nome_pregao,
            metrica=flag.referencia,
            texto_original=promessa.texto_original,
            periodo_origem=promessa.periodo_origem,
            periodos_citados=detalhe_status["periodos_citados"],
            ausencias=detalhe_status["ausencias_consecutivas"],
            ultima_citacao=detalhe_status["ultima_citacao"],
        )
        candidatos.append(
            CandidatoAlerta(
                company_id=company.id,
                codigo_cvm=company.codigo_cvm,
                tipo="promessa_abandonada",
                severidade=SEVERIDADE_PROMESSA,
                titulo=titulo,
                corpo=corpo,
                evidencias=[
                    {
                        "rotulo": (
                            f"Última citação {detalhe_status['ultima_citacao']} — {flag.referencia}"
                        ),
                        "trecho": flag.trecho,
                        "link": link,
                        "pagina": flag.pagina,
                        "timestamp_inicio_seg": flag.timestamp_inicio_seg,
                    }
                ],
                referencia=flag.referencia,
                detalhe={"red_flag_id": flag.id, "promise_id": promessa.id},
                data_mundo=None,
                periodo_mundo=_parse_periodo(flag.periodo_abertura),
            )
        )
    return candidatos, falhas


# ---------------------------------------------------------------------------
# R3 — RED_FLAG_NOVA (media_alta; por flag; exclui tipos com alerta próprio)
# ---------------------------------------------------------------------------


def candidatos_red_flag_nova(
    sessao: Session, versoes: Versoes
) -> tuple[list[CandidatoAlerta], list[FalhaCandidato], int]:
    """Dicionário TIPO→VERSÃO importado dos produtores: detector novo = uma
    entrada nova aqui. Flag vigente cuja (tipo, versão) não está configurada é
    CONTADA (pipeline_runs.erros) — nunca ignorada em silêncio."""
    versao_por_tipo = {"mudanca_fator_risco": versoes.diff}

    linhas = sessao.execute(
        sa.select(RedFlag, Company)
        .join(Company, RedFlag.company_id == Company.id)
        .where(
            RedFlag.tipo != "promessa_abandonada",  # tem alerta próprio (R2)
            RedFlag.vigente.is_(True),
            RedFlag.ativa.is_(True),
        )
        .order_by(RedFlag.company_id, RedFlag.tipo, RedFlag.referencia)
    ).all()

    candidatos: list[CandidatoAlerta] = []
    falhas: list[FalhaCandidato] = []
    nao_configuradas = 0
    for flag, company in linhas:
        if versao_por_tipo.get(flag.tipo) != flag.versao_pipeline:
            nao_configuradas += 1
            continue
        referencia = f"{flag.tipo}:{flag.referencia}"
        try:
            if not flag.trecho:
                raise EloQuebrado("flag sem trecho de evidência")
            link = _link_da_flag(sessao, flag)
            if link is None:
                raise EloQuebrado("flag sem link de origem")
        except EloQuebrado as exc:
            falhas.append(FalhaCandidato("red_flag_nova", company.codigo_cvm, referencia, str(exc)))
            continue

        data_mundo: date | None = None
        periodo_mundo: Periodo | None = None
        rotulo = f"Flag {flag.tipo} — {flag.periodo_abertura}"
        if flag.fre_doc_origem_id is not None:
            fre = sessao.get(FreDoc, flag.fre_doc_origem_id)
            if fre is not None:
                data_mundo = fre.dt_receb.astimezone(FUSO_SP).date()
                rotulo = f"FRE {flag.periodo_abertura}, seção 4.1"
        elif flag.doc_origem_id is not None:
            doc = sessao.get(Document, flag.doc_origem_id)
            if doc is not None:
                data_mundo = doc.data_entrega.astimezone(FUSO_SP).date()
        if data_mundo is None:
            data_mundo = flag.data_abertura
        if data_mundo is None:
            periodo_mundo = _parse_periodo(flag.periodo_abertura)

        titulo, corpo = textos.texto_red_flag_nova(
            empresa=company.nome_pregao,
            tipo_flag=flag.tipo,
            periodo_abertura=flag.periodo_abertura,
            referencia_flag=flag.referencia,
        )
        candidatos.append(
            CandidatoAlerta(
                company_id=company.id,
                codigo_cvm=company.codigo_cvm,
                tipo="red_flag_nova",
                severidade=SEVERIDADE_RED_FLAG_NOVA,
                titulo=titulo,
                corpo=corpo,
                evidencias=[
                    {
                        "rotulo": rotulo,
                        "trecho": flag.trecho,
                        "link": link,
                        "pagina": flag.pagina,
                        "timestamp_inicio_seg": flag.timestamp_inicio_seg,
                    }
                ],
                referencia=referencia,
                detalhe={"red_flag_id": flag.id, "severidade_flag": flag.severidade},
                data_mundo=data_mundo,
                periodo_mundo=periodo_mundo,
            )
        )
    return candidatos, falhas, nao_configuradas


# ---------------------------------------------------------------------------
# R4 — FATO_RELEVANTE_MATERIAL (severidade por tipo_evento; por documento)
# ---------------------------------------------------------------------------


def candidatos_fato_relevante(
    sessao: Session, versoes: Versoes
) -> tuple[list[CandidatoAlerta], list[FalhaCandidato]]:
    """Dispara com materialidade ALTA na passada 1 OU — divergência declarada —
    na passada 2 (conservador pró-superalerta: falso negativo de RJ é o erro
    caro; o humano mata o excesso, §7.6). extractions NÃO tem `vigente`: o
    corte de régua é a versao_pipeline exata."""
    linhas = sessao.execute(
        sa.select(Extraction, Document, Company)
        .join(Document, Extraction.document_id == Document.id)
        .join(Company, Document.company_id == Company.id)
        .where(
            Extraction.schema_type == SCHEMA_TYPE_FR,
            Extraction.passada == 1,
            Extraction.versao_pipeline == versoes.fr,
        )
        .order_by(Document.protocolo_enet)
    ).all()
    segundas = {
        extracao.document_id: extracao
        for extracao in sessao.execute(
            sa.select(Extraction).where(
                Extraction.schema_type == SCHEMA_TYPE_FR,
                Extraction.passada == 2,
                Extraction.versao_pipeline == versoes.fr,
            )
        ).scalars()
    }

    candidatos: list[CandidatoAlerta] = []
    falhas: list[FalhaCandidato] = []
    for extracao, doc, company in linhas:
        payload_p1 = extracao.payload
        extracao_p2 = segundas.get(doc.id)
        dispara_p1 = payload_p1["materialidade"]["nivel"] == "alta"
        dispara_p2 = bool(
            extracao.divergencia
            and extracao_p2 is not None
            and extracao_p2.payload["materialidade"]["nivel"] == "alta"
        )
        if not (dispara_p1 or dispara_p2):
            continue
        payload = payload_p1 if dispara_p1 else extracao_p2.payload  # type: ignore[union-attr]
        tipo_evento = payload["tipo_evento"]
        referencia = str(doc.protocolo_enet)
        severidade = SEVERIDADE_FR_POR_TIPO.get(tipo_evento)
        if severidade is None:
            # alerts-2: tipo_evento não mapeado (schema novo/payload legado) vira
            # carta DLQ, não derruba a RUN INTEIRA de alertas (§18).
            falhas.append(
                FalhaCandidato(
                    "fato_relevante_material",
                    company.codigo_cvm,
                    referencia,
                    f"tipo_evento sem severidade mapeada: {tipo_evento!r}",
                )
            )
            continue
        trecho_chave = payload.get("trecho_chave") or {}
        if not trecho_chave.get("texto"):
            falhas.append(
                FalhaCandidato(
                    "fato_relevante_material",
                    company.codigo_cvm,
                    referencia,
                    "extração de FR sem trecho_chave",
                )
            )
            continue
        data_sp = doc.data_entrega.astimezone(FUSO_SP).date()
        titulo, corpo = textos.texto_fato_relevante(
            empresa=company.nome_pregao,
            tipo_evento=tipo_evento,
            resumo=payload["resumo"],
            justificativa_materialidade=payload["materialidade"]["justificativa"],
            divergencia=bool(extracao.divergencia),
            data_entrega=data_sp.isoformat(),
        )
        candidatos.append(
            CandidatoAlerta(
                company_id=company.id,
                codigo_cvm=company.codigo_cvm,
                tipo="fato_relevante_material",
                severidade=severidade,
                titulo=titulo,
                corpo=corpo,
                evidencias=[
                    {
                        "rotulo": f"Fato Relevante de {data_sp.isoformat()}",
                        "trecho": trecho_chave["texto"],
                        "link": doc.link_download,
                        "pagina": trecho_chave.get("pagina"),
                        "timestamp_inicio_seg": None,
                    }
                ],
                referencia=referencia,
                detalhe={
                    "extraction_id": extracao.id,
                    "document_id": doc.id,
                    "tipo_evento": tipo_evento,
                    "divergencia": bool(extracao.divergencia),
                },
                data_mundo=data_sp,
                periodo_mundo=None,
            )
        )
    return candidatos, falhas
