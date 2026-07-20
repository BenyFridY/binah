"""Baseline e drift de tom por (empresa, speaker canônico, dimensão) — §7.3.

Estatística do alerta TOM_DRIFT (§13.2) com as correções da revisão
adversarial da Etapa 9:

- **Série indexada por período** (título manda): a mesma call capturada 2x
  (caso real Iguatemi: YouTube + RI) vira UM ponto; dois speakers crus que
  mapeiam ao mesmo canônico na mesma call viram a média (flag de auditoria).
- **Janela móvel K=8** preferindo o mesmo event_type quando há n>=4 (§7.3
  sazonalidade); menos de 4 pontos = baseline em formação, sem drift.
- **Sigma nunca finge precisão**: amostral (ddof=1) com piso 0,5 (régua
  inteira 1-5; série constante teria sigma 0) e, para n<8, componente pooled
  da empresa na mesma dimensão com w = n/(n+4).
- **Episódio com baseline CONGELADO**: candidato em t (piora >= 1,5 sigma;
  2,0 se o ponto é incerto/degradado) congela o baseline; t+1 é avaliado
  contra o MESMO baseline — o ponto driftado não contamina a régua que o
  confirma (anti boiling-frog). Consecutivo = adjacente na sequência
  observada do speaker E gap <= 2 trimestres; o episódio fecha após a
  tentativa de confirmação.
- **Degradados** ficam fora do baseline quando a série tem maioria limpa;
  série majoritariamente degradada (Vale: tradução simultânea) computa com
  eles e `estado_da_serie` devolve o estado explícito — silêncio que parece
  normalidade não é permitido (§7.7).
- **Troca de porta-voz** (§7.3: reinicia a régua — implícito, baseline é por
  speaker — e é evento registrado): saída = presença >=3 que some por >=3
  períodos válidos (>=2 no fim da série nasce provisória); entrada = speaker
  novo com >=2 aparições em empresa com histórico >=3; call degradada ou só
  com rótulos SPEAKER_XX é "existente e inválida" — não conta ausência.
"""

import math
import re
from dataclasses import dataclass, replace
from statistics import fmean, variance

from signals.periodo import Periodo

DIMENSOES = ("confianca", "hedging", "evasao", "especificidade")
DIRECAO_PIORA = {"confianca": -1.0, "hedging": 1.0, "evasao": 1.0, "especificidade": -1.0}

K_JANELA = 8
N_MINIMO_BASELINE = 4
PISO_SIGMA = 0.5
PESO_POOL_OFFSET = 4  # w = n / (n + 4)
THRESHOLD_DRIFT = 1.5
THRESHOLD_CONSERVADOR = 2.0
GAP_MAXIMO_TRIMESTRES = 2

APARICOES_MINIMAS_SAIDA = 3
AUSENCIAS_SAIDA = 3
AUSENCIAS_SAIDA_PROVISORIA = 2
APARICOES_MINIMAS_ENTRADA = 2
HISTORICO_MINIMO_ENTRADA = 3

_ROTULO_DIARIZACAO = re.compile(r"^SPEAKER_\d+$")

TIER_MESMO_TIPO = "mesmo_tipo"
TIER_TODOS = "todos"
TIER_EM_FORMACAO = "em_formacao"


@dataclass(frozen=True)
class PontoTom:
    """Um score de tom posicionado na série (speaker já canônico)."""

    transcript_id: int
    periodo: Periodo
    event_type: str
    speaker: str
    cargo: str | None
    notas: dict[str, int]
    incerto: bool
    degradado: bool
    dedup_speakers: bool = False
    idioma: str | None = None  # p/ preferência de captura (§4.4.4); None = pt


@dataclass(frozen=True)
class VereditoDrift:
    """Uma linha de tone_drifts: o veredito de UMA dimensão em UM evento."""

    transcript_id: int
    speaker: str
    cargo: str | None
    dimensao: str
    periodo: str
    event_type: str
    nota: int
    media_baseline: float | None
    sigma: float | None
    n_baseline: int
    tier_baseline: str
    baseline_transcript_ids: tuple[int, ...]
    z: float | None
    threshold: float | None
    drift: bool
    confirmado: bool
    prev_transcript_id: int | None
    ponto_incerto: bool
    ponto_degradado: bool
    dedup_speakers: bool


@dataclass(frozen=True)
class TrocaPortaVoz:
    """Evento de série para corporate_events (marcador do dossiê §16.1)."""

    tipo: str  # "saida" | "entrada"
    speaker: str
    cargo: str | None
    periodo: str
    status: str  # "detectado" | "provisorio"
    fonte_transcript_id: int
    detalhe: dict[str, object]


def _media_arredondada(notas: list[int]) -> int:
    """Média com meio arredondado PARA CIMA (determinístico, documentado)."""
    return math.floor(fmean(notas) + 0.5)


def preparar_pontos(pontos: list[PontoTom]) -> list[PontoTom]:
    """Normaliza a série: um ponto por (speaker, evento) e por (speaker, período).

    Idempotente — preparar o já-preparado devolve o mesmo resultado.
    """
    # 1) dois speakers crus -> mesmo canônico na MESMA call: média por dimensão
    por_evento: dict[tuple[int, str], list[PontoTom]] = {}
    for ponto in pontos:
        por_evento.setdefault((ponto.transcript_id, ponto.speaker), []).append(ponto)
    deduplicados: list[PontoTom] = []
    for grupo in por_evento.values():
        if len(grupo) == 1:
            deduplicados.append(grupo[0])
            continue
        base = grupo[0]
        notas = {dim: _media_arredondada([p.notas[dim] for p in grupo]) for dim in DIMENSOES}
        deduplicados.append(
            replace(
                base,
                notas=notas,
                incerto=any(p.incerto for p in grupo),
                degradado=any(p.degradado for p in grupo),
                dedup_speakers=True,
            )
        )

    # 2) a MESMA call capturada 2x no período -> um ponto por (speaker, período):
    #    não-degradado > captura PT > menor transcript_id. A preferência por PT
    #    evita troca silenciosa de fonte na série (§4.4.4 — caso real Iguatemi
    #    1T26: a captura EN deu hedging 4 e o áudio PT do RI deu 3); empresa de
    #    call original EN (Vale) não é afetada: lá o PT é tradução simultânea e
    #    já perde na chave `degradado`.
    # event_type entra na chave: a MESMA call capturada 2x partilha event_type
    # (o dedup pretendido segue valendo), mas um evento EXTRAORDINÁRIO no mesmo
    # trimestre da call trimestral NÃO é engolido (sig-tom-2).
    por_periodo: dict[tuple[str, int, str], list[PontoTom]] = {}
    for ponto in deduplicados:
        por_periodo.setdefault((ponto.speaker, ponto.periodo.ordinal, ponto.event_type), []).append(
            ponto
        )
    escolhidos = [
        min(grupo, key=lambda p: (p.degradado, (p.idioma or "pt") != "pt", p.transcript_id))
        for grupo in por_periodo.values()
    ]
    escolhidos.sort(key=lambda p: (p.speaker, p.periodo.ordinal, p.transcript_id))
    return escolhidos


def _pool_por_dimensao(series: dict[str, list[PontoTom]]) -> dict[str, float | None]:
    """Variância pooled da empresa por dimensão (speakers com >=2 pontos)."""
    pool: dict[str, float | None] = {}
    for dim in DIMENSOES:
        soma_ss = 0.0
        graus = 0
        for pontos in series.values():
            if len(pontos) < 2:
                continue
            notas = [p.notas[dim] for p in pontos]
            soma_ss += variance(notas) * (len(notas) - 1)
            graus += len(notas) - 1
        pool[dim] = (soma_ss / graus) if graus else None
    return pool


@dataclass(frozen=True)
class _Episodio:
    """Baseline congelado do candidato, aguardando a confirmação em t+1."""

    media: float
    sigma: float
    n: int
    tier: str
    ids: tuple[int, ...]
    transcript_id: int
    periodo_ordinal: int


def avaliar_tom_da_empresa(pontos: list[PontoTom]) -> list[VereditoDrift]:
    """Vereditos de drift para todos os (evento, speaker, dimensão) da empresa."""
    preparados = preparar_pontos(pontos)
    series: dict[str, list[PontoTom]] = {}
    for ponto in preparados:
        series.setdefault(ponto.speaker, []).append(ponto)

    vereditos: list[VereditoDrift] = []
    for speaker, serie in series.items():
        episodios: dict[str, _Episodio | None] = dict.fromkeys(DIMENSOES)
        for idx, ponto in enumerate(serie):
            # POINT-IN-TIME (sig-tom-1): o veredito de um ponto só pode depender do
            # passado. maioria_degradada olha só o baseline (serie[:idx]); a
            # variância pooled cruza speakers mas só com períodos ANTERIORES ao
            # ponto — antes ambos usavam a série INTEIRA (futuro incluído) e o
            # veredito histórico mudava ao anexar calls novas.
            maioria_degradada = sum(p.degradado for p in serie[:idx]) * 2 > idx
            pool = _pool_por_dimensao(
                {
                    sp: [p for p in pts if p.periodo.ordinal < ponto.periodo.ordinal]
                    for sp, pts in series.items()
                }
            )
            threshold_ponto = (
                THRESHOLD_CONSERVADOR if (ponto.incerto or ponto.degradado) else THRESHOLD_DRIFT
            )
            for dim in DIMENSOES:
                nota = ponto.notas[dim]
                episodio = episodios[dim]
                if (
                    episodio is not None
                    and ponto.periodo.ordinal - episodio.periodo_ordinal <= GAP_MAXIMO_TRIMESTRES
                ):
                    # confirmação contra o baseline CONGELADO do candidato
                    z = DIRECAO_PIORA[dim] * (nota - episodio.media) / episodio.sigma
                    drift = z >= threshold_ponto
                    vereditos.append(
                        VereditoDrift(
                            transcript_id=ponto.transcript_id,
                            speaker=speaker,
                            cargo=ponto.cargo,
                            dimensao=dim,
                            periodo=ponto.periodo.label,
                            event_type=ponto.event_type,
                            nota=nota,
                            media_baseline=episodio.media,
                            sigma=episodio.sigma,
                            n_baseline=episodio.n,
                            tier_baseline=episodio.tier,
                            baseline_transcript_ids=episodio.ids,
                            z=z,
                            threshold=threshold_ponto,
                            drift=drift,
                            confirmado=drift,
                            prev_transcript_id=episodio.transcript_id,
                            ponto_incerto=ponto.incerto,
                            ponto_degradado=ponto.degradado,
                            dedup_speakers=ponto.dedup_speakers,
                        )
                    )
                    episodios[dim] = None  # o episódio fecha após a tentativa
                    continue

                episodios[dim] = None  # sem episódio aberto (ou expirou por gap)
                elegiveis = [p for p in serie[:idx] if maioria_degradada or not p.degradado]
                mesmo_tipo = [p for p in elegiveis if p.event_type == ponto.event_type]
                if len(mesmo_tipo) >= N_MINIMO_BASELINE:
                    base, tier = mesmo_tipo[-K_JANELA:], TIER_MESMO_TIPO
                elif len(elegiveis) >= N_MINIMO_BASELINE:
                    base, tier = elegiveis[-K_JANELA:], TIER_TODOS
                else:
                    vereditos.append(
                        VereditoDrift(
                            transcript_id=ponto.transcript_id,
                            speaker=speaker,
                            cargo=ponto.cargo,
                            dimensao=dim,
                            periodo=ponto.periodo.label,
                            event_type=ponto.event_type,
                            nota=nota,
                            media_baseline=None,
                            sigma=None,
                            n_baseline=len(elegiveis),
                            tier_baseline=TIER_EM_FORMACAO,
                            baseline_transcript_ids=tuple(p.transcript_id for p in elegiveis),
                            z=None,
                            threshold=None,
                            drift=False,
                            confirmado=False,
                            prev_transcript_id=None,
                            ponto_incerto=ponto.incerto,
                            ponto_degradado=ponto.degradado,
                            dedup_speakers=ponto.dedup_speakers,
                        )
                    )
                    continue

                notas_base = [p.notas[dim] for p in base]
                media = fmean(notas_base)
                s2_speaker = variance(notas_base)
                n = len(base)
                s2_pool = pool[dim]
                if n < K_JANELA and s2_pool is not None:
                    w = n / (n + PESO_POOL_OFFSET)
                    s2 = w * s2_speaker + (1 - w) * s2_pool
                else:
                    s2 = s2_speaker
                sigma = max(PISO_SIGMA, math.sqrt(s2))
                z = DIRECAO_PIORA[dim] * (nota - media) / sigma
                drift = z >= threshold_ponto
                vereditos.append(
                    VereditoDrift(
                        transcript_id=ponto.transcript_id,
                        speaker=speaker,
                        cargo=ponto.cargo,
                        dimensao=dim,
                        periodo=ponto.periodo.label,
                        event_type=ponto.event_type,
                        nota=nota,
                        media_baseline=media,
                        sigma=sigma,
                        n_baseline=n,
                        tier_baseline=tier,
                        baseline_transcript_ids=tuple(p.transcript_id for p in base),
                        z=z,
                        threshold=threshold_ponto,
                        drift=drift,
                        confirmado=False,
                        prev_transcript_id=None,
                        ponto_incerto=ponto.incerto,
                        ponto_degradado=ponto.degradado,
                        dedup_speakers=ponto.dedup_speakers,
                    )
                )
                if drift:
                    episodios[dim] = _Episodio(
                        media=media,
                        sigma=sigma,
                        n=n,
                        tier=tier,
                        ids=tuple(p.transcript_id for p in base),
                        transcript_id=ponto.transcript_id,
                        periodo_ordinal=ponto.periodo.ordinal,
                    )
    return vereditos


def estado_da_serie(pontos: list[PontoTom]) -> str:
    """Estado explícito do monitoramento de tom da empresa (§7.7)."""
    preparados = preparar_pontos(pontos)
    if not preparados:
        return TIER_EM_FORMACAO
    if sum(p.degradado for p in preparados) * 2 > len(preparados):
        return "degradado"
    contagem: dict[str, int] = {}
    for ponto in preparados:
        contagem[ponto.speaker] = contagem.get(ponto.speaker, 0) + 1
    # alguém precisa de N_MINIMO de baseline + o ponto corrente p/ haver veredito
    if max(contagem.values()) >= N_MINIMO_BASELINE + 1:
        return "ok"
    return TIER_EM_FORMACAO


def detectar_trocas_porta_voz(pontos: list[PontoTom]) -> list[TrocaPortaVoz]:
    """Saídas e entradas de porta-voz sobre a sequência de períodos VÁLIDOS."""
    preparados = preparar_pontos(pontos)
    por_periodo: dict[int, list[PontoTom]] = {}
    for ponto in preparados:
        por_periodo.setdefault(ponto.periodo.ordinal, []).append(ponto)

    def _valido(grupo: list[PontoTom]) -> bool:
        return any(not p.degradado and not _ROTULO_DIARIZACAO.match(p.speaker) for p in grupo)

    validos = sorted(ordinal for ordinal, grupo in por_periodo.items() if _valido(grupo))
    indice = {ordinal: i for i, ordinal in enumerate(validos)}
    if not validos:
        return []

    presencas: dict[str, list[int]] = {}
    ponto_em: dict[tuple[str, int], PontoTom] = {}
    for ponto in preparados:
        if _ROTULO_DIARIZACAO.match(ponto.speaker) or ponto.periodo.ordinal not in indice:
            continue
        i = indice[ponto.periodo.ordinal]
        presencas.setdefault(ponto.speaker, []).append(i)
        ponto_em[(ponto.speaker, i)] = ponto

    rotulos = {o: Periodo(ano=o // 4, trimestre=o % 4 + 1).label for o in validos}
    trocas: list[TrocaPortaVoz] = []
    for speaker, indices in sorted(presencas.items()):
        indices = sorted(set(indices))
        cargo = next(
            (ponto_em[(speaker, i)].cargo for i in indices if ponto_em[(speaker, i)].cargo),
            None,
        )
        ausencias_no_fim = len(validos) - 1 - indices[-1]
        if (
            len(indices) >= APARICOES_MINIMAS_SAIDA
            and ausencias_no_fim >= AUSENCIAS_SAIDA_PROVISORIA
        ):
            status = "detectado" if ausencias_no_fim >= AUSENCIAS_SAIDA else "provisorio"
            ultima = ponto_em[(speaker, indices[-1])]
            trocas.append(
                TrocaPortaVoz(
                    tipo="saida",
                    speaker=speaker,
                    cargo=cargo,
                    periodo=rotulos[validos[indices[-1] + 1]],
                    status=status,
                    fonte_transcript_id=ultima.transcript_id,
                    detalhe={
                        "ultima_aparicao": ultima.periodo.label,
                        "ausencias_consecutivas": ausencias_no_fim,
                        "aparicoes": len(indices),
                    },
                )
            )
        if len(indices) >= APARICOES_MINIMAS_ENTRADA and indices[0] >= HISTORICO_MINIMO_ENTRADA:
            primeira = ponto_em[(speaker, indices[0])]
            trocas.append(
                TrocaPortaVoz(
                    tipo="entrada",
                    speaker=speaker,
                    cargo=cargo,
                    periodo=primeira.periodo.label,
                    status="detectado",
                    fonte_transcript_id=primeira.transcript_id,
                    detalhe={
                        "eventos_anteriores": indices[0],
                        "aparicoes": len(indices),
                    },
                )
            )
    return trocas
