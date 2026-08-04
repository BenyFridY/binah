"""Read-model do dossiê §16.1 — consultas sobre as tabelas persistidas.

NUNCA recomputa sinal em request: a série de tom usa as MESMAS funções puras
do job (montar_pontos_tom / preparar_pontos / estado_da_serie) e as réguas
vigentes vêm dos produtores (alerts.gerar_alertas.versoes_padrao) — filtro
sempre duplo (versao_pipeline vigente E vigente=true).
"""

import re
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.orm import Session

from alerts.regras import Versoes, _link_da_flag, _link_do_transcript
from alerts.textos import DIMENSAO_HUMANA
from api import esquemas
from core.models import (
    Company,
    CompanyAlias,
    CorporateEvent,
    Document,
    Extraction,
    FreDoc,
    FreFator,
    FreFatorCasamento,
    InsiderMove,
    MediaAsset,
    Price,
    Promise,
    PromiseStatus,
    PromiseTarget,
    RedFlag,
    ToneDrift,
    ToneScore,
    Transcript,
)
from core.textos import DISCLAIMER, TIPO_FLAG_HUMANO
from extraction.guidance import SCHEMA_VERSAO_GUIDANCE
from signals.computar_sinais import montar_pontos_tom
from signals.guidance import Alvo, confrontar, fim_do_periodo, formatar_alvo
from signals.identidade import canonicalizar
from signals.tom import estado_da_serie, preparar_pontos

FUSO_SP = ZoneInfo("America/Sao_Paulo")
DOCUMENTOS_POR_PAGINA = 50

# Faxina de leitura (2026-07-16): o dado (§13) não muda — 'ativa' segue sendo
# estado no mundo. A LEITURA distingue evento antigo de pendência atual:
# flag é "recente" se abriu no último ano; promessa é "adormecida" se ficou
# TRIMESTRES_VIVOS trimestres sem menção contra o relógio da própria empresa.
JANELA_RECENTE_DIAS = 365
TRIMESTRES_VIVOS = 4

SeedSpeakers = dict[int, dict[str, tuple[str, str | None]]]

Tri = tuple[int, int]


def _tri_de_data(dia: date) -> Tri:
    return (dia.year, (dia.month - 1) // 3 + 1)


_ANO_NO_PRAZO = re.compile(r"\b(20\d{2})\b")
_TRI_NO_PRAZO = re.compile(r"\b([1-4])\s*[ºo°]?\s*(?:tri|trimestre|t)\b", re.IGNORECASE)
GRACA_PRAZO_DIAS = 180  # folga (~2 tris) após o horizonte antes de dar a guidance por vencida
VIDA_GUIDANCE_TRIS = 4  # sem ano declarado, uma guidance vale ~1 ano a partir da origem


def _prazo_fim(prazo_declarado: str | None, periodo_origem: str) -> date | None:
    """Data em que o horizonte da promessa se fecha (§ shelf-life de guidance).

    Prefere o ano declarado no prazo ("ao longo de 2021" → fim de 2021), com
    trimestre se houver; sem ano parseável, assume a vida útil de uma guidance
    anual — origem + 4 trimestres. É a régua que separa "guidance datada"
    (encerra) de "tema recorrente" (segue na pauta): analista de buy-side fecha
    o guide quando o período passa, não o mantém aberto por anos.
    """
    if prazo_declarado:
        ano = _ANO_NO_PRAZO.search(prazo_declarado)
        if ano is not None:
            tri = _TRI_NO_PRAZO.search(prazo_declarado)
            token = f"{ano.group(1)}T{tri.group(1)}" if tri else ano.group(1)
            try:
                return fim_do_periodo(token)
            except (ValueError, KeyError, IndexError):
                return None
    try:
        origem_ano, origem_tri = _tri_de_quando(periodo_origem)
    except (ValueError, IndexError):
        return None
    ordinal = origem_ano * 4 + (origem_tri - 1) + VIDA_GUIDANCE_TRIS
    return fim_do_periodo(f"{ordinal // 4}T{ordinal % 4 + 1}")


def _tri_de_quando(quando: str) -> Tri:
    """'2026-05-01' → (2026, 2); '2025T4' → (2025, 4); '2025' (FRE anual) → (2025, 4)."""
    if "T" in quando:
        ano, tri = quando.split("T")
        return (int(ano), int(tri))
    if "-" in quando:
        return _tri_de_data(date.fromisoformat(quando))
    return (int(quando), 4)


def _recua_tris(tri: Tri, n: int) -> Tri:
    ordinal = tri[0] * 4 + (tri[1] - 1) - n
    return (ordinal // 4, ordinal % 4 + 1)


def _e_recente(quando: str, hoje: date) -> bool:
    return _tri_de_quando(quando) >= _tri_de_data(hoje - timedelta(days=JANELA_RECENTE_DIAS))


def _num_pt(valor: float) -> str:
    return f"{valor:.1f}".replace(".", ",")


def _linhas_tom(sessao: Session, company_id: int, versao_fonte: str) -> list[Any]:
    return list(
        sessao.execute(
            sa.select(ToneScore, MediaAsset.titulo, MediaAsset.event_date, MediaAsset.idioma)
            .join(Transcript, Transcript.id == ToneScore.transcript_id)
            .join(MediaAsset, MediaAsset.id == Transcript.media_asset_id)
            .where(
                ToneScore.company_id == company_id,
                ToneScore.versao_pipeline == versao_fonte,
            )
        ).all()
    )


def estado_tom(sessao: Session, company: Company, versoes: Versoes, seed: SeedSpeakers) -> str:
    """Estado do monitoramento de tom (ok | em_formacao | degradado) — a MESMA
    leitura que o dossiê expõe, para a cobertura do placar não afirmar prontidão
    que o baseline não tem (§7.7)."""
    linhas = _linhas_tom(sessao, company.id, versoes.fonte)
    identidades = canonicalizar(
        sorted({linha[0].speaker for linha in linhas}), seed.get(company.codigo_cvm, {})
    )
    pontos, _quarentenas, _discrepancias = montar_pontos_tom(linhas, identidades)
    return estado_da_serie(pontos)


def serie_de_tom(
    sessao: Session, company: Company, versoes: Versoes, seed: SeedSpeakers
) -> esquemas.SerieTom:
    linhas = _linhas_tom(sessao, company.id, versoes.fonte)
    identidades = canonicalizar(
        sorted({linha[0].speaker for linha in linhas}), seed.get(company.codigo_cvm, {})
    )
    pontos, quarentenas, _discrepancias = montar_pontos_tom(linhas, identidades)
    preparados = sorted(preparar_pontos(pontos), key=lambda p: (p.periodo.ordinal, p.speaker))

    origem_por_transcript: dict[int, str] = {
        transcript_id: origem
        for transcript_id, origem in sessao.execute(
            sa.select(Transcript.id, Transcript.origem).where(
                Transcript.id.in_({p.transcript_id for p in preparados} or {0})
            )
        ).all()
    }
    serie = [
        esquemas.PontoSerie(
            transcript_id=p.transcript_id,
            periodo=p.periodo.label,
            event_type=p.event_type,
            speaker=p.speaker,
            cargo=p.cargo,
            confianca=p.notas["confianca"],
            hedging=p.notas["hedging"],
            evasao=p.notas["evasao"],
            especificidade=p.notas["especificidade"],
            incerto=p.incerto,
            degradado=p.degradado,
            origem=origem_por_transcript.get(p.transcript_id),
            idioma=p.idioma,
        )
        for p in preparados
    ]

    marcadores: list[esquemas.Marcador] = []
    # troca de porta-voz — evento registrado da série (§7.3)
    for evento in sessao.execute(
        sa.select(CorporateEvent).where(
            CorporateEvent.company_id == company.id,
            CorporateEvent.tipo.like("troca_porta_voz%"),
            CorporateEvent.vigente.is_(True),
            CorporateEvent.versao_pipeline == versoes.sinais,
        )
    ).scalars():
        marcadores.append(
            esquemas.Marcador(
                tipo="troca_speaker", periodo=evento.periodo, descricao=evento.descricao
            )
        )
    # drift confirmado — onde a régua acusou piora consistente (§7.3)
    for drift in sessao.execute(
        sa.select(ToneDrift).where(
            ToneDrift.company_id == company.id,
            ToneDrift.confirmado.is_(True),
            ToneDrift.vigente.is_(True),
            ToneDrift.versao_pipeline == versoes.sinais,
        )
    ).scalars():
        marcadores.append(
            esquemas.Marcador(
                tipo="drift_confirmado",
                periodo=drift.periodo,
                # recência calculada no servidor, mesma régua do placar (gap-3-2):
                # o painel "atenção agora" não pode gritar um drift de anos atrás.
                recente=drift.periodo is not None and _e_recente(drift.periodo, date.today()),
                # honestidade-3: nada de "σ" — o sigma tem piso 0,5/pooled e não é
                # desvio-padrão gaussiano; o marcador fala a régua real (1-5).
                descricao=(
                    f"{drift.speaker}: {DIMENSAO_HUMANA[drift.dimensao]} piorou — "
                    f"nota {drift.nota} vs base "
                    + (
                        _num_pt(drift.media_baseline)
                        if drift.media_baseline is not None
                        else "em formação"
                    )
                    + f" das últimas {drift.n_baseline} calls (2º evento consecutivo)"
                ),
            )
        )
    # troca de fonte — transição de (origem, idioma, degradado) entre períodos
    # consecutivos da série preparada (derivada por código; §4.4.4)
    fonte_por_periodo: dict[int, tuple[str, str | None, str | None, bool]] = {}
    for p in preparados:
        fonte_por_periodo.setdefault(
            p.periodo.ordinal,
            (p.periodo.label, origem_por_transcript.get(p.transcript_id), p.idioma, p.degradado),
        )
    ordenados = [fonte_por_periodo[k] for k in sorted(fonte_por_periodo)]
    for anterior, atual in pairwise(ordenados):
        if anterior[1:] != atual[1:]:
            marcadores.append(
                esquemas.Marcador(
                    tipo="troca_fonte",
                    periodo=atual[0],
                    descricao=(
                        f"fonte mudou: {anterior[1]}/{anterior[2] or 'pt'}"
                        f"{' degradada' if anterior[3] else ''} → "
                        f"{atual[1]}/{atual[2] or 'pt'}{' degradada' if atual[3] else ''}"
                    ),
                )
            )

    return esquemas.SerieTom(
        serie=serie,
        marcadores=marcadores,
        quarentenas=len(set(quarentenas)),
        estado=estado_da_serie(pontos),
    )


def detalhe_tom(
    sessao: Session,
    company: Company,
    transcript_id: int,
    speaker: str,
    versoes: Versoes,
    seed: SeedSpeakers,
) -> esquemas.DetalheTom | None:
    """A citação por dimensão mora no payload da extração da call (§16.1:
    todo insight clicável abre o trecho na fonte)."""
    extracao = (
        sessao.execute(
            sa.select(Extraction).where(
                Extraction.transcript_id == transcript_id,
                Extraction.schema_type == "call",
                Extraction.passada == 1,
                Extraction.versao_pipeline == versoes.fonte,
            )
        )
        .scalars()
        .first()
    )
    if extracao is None:
        return None
    payload = extracao.payload
    nomes = {
        p["speaker_label"]: p["nome"]
        for p in payload.get("participantes", [])
        if p.get("speaker_label")
    }
    derivados = [
        (tom, nomes.get(tom["speaker_label"]) or tom["speaker_label"])
        for tom in payload.get("tom_por_speaker", [])
    ]
    mapa = canonicalizar([nome for _t, nome in derivados], seed.get(company.codigo_cvm, {}))
    alvo = next((tom for tom, nome in derivados if mapa[nome].canonico == speaker), None)
    if alvo is None:
        return None
    dimensoes = {
        dim: esquemas.DimensaoDetalhe(
            nota=alvo[dim]["nota"],
            justificativa=alvo[dim]["justificativa"],
            trecho=alvo[dim]["trecho"]["texto"],
            timestamp_inicio_seg=alvo[dim]["trecho"]["timestamp_inicio_seg"],
        )
        for dim in ("confianca", "hedging", "evasao", "especificidade")
    }
    return esquemas.DetalheTom(
        speaker=speaker,
        link=_link_do_transcript(sessao, transcript_id, None),
        dimensoes=dimensoes,
    )


def _ultimas_mencoes(sessao: Session, company_id: int, versoes: Versoes) -> dict[int, str]:
    """Último período com status de cada promessa vigente (fallback: a origem)."""
    ultimos: dict[int, str] = {
        promise_id: periodo
        for promise_id, periodo in sessao.execute(
            sa.select(PromiseStatus.promise_id, sa.func.max(PromiseStatus.periodo))
            .join(Promise, Promise.id == PromiseStatus.promise_id)
            .where(
                Promise.company_id == company_id,
                Promise.vigente.is_(True),
                Promise.versao_pipeline == versoes.sinais,
                PromiseStatus.vigente.is_(True),
            )
            .group_by(PromiseStatus.promise_id)
        ).all()
    }
    return {
        pid: ultimos.get(pid, origem)
        for pid, origem in sessao.execute(
            sa.select(Promise.id, Promise.periodo_origem).where(
                Promise.company_id == company_id,
                Promise.vigente.is_(True),
                Promise.versao_pipeline == versoes.sinais,
            )
        ).all()
    }


def _corte_dormencia(mencoes: dict[int, str]) -> Tri | None:
    """Adormecida = sem menção nos últimos TRIMESTRES_VIVOS trimestres da
    empresa — relógio da própria série, não o de parede (empresas atrasam)."""
    if not mencoes:
        return None
    return _recua_tris(max(_tri_de_quando(m) for m in mencoes.values()), TRIMESTRES_VIVOS - 1)


def _confrontos_por_promessa(
    sessao: Session, company: Company, versoes: Versoes, promise_ids: list[int], hoje: date
) -> dict[int, esquemas.ConfrontoPromessa]:
    """Prometido x entregue (P3.3): alvo estruturado (passada 1) confrontado com as
    séries do read-model de números. Determinístico; divergência não vira número."""
    from api.numeros import coletar_series  # import local: evita ciclo em import-time

    if not versoes.guidance or not promise_ids:
        return {}
    alvos = (
        sessao.execute(
            sa.select(PromiseTarget).where(
                PromiseTarget.promise_id.in_(promise_ids),
                PromiseTarget.schema_versao == SCHEMA_VERSAO_GUIDANCE,
                PromiseTarget.versao_pipeline == versoes.guidance,
                PromiseTarget.passada == 1,
            )
        )
        .scalars()
        .all()
    )
    if not alvos:
        return {}
    series = coletar_series(sessao, company.id)
    confrontos: dict[int, esquemas.ConfrontoPromessa] = {}
    for alvo_linha in alvos:
        alvo = Alvo.do_payload(alvo_linha.payload)
        confronto = confrontar(alvo, series, hoje, divergente=alvo_linha.divergencia)
        confrontos[alvo_linha.promise_id] = esquemas.ConfrontoPromessa(
            status=confronto.status,
            alvo=formatar_alvo(alvo) if alvo.conta != "nao_mapeavel" else None,
            realizado=None if confronto.realizado is None else float(confronto.realizado),
            unidade=confronto.unidade,
            periodo=confronto.periodo,
            metodo=confronto.metodo,
            motivo=confronto.motivo,
        )
    return confrontos


def promessas(
    sessao: Session,
    company: Company,
    versoes: Versoes,
    com_confronto: bool = False,
    hoje: date | None = None,
) -> list[esquemas.Promessa]:
    """Promessas vigentes da empresa, com confronto opcional.

    `hoje` é âncora de recência/vencimento e determinismo de teste, NÃO um
    seletor point-in-time: a leitura é sempre do estado atual (ver contrato
    em api/placar.py::descontos_da_empresa)."""
    hoje = hoje or date.today()
    mencoes = _ultimas_mencoes(sessao, company.id, versoes)
    corte = _corte_dormencia(mencoes)
    itens: list[esquemas.Promessa] = []
    linhas = list(
        sessao.execute(
            sa.select(Promise)
            .where(
                Promise.company_id == company.id,
                Promise.vigente.is_(True),
                Promise.versao_pipeline == versoes.sinais,
            )
            .order_by(Promise.metrica)
        ).scalars()
    )
    confrontos = (
        _confrontos_por_promessa(sessao, company, versoes, [p.id for p in linhas], hoje)
        if com_confronto
        else {}
    )
    for promessa in linhas:
        statuses = list(
            sessao.execute(
                sa.select(PromiseStatus)
                .where(
                    PromiseStatus.promise_id == promessa.id,
                    PromiseStatus.vigente.is_(True),
                )
                .order_by(PromiseStatus.periodo)
            ).scalars()
        )
        link: str | None = None
        if promessa.transcript_origem_id is not None:
            link = _link_do_transcript(
                sessao, promessa.transcript_origem_id, promessa.timestamp_inicio_seg
            )
        elif promessa.doc_origem_id is not None:
            doc = sessao.get(Document, promessa.doc_origem_id)
            link = doc.link_download if doc else None
        ultima = mencoes.get(promessa.id, promessa.periodo_origem)
        confronto = confrontos.get(promessa.id)
        prazo_fim = _prazo_fim(promessa.prazo_declarado, promessa.periodo_origem)
        # guidance ainda confrontável e dentro do prazo NÃO vence por relógio
        ainda_no_prazo = confronto is not None and confronto.status == "no_prazo"
        vencida = (
            prazo_fim is not None
            and prazo_fim < hoje - timedelta(days=GRACA_PRAZO_DIAS)
            and not ainda_no_prazo
        )
        itens.append(
            esquemas.Promessa(
                metrica=promessa.metrica,
                texto_original=promessa.texto_original,
                prazo_declarado=promessa.prazo_declarado,
                periodo_origem=promessa.periodo_origem,
                status_atual=statuses[-1].status if statuses else "pendente",
                dormente=corte is not None and _tri_de_quando(ultima) < corte,
                vencida=vencida,
                prazo_fim=prazo_fim.isoformat() if prazo_fim else None,
                historico=[
                    esquemas.StatusPeriodo(periodo=s.periodo, status=s.status, valor=s.valor)
                    for s in statuses
                ],
                evidencia=esquemas.Evidencia(
                    trecho=promessa.trecho,
                    link=link,
                    pagina=promessa.pagina,
                    timestamp_inicio_seg=promessa.timestamp_inicio_seg,
                ),
                confronto=confronto,
            )
        )
    return itens


_VERBO_FATOR = {
    "novo": "novo",
    "removido": "removido",
    "alterado": "reescrito",
    "alterado_numerico": "reescrito",
    "fundido": "fundido",
    "dividido": "desmembrado",
}


def _resumo_fator_risco(sessao: Session, company_id: int, referencia: str) -> str | None:
    """Manchete legível de uma flag de FRE, recuperada dos fatores já persistidos.

    A referência é `{ano_a}->{ano_b}:{hash_mascarado[:16]}`; o hash identifica o
    fator (lado B preferido) — dele vêm o TÍTULO e, pelo casamento, o que mudou
    (novo/removido/reescrito). Enriquecimento de leitura: nada é recomputado nem
    persistido, a taxonomia §13 fica intacta.
    """
    _, _, hash16 = referencia.partition(":")
    if not hash16:
        return None
    fator = (
        sessao.execute(
            sa.select(FreFator)
            .join(FreDoc, FreDoc.id == FreFator.fre_doc_id)
            .where(
                FreDoc.company_id == company_id,
                FreFator.hash_mascarado.like(f"{hash16}%"),
            )
        )
        .scalars()
        .first()
    )
    if fator is None or not fator.titulo:
        return None
    titulo = " ".join(fator.titulo.split())
    status = (
        sessao.execute(
            sa.select(FreFatorCasamento.status).where(
                sa.or_(
                    FreFatorCasamento.fator_a_id == fator.id,
                    FreFatorCasamento.fator_b_id == fator.id,
                )
            )
        )
        .scalars()
        .first()
    )
    verbo = _VERBO_FATOR.get(status or "", "alterado")
    return f"Fator de risco {verbo}: {titulo}"


def red_flags(
    sessao: Session,
    company: Company,
    versoes: Versoes,
    apenas_ativas: bool,
    hoje: date | None = None,
) -> list[esquemas.RedFlagItem]:
    hoje = hoje or date.today()
    consulta = (
        sa.select(RedFlag)
        .where(
            RedFlag.company_id == company.id,
            RedFlag.vigente.is_(True),
            RedFlag.versao_pipeline.in_([versoes.sinais, versoes.diff]),
        )
        .order_by(RedFlag.tipo, RedFlag.referencia)
    )
    if apenas_ativas:
        consulta = consulta.where(RedFlag.ativa.is_(True))
    itens = []
    for flag in sessao.execute(consulta).scalars():
        quando = flag.data_abertura.isoformat() if flag.data_abertura else flag.periodo_abertura
        # rótulo HUMANO para todo tipo (a mesma régua de linguagem do e-mail):
        # enum cru nunca chega na tela; o fator de risco mantém a manchete curada.
        resumo = (
            _resumo_fator_risco(sessao, company.id, flag.referencia)
            if flag.tipo == "mudanca_fator_risco"
            else None
        ) or TIPO_FLAG_HUMANO.get(flag.tipo)
        itens.append(
            esquemas.RedFlagItem(
                tipo=flag.tipo,
                severidade=flag.severidade,
                quando=quando,
                resumo=resumo,
                trecho=flag.trecho,
                link=_link_da_flag(sessao, flag),
                ativa=flag.ativa,
                recente=_e_recente(quando, hoje),
            )
        )
    return itens


def documentos(
    sessao: Session,
    company: Company,
    *,
    categoria: str | None,
    de: str | None,
    ate: str | None,
    q: str | None,
    pagina: int,
) -> esquemas.PaginaDocumentos:
    """Linha do tempo §16.1(5): IPE + FRE juntos, filtrável, paginada.

    Merge/ordenação em Python: o universo por empresa é de centenas a poucos
    milhares de linhas (medir antes de indexar — plano da Etapa 11).
    """
    itens: list[esquemas.DocumentoItem] = []
    if categoria is None or categoria != "FRE":
        consulta = sa.select(Document).where(Document.company_id == company.id)
        if categoria is not None:
            consulta = consulta.where(Document.categoria == categoria)
        if q:
            consulta = consulta.where(Document.assunto.ilike(f"%{q}%"))
        for doc in sessao.execute(consulta).scalars():
            itens.append(
                esquemas.DocumentoItem(
                    data_entrega=doc.data_entrega.astimezone(FUSO_SP).date().isoformat(),
                    categoria=doc.categoria,
                    tipo=doc.tipo,
                    assunto=doc.assunto,
                    versao=doc.versao,
                    substituido=doc.substituido_por_id is not None,
                    link=doc.link_download,
                )
            )
    if (categoria is None or categoria == "FRE") and not q:
        for fre in sessao.execute(
            sa.select(FreDoc).where(FreDoc.company_id == company.id)
        ).scalars():
            itens.append(
                esquemas.DocumentoItem(
                    data_entrega=fre.dt_receb.astimezone(FUSO_SP).date().isoformat(),
                    categoria="FRE",
                    tipo=None,
                    assunto=f"Formulário de Referência {fre.dt_refer.year} v{fre.versao}",
                    versao=fre.versao,
                    substituido=False,
                    link=fre.link_download,
                )
            )
    if de:
        itens = [i for i in itens if i.data_entrega >= de]
    if ate:
        itens = [i for i in itens if i.data_entrega <= ate]
    itens.sort(key=lambda i: i.data_entrega, reverse=True)
    inicio = (pagina - 1) * DOCUMENTOS_POR_PAGINA
    return esquemas.PaginaDocumentos(
        total=len(itens),
        pagina=pagina,
        itens=itens[inicio : inicio + DOCUMENTOS_POR_PAGINA],
    )


LIMIAR_CONFIANCA_DIZER_FAZER = 4.0  # média de confiança na call do trimestre


def insiders(
    sessao: Session,
    company: Company,
    versoes: Versoes,
    seed: SeedSpeakers,
    *,
    meses: int = 24,
) -> esquemas.InsidersResposta:
    """CVM 44 no dossiê + cruzamento "dizer vs fazer": venda relevante no MESMO
    trimestre em que o tom da call veio confiante (reusa serie_de_tom — a
    mesma régua vigente do resto do produto)."""
    from signals.insiders import resumo_insiders

    resumo = resumo_insiders(sessao, company.id, meses=meses)
    serie = serie_de_tom(sessao, company, versoes, seed)
    confianca_por_tri: dict[str, list[int]] = {}
    for ponto in serie.serie:
        confianca_por_tri.setdefault(ponto.periodo, []).append(ponto.confianca)

    achados: list[esquemas.AchadoDizerFazer] = []
    for mes_insider in resumo:
        if not mes_insider.relevante:
            continue
        trimestre = f"{mes_insider.mes.year}T{(mes_insider.mes.month - 1) // 3 + 1}"
        notas = confianca_por_tri.get(trimestre)
        if not notas:
            continue
        media = sum(notas) / len(notas)
        if media >= LIMIAR_CONFIANCA_DIZER_FAZER:
            achados.append(
                esquemas.AchadoDizerFazer(
                    trimestre=trimestre,
                    mes=mes_insider.mes.isoformat(),
                    cargo=mes_insider.cargo,
                    pct_saldo_vendido=mes_insider.pct_saldo_vendido or 0.0,
                    confianca_media=media,
                    # mesma régua de recência do placar (gap-3-2): o painel só lista
                    # "dizer vs fazer" recente, não uma venda de 2 anos atrás.
                    recente=_e_recente(trimestre, date.today()),
                )
            )
    return esquemas.InsidersResposta(
        meses=[
            esquemas.InsiderMes(
                mes=m.mes.isoformat(),
                cargo=m.cargo,
                comprado=float(m.comprado),
                vendido=float(m.vendido),
                saldo_inicial=float(m.saldo_inicial) if m.saldo_inicial is not None else None,
                pct_saldo_vendido=m.pct_saldo_vendido,
                data_entrega=m.data_entrega.isoformat() if m.data_entrega else None,
                relevante=m.relevante,
                saldo_suspeito=m.saldo_suspeito,
            )
            for m in resumo
        ],
        dizer_fazer=achados,
    )


def ultima_data_iso(sessao: Session, coluna: Any, *filtros: Any) -> str | None:
    """Máximo de uma coluna de data como ISO — a régua de recência do produto.

    Aceita DateTime tz-aware (convertido para São Paulo) e Date puro; a coluna
    pode ser uma expressão (ex.: coalesce de data_evento e data_entrega)."""
    valor = sessao.execute(sa.select(sa.func.max(coluna)).where(*filtros)).scalar_one()
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.astimezone(FUSO_SP).isoformat()
    return valor.isoformat()  # type: ignore[no-any-return]


def cabecalho(
    sessao: Session, company: Company, versoes: Versoes, hoje: date | None = None
) -> esquemas.Cabecalho:
    def _max_iso(coluna: Any, *filtros: Any) -> str | None:
        return ultima_data_iso(sessao, coluna, *filtros)

    contagens = {
        "documentos": sessao.execute(
            sa.select(sa.func.count())
            .select_from(Document)
            .where(Document.company_id == company.id)
        ).scalar_one(),
        "promessas_vigentes": sessao.execute(
            sa.select(sa.func.count())
            .select_from(Promise)
            .where(
                Promise.company_id == company.id,
                Promise.vigente.is_(True),
                Promise.versao_pipeline == versoes.sinais,
            )
        ).scalar_one(),
        "red_flags_ativas": sessao.execute(
            sa.select(sa.func.count())
            .select_from(RedFlag)
            .where(
                RedFlag.company_id == company.id,
                RedFlag.ativa.is_(True),
                RedFlag.vigente.is_(True),
                RedFlag.versao_pipeline.in_([versoes.sinais, versoes.diff]),
            )
        ).scalar_one(),
    }
    hoje = hoje or date.today()
    contagens["red_flags_recentes"] = sum(
        1
        for data_abertura, periodo_abertura in sessao.execute(
            sa.select(RedFlag.data_abertura, RedFlag.periodo_abertura).where(
                RedFlag.company_id == company.id,
                RedFlag.ativa.is_(True),
                RedFlag.vigente.is_(True),
                RedFlag.versao_pipeline.in_([versoes.sinais, versoes.diff]),
            )
        ).all()
        if _e_recente(data_abertura.isoformat() if data_abertura else periodo_abertura, hoje)
    )
    mencoes = _ultimas_mencoes(sessao, company.id, versoes)
    corte = _corte_dormencia(mencoes)
    # prazo/origem por promessa para excluir guidance vencida da contagem de vivas
    prazos = {
        pid: (prazo, origem)
        for pid, prazo, origem in sessao.execute(
            sa.select(Promise.id, Promise.prazo_declarado, Promise.periodo_origem).where(
                Promise.company_id == company.id,
                Promise.vigente.is_(True),
                Promise.versao_pipeline == versoes.sinais,
            )
        ).all()
    }

    def _viva(promise_id: int, ultima: str) -> bool:
        if corte is not None and _tri_de_quando(ultima) < corte:
            return False  # adormecida (tema saiu da pauta)
        prazo, origem = prazos.get(promise_id, (None, ultima))
        fim = _prazo_fim(prazo, origem)
        return fim is None or fim >= hoje - timedelta(days=GRACA_PRAZO_DIAS)

    contagens["promessas_vivas"] = sum(1 for pid, ultima in mencoes.items() if _viva(pid, ultima))
    simbolos = (
        sessao.execute(
            sa.select(CompanyAlias.valor)
            .where(CompanyAlias.company_id == company.id, CompanyAlias.tipo == "ticker")
            .order_by(CompanyAlias.valor)
        )
        .scalars()
        .all()
    )
    tickers = []
    for simbolo in simbolos:
        ultimo = sessao.execute(
            sa.select(Price.fechamento, Price.data)
            .where(Price.simbolo == simbolo)
            .order_by(Price.data.desc())
            .limit(1)
        ).first()
        tickers.append(
            esquemas.TickerPreco(
                simbolo=simbolo,
                fechamento=None if ultimo is None else float(ultimo[0]),
                data=None if ultimo is None else ultimo[1].isoformat(),
            )
        )
    return esquemas.Cabecalho(
        codigo_cvm=company.codigo_cvm,
        nome_pregao=company.nome_pregao,
        setor=company.setor,
        situacao=company.situacao,
        tickers=tickers,
        ultima_atualizacao={
            "documentos": _max_iso(Document.data_entrega, Document.company_id == company.id),
            "fre": _max_iso(FreDoc.dt_receb, FreDoc.company_id == company.id),
            # a idade do TOM é a da última call (evento), não a da ingestão —
            # caso DIRR3: score "fresco" escondia call de 4 meses atrás
            "tom": _max_iso(
                sa.func.coalesce(ToneScore.data_evento, ToneScore.data_entrega),
                ToneScore.company_id == company.id,
                ToneScore.versao_pipeline == versoes.fonte,
            ),
            "red_flags": _max_iso(RedFlag.criado_em, RedFlag.company_id == company.id),
            "precos": _max_iso(Price.data, Price.company_id == company.id),
            "insider": _max_iso(
                sa.func.coalesce(InsiderMove.data_entrega, InsiderMove.data_referencia),
                InsiderMove.company_id == company.id,
            ),
        },
        contagens=contagens,
        disclaimer=DISCLAIMER,
    )
