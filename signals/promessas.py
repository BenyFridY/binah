"""Rastreador de promessas sobre as guidances extraídas das calls — §13.3.

O LLM extraiu (metrica, valor, prazo, trecho+timestamp) na Etapa 8; aqui é só
CÓDIGO (§14): agrupamento determinístico por normalização + seed curado
(`signals/dados/metricas_alias.csv` — conservador: o que não está no seed não
é mesclado; singleton nunca vira abandono), estados por período e a red flag
`PROMESSA_ABANDONADA` (§13.1: citada >=3 períodos que some >=2 períodos).

Regras finas (revisão adversarial da etapa):
- A ausência SÓ conta em call existente, NÃO-degradada e do mesmo event_type
  em que a métrica já era citada (métrica de call anual não "some" em call
  trimestral; a Vale degradada não gera abandonos fantasma).
- `revisada` SÓ quando o valor é numericamente parseável dos dois lados e os
  números mudaram ("R$ 2,0-2,2 bi" vs "R$ 2 a 2,2 bilhões" NÃO é revisão).
- Reaparição resolve a flag (`periodo_resolucao`) — nada é deletado.
- Retirada geral (>=3 abandonos no mesmo período, ou >=50% das ativas) vira
  UM corporate_event agregador — a taxonomia §13.1 é fechada, não se inventa
  tipo novo de red flag.
- `cumprida` fica FORA do v0 (exigiria casar com financials §15.6); a Etapa
  10 pode setá-la via revisão humana.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from signals.identidade import _normalizar
from signals.periodo import Periodo

_SEED_PADRAO = Path(__file__).parent / "dados" / "metricas_alias.csv"
_VERSAO_SEED = re.compile(r"seed (v\d+)")
_NUMERO = re.compile(r"\d+(?:[.,]\d+)?")

MINIMO_PERIODOS_CITADA = 3
AUSENCIAS_ABANDONO = 2
RETIRADA_MINIMO_ABSOLUTO = 3
RETIRADA_FRACAO = 0.5
RETIRADA_MINIMO_FRACIONAL = 2

STATUS_PENDENTE = "pendente"
STATUS_REVISADA = "revisada"
STATUS_ABANDONADA = "abandonada_silenciosamente"


@dataclass(frozen=True)
class EventoCall:
    """Uma call da empresa na linha do tempo (com ou sem guidance)."""

    transcript_id: int
    periodo: Periodo
    event_type: str
    degradado: bool


@dataclass(frozen=True)
class GuidanceObservada:
    """Uma guidance extraída (payload da Etapa 8) posicionada na série."""

    transcript_id: int
    periodo: Periodo
    event_type: str
    metrica_bruta: str
    valor: str | None
    prazo: str | None
    trecho: str
    timestamp_inicio_seg: float | None


@dataclass(frozen=True)
class StatusPeriodo:
    """Uma linha de promise_status: o estado da promessa num período."""

    periodo: str
    status: str
    evidencia: bool  # True = citada (transcript/trecho são a citação do período)
    transcript_id: int | None
    valor: str | None
    trecho: str | None
    timestamp_inicio_seg: float | None
    detalhe: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PromessaRastreada:
    """Uma linha de promises + seus statuses por período."""

    metrica: str
    periodo_origem: str
    transcript_origem_id: int
    texto_original: str
    prazo_declarado: str | None
    timestamp_inicio_seg: float | None
    statuses: list[StatusPeriodo]


@dataclass(frozen=True)
class FlagPromessa:
    """Red flag PROMESSA_ABANDONADA (última ocorrência; histórico no detalhe)."""

    metrica: str
    ativa: bool
    periodo_abertura: str
    periodo_resolucao: str | None
    transcript_origem_id: int
    trecho: str | None
    timestamp_inicio_seg: float | None
    detalhe: dict[str, object]


@dataclass(frozen=True)
class RetiradaGeral:
    """Corporate_event agregador: várias promessas somem no mesmo período."""

    periodo: str
    metricas: tuple[str, ...]
    fonte_transcript_id: int
    detalhe: dict[str, object]


@dataclass(frozen=True)
class ResultadoPromessas:
    promessas: list[PromessaRastreada]
    flags: list[FlagPromessa]
    retiradas: list[RetiradaGeral]


def carregar_seed_metricas(
    caminho: Path = _SEED_PADRAO,
) -> tuple[str, dict[int, dict[str, str]]]:
    """Carrega o seed curado: (versão, {codigo_cvm: {alias_norm: canônico}})."""
    import csv

    linhas = caminho.read_text(encoding="utf-8").splitlines()
    m = _VERSAO_SEED.search(linhas[0]) if linhas else None
    if m is None:
        msg = f"seed sem versão declarada no cabeçalho: {caminho}"
        raise ValueError(msg)
    corpo = [linha for linha in linhas if linha and not linha.startswith("#")]
    seed: dict[int, dict[str, str]] = {}
    for registro in csv.DictReader(corpo, delimiter=";"):
        codigo = int(registro["codigo_cvm"])
        seed.setdefault(codigo, {})[_normalizar(registro["alias"])] = registro["canonico"]
    return m.group(1), seed


def _numeros(valor: str | None) -> tuple[float, ...] | None:
    """Números do valor em texto livre; None quando não há nenhum."""
    if not valor:
        return None
    achados = _NUMERO.findall(valor)
    if not achados:
        return None
    return tuple(sorted(float(n.replace(",", ".")) for n in achados))


@dataclass(frozen=True)
class _PeriodoDaEmpresa:
    ordinal: int
    label: str
    event_type: str
    degradado: bool
    transcript_id: int
    event_types_validos: frozenset[str]  # todos os event_types NÃO-degradados do trimestre


def _linha_do_tempo(eventos: list[EventoCall]) -> list[_PeriodoDaEmpresa]:
    """Um período por trimestre: a mesma call capturada 2x é UM evento.

    Guarda o CONJUNTO de event_types não-degradados do trimestre (gap-2-5): dois
    event_types no mesmo trimestre (ex.: call trimestral + extraordinária) não
    podem colapsar num só, senão uma ausência real na trimestral fica mascarada.
    """
    por_ordinal: dict[int, list[EventoCall]] = {}
    for evento in eventos:
        por_ordinal.setdefault(evento.periodo.ordinal, []).append(evento)
    linha = []
    for ordinal in sorted(por_ordinal):
        grupo = sorted(por_ordinal[ordinal], key=lambda e: (e.degradado, e.transcript_id))
        escolhido = grupo[0]
        linha.append(
            _PeriodoDaEmpresa(
                ordinal=ordinal,
                label=escolhido.periodo.label,
                event_type=escolhido.event_type,
                degradado=all(e.degradado for e in grupo),
                transcript_id=escolhido.transcript_id,
                event_types_validos=frozenset(e.event_type for e in grupo if not e.degradado),
            )
        )
    return linha


def rastrear_promessas(
    eventos: list[EventoCall],
    guidances: list[GuidanceObservada],
    seed_empresa: dict[str, str],
) -> ResultadoPromessas:
    """Agrupa guidances em promessas longitudinais e deriva status + flags."""
    rotulo_canonico = {_normalizar(canonico): canonico for canonico in seed_empresa.values()}

    def _chave(bruta: str) -> str:
        canonico = seed_empresa.get(_normalizar(bruta))
        return _normalizar(canonico) if canonico else _normalizar(bruta)

    citacoes: dict[str, dict[int, GuidanceObservada]] = {}
    rotulos: dict[str, str] = {}
    ordem_citacao = sorted(
        guidances,
        key=lambda g: (g.periodo.ordinal, g.transcript_id, g.timestamp_inicio_seg or 0.0),
    )
    for g in ordem_citacao:
        chave = _chave(g.metrica_bruta)
        rotulos.setdefault(chave, rotulo_canonico.get(chave, g.metrica_bruta))
        citacoes.setdefault(chave, {}).setdefault(g.periodo.ordinal, g)

    linha = _linha_do_tempo(eventos)
    promessas: list[PromessaRastreada] = []
    flags: list[FlagPromessa] = []
    aberturas_por_periodo: dict[str, list[tuple[str, int]]] = {}

    for chave, por_ordinal in citacoes.items():
        origem = por_ordinal[min(por_ordinal)]
        statuses: list[StatusPeriodo] = []
        tipos_citados: set[str] = set()
        periodos_citados = 0
        ausencias = 0
        abandonada = False
        aberturas: list[str] = []
        resolucao: str | None = None
        ultima_citacao = origem
        citacao_abandono = origem  # evidência do abandono (não avança na reaparição)
        ultimo_numerico = None

        for p in linha:
            if p.ordinal < origem.periodo.ordinal:
                continue
            citacao = por_ordinal.get(p.ordinal)
            if citacao is not None:
                numeros = _numeros(citacao.valor)
                status = STATUS_PENDENTE
                if numeros and ultimo_numerico and numeros != ultimo_numerico:
                    status = STATUS_REVISADA
                if numeros:
                    ultimo_numerico = numeros
                if abandonada:  # reaparição resolve a flag
                    abandonada = False
                    resolucao = p.label
                statuses.append(
                    StatusPeriodo(
                        periodo=p.label,
                        status=status,
                        evidencia=True,
                        transcript_id=citacao.transcript_id,
                        valor=citacao.valor,
                        trecho=citacao.trecho,
                        timestamp_inicio_seg=citacao.timestamp_inicio_seg,
                    )
                )
                tipos_citados.add(citacao.event_type)
                periodos_citados += 1
                ausencias = 0
                ultima_citacao = citacao
                continue

            if abandonada or p.degradado or tipos_citados.isdisjoint(p.event_types_validos):
                continue  # ausência só conta em call válida de um tipo já citado
            ausencias += 1
            if periodos_citados >= MINIMO_PERIODOS_CITADA and ausencias >= AUSENCIAS_ABANDONO:
                abandonada = True
                resolucao = None
                aberturas.append(p.label)
                # snapshot da evidência AGORA: uma reaparição posterior avança
                # ultima_citacao, mas a flag deve apontar o abandono. (sig-prom-4)
                citacao_abandono = ultima_citacao
                aberturas_por_periodo.setdefault(p.label, []).append(
                    (rotulos[chave], p.transcript_id)
                )
                statuses.append(
                    StatusPeriodo(
                        periodo=p.label,
                        status=STATUS_ABANDONADA,
                        evidencia=False,
                        transcript_id=ultima_citacao.transcript_id,
                        valor=ultima_citacao.valor,
                        trecho=ultima_citacao.trecho,
                        timestamp_inicio_seg=ultima_citacao.timestamp_inicio_seg,
                        detalhe={
                            "periodos_citados": periodos_citados,
                            "ausencias_consecutivas": ausencias,
                            "ultima_citacao": ultima_citacao.periodo.label,
                        },
                    )
                )

        promessas.append(
            PromessaRastreada(
                metrica=rotulos[chave],
                periodo_origem=origem.periodo.label,
                transcript_origem_id=origem.transcript_id,
                texto_original=origem.trecho,
                prazo_declarado=origem.prazo,
                timestamp_inicio_seg=origem.timestamp_inicio_seg,
                statuses=statuses,
            )
        )
        if aberturas:
            flags.append(
                FlagPromessa(
                    metrica=rotulos[chave],
                    ativa=abandonada,
                    periodo_abertura=aberturas[-1],
                    periodo_resolucao=resolucao,
                    transcript_origem_id=citacao_abandono.transcript_id,
                    trecho=citacao_abandono.trecho,
                    timestamp_inicio_seg=citacao_abandono.timestamp_inicio_seg,
                    detalhe={
                        "aberturas": aberturas,
                        "ultima_citacao": ultima_citacao.periodo.label,
                    },
                )
            )

    retiradas: list[RetiradaGeral] = []
    for label, metricas_e_fontes in sorted(aberturas_por_periodo.items()):
        ordinal = next(p.ordinal for p in linha if p.label == label)
        ativas_antes = sum(
            1
            for chave, por_ordinal in citacoes.items()
            if min(por_ordinal) < ordinal
            # só promessas REAIS (sustentadas) contam no denominador — métrica
            # citada 1x nunca virou promessa (mesmo limiar do abandono) e afogava
            # a fração da retirada em bloco. (sig-prom-2)
            and len(por_ordinal) >= MINIMO_PERIODOS_CITADA
            and not _abandonada_antes(promessas, rotulos[chave], label)
        )
        n = len(metricas_e_fontes)
        fracionaria = (
            ativas_antes >= RETIRADA_MINIMO_FRACIONAL
            and n >= RETIRADA_MINIMO_FRACIONAL
            and n / max(ativas_antes, 1) >= RETIRADA_FRACAO
        )
        if n >= RETIRADA_MINIMO_ABSOLUTO or fracionaria:
            retiradas.append(
                RetiradaGeral(
                    periodo=label,
                    metricas=tuple(m for m, _ in metricas_e_fontes),
                    fonte_transcript_id=metricas_e_fontes[0][1],
                    detalhe={"abandonos": n, "ativas_antes": ativas_antes},
                )
            )
    return ResultadoPromessas(promessas=promessas, flags=flags, retiradas=retiradas)


def _abandonada_antes(promessas: list[PromessaRastreada], metrica: str, label: str) -> bool:
    """A promessa já estava abandonada (sem reaparição) antes deste período?"""
    for promessa in promessas:
        if promessa.metrica != metrica:
            continue
        estado = False
        for status in promessa.statuses:
            if status.periodo >= label:
                break
            estado = status.status == STATUS_ABANDONADA
        return estado
    return False
