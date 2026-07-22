"""Estudo de evento (pós-§17, P1.2 — preço-validador): os sinais precedem preço?

Para cada sinal com âncora DIÁRIA confiável — FR material (data_entrega),
red flag nova (data do documento de origem) e tom drift confirmado
(event_date da call) — mede o retorno anormal market-adjusted
`AR_t = r_ativo - r_IBOV` sobre `fechamento_ajustado`, acumulado (CAR) nas
janelas +1, +1..+5, +1..+20 e +1..+60 pregões após a âncora, mais a
pré-janela -5..-1 ("o mercado já sabia?"). Promessa abandonada fica FORA
(âncora trimestral, grossa demais) — decisão registrada no plano.

Os eventos vêm dos MESMOS geradores de candidatos da Etapa 10
(alerts/regras.py, réguas vigentes) — o estudo mede o que o produto
alertaria, não uma reconstrução paralela. Dias de pregão = a própria série
(sem calendário externo). Evento sem preço/âncora é CONTADO, nunca mudo.

Honestidade estatística (§7.5): sinais recomputados com as réguas de HOJE
sobre o passado = viés de look-ahead da régua — isto valida DIREÇÃO, não é
backtest de estratégia; nada de claims de significância.

Uso: uv run python -m signals.estudo_evento  (custo de LLM: zero)
"""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.orm import Session

from alerts.gerar_alertas import versoes_padrao
from alerts.regras import (
    Versoes,
    candidatos_fato_relevante,
    candidatos_red_flag_nova,
    candidatos_tom_drift,
)
from core.config import Settings
from core.models import Company, DebentureQuote, LendingPosition, MediaAsset, Price, Transcript
from ingestion.carga_precos import BENCHMARK
from ingestion.pipeline import registrar_execucao
from signals.aluguel import series_aluguel, variacao_pct
from signals.debentures import familia_do_indice, series_debentures, variacao_bps
from signals.estatistica import bootstrap_ic_mediana, teste_sinal_binomial
from signals.identidade import carregar_seed_speakers

JOB_ESTUDO = "estudo_evento"
JANELAS: tuple[tuple[int, int], ...] = ((1, 1), (1, 5), (1, 20), (1, 60))
PRE_JANELA = (-5, -1)
FUSO_SP = ZoneInfo("America/Sao_Paulo")

# Régua v0 dos sinais de mercado (aprovada pelo Beny 2026-07-19; medir antes de
# pesar). O "evento" é o cruzamento datado da alta sobre LOOKBACK_MERCADO
# pregões — o lookback é o que torna a régua "na janela" dateável point-in-time.
LOOKBACK_MERCADO = 5  # uma semana de pregões
LIMIAR_SHORT_PCT = Decimal(30)  # saldo de aluguel em aberto (linha Total)
LIMIAR_SPREAD_BPS = Decimal(50)  # taxa indicativa DI+ (a taxa É o spread)
FAMILIA_SPREAD = "DI+"


@dataclass(frozen=True)
class Serie:
    """Pregões ordenados de um símbolo: datas, fechamentos ajustados, volumes."""

    datas: list[date]
    fechamentos: list[Decimal]
    volumes: list[int | None]

    def indice_pregao_zero(self, ancora: date) -> int | None:
        for indice, dia in enumerate(self.datas):
            if dia >= ancora:
                return indice
        return None


@dataclass(frozen=True)
class Janela:
    de: int
    ate: int
    car: float
    dias: int
    parcial: bool


@dataclass(frozen=True)
class LinhaEstudo:
    tipo: str
    severidade: str
    codigo_cvm: int
    empresa: str
    simbolo: str
    ancora: date
    janelas: dict[str, Janela | None]
    pre: Janela | None


@dataclass(frozen=True)
class Relatorio:
    linhas: list[LinhaEstudo]
    excluidos: dict[str, int]


def rotulo_janela(de: int, ate: int) -> str:
    return f"{de:+d}..{ate:+d}" if de != ate else f"{de:+d}"


def retornos_por_data(serie: Serie) -> dict[date, float]:
    return {
        serie.datas[i]: float(serie.fechamentos[i] / serie.fechamentos[i - 1]) - 1.0
        for i in range(1, len(serie.datas))
    }


def calcular_janela(
    serie: Serie, retornos_benchmark: dict[date, float], *, ancora: date, de: int, ate: int
) -> Janela | None:
    """CAR market-adjusted na janela [de, ate] em PREGÕES a partir do pregão 0
    (1º pregão >= âncora). Dia sem retorno (fora da série, 1º pregão da série
    ou benchmark sem a data) não conta; nenhum dia válido → None."""
    zero = serie.indice_pregao_zero(ancora)
    if zero is None:
        return None
    car = 0.0
    dias = 0
    for deslocamento in range(de, ate + 1):
        indice = zero + deslocamento
        if indice < 1 or indice >= len(serie.datas):
            continue
        dia = serie.datas[indice]
        retorno_benchmark = retornos_benchmark.get(dia)
        if retorno_benchmark is None:
            continue
        retorno_ativo = float(serie.fechamentos[indice] / serie.fechamentos[indice - 1]) - 1.0
        car += retorno_ativo - retorno_benchmark
        dias += 1
    if dias == 0:
        return None
    return Janela(de=de, ate=ate, car=car, dias=dias, parcial=dias < (ate - de + 1))


def escolher_simbolo(series: dict[str, Serie]) -> str:
    """Classe mais líquida da empresa: maior volume mediano (desempate alfabético)."""

    def mediana_de_volume(simbolo: str) -> float:
        volumes = [v for v in series[simbolo].volumes if v is not None]
        return float(median(volumes)) if volumes else 0.0

    return min(series, key=lambda s: (-mediana_de_volume(s), s))


def detectar_cruzamentos(
    valores: Sequence[Decimal],
    *,
    medir: Callable[[list[Decimal]], Decimal | None],
    limiar: Decimal,
    lookback: int,
) -> list[int]:
    """Índices em que a medida da janela [i-lookback, i] cruza `limiar` de baixo
    para cima (rising edge). Um evento por EPISÓDIO: dispara ao cruzar e só
    re-arma quando a medida da janela volta abaixo do limiar — evita N inflado
    por dias correlacionados de uma mesma alta. Janela sem medida (base zero ou
    curta) não altera o estado de armado."""
    indices: list[int] = []
    armado = True
    for i in range(lookback, len(valores)):
        medida = medir(list(valores[i - lookback : i + 1]))
        if medida is None:
            continue
        if armado and medida >= limiar:
            indices.append(i)
            armado = False
        elif not armado and medida < limiar:
            armado = True
    return indices


# ---------------------------------------------------------------------------
# montagem sobre o banco
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Evento:
    tipo: str
    severidade: str
    company_id: int
    codigo_cvm: int
    empresa: str
    ancora: date


@dataclass(frozen=True)
class EventoMercado:
    """Cruzamento de régua de short/crédito, ancorado no dia em que o mercado
    pôde ver o nível elevado (point-in-time)."""

    company_id: int
    codigo_cvm: int
    ancora: date
    referencia: str  # ticker (short) ou código do papel (crédito)
    magnitude: Decimal  # variação no cruzamento (% no short, bps no crédito)


def _carregar_series(sessao: Session) -> tuple[dict[int, tuple[str, Serie]], Serie | None]:
    por_simbolo: dict[str, tuple[int | None, list[date], list[Decimal], list[int | None]]] = {}
    for preco in sessao.execute(sa.select(Price).order_by(Price.simbolo, Price.data)).scalars():
        registro = por_simbolo.setdefault(preco.simbolo, (preco.company_id, [], [], []))
        registro[1].append(preco.data)
        registro[2].append(preco.fechamento_ajustado)
        registro[3].append(preco.volume)

    ibov: Serie | None = None
    por_empresa_bruto: dict[int, dict[str, Serie]] = {}
    for simbolo, (company_id, datas, fechamentos, volumes) in por_simbolo.items():
        serie = Serie(datas=datas, fechamentos=fechamentos, volumes=volumes)
        if simbolo == BENCHMARK:
            ibov = serie
        elif company_id is not None:
            por_empresa_bruto.setdefault(company_id, {})[simbolo] = serie

    por_empresa: dict[int, tuple[str, Serie]] = {}
    for company_id, series in por_empresa_bruto.items():
        simbolo = escolher_simbolo(series)
        por_empresa[company_id] = (simbolo, series[simbolo])
    return por_empresa, ibov


def _codigos_cvm(sessao: Session) -> dict[int, int]:
    return {
        company_id: codigo
        for company_id, codigo in sessao.execute(sa.select(Company.id, Company.codigo_cvm)).all()
    }


def eventos_short_spike(
    sessao: Session, *, limiar: Decimal = LIMIAR_SHORT_PCT, lookback: int = LOOKBACK_MERCADO
) -> tuple[list[EventoMercado], int]:
    """Picos de aluguel em aberto (linha Total) de TODO o universo: alta do saldo
    que cruza `limiar` sobre `lookback` pregões. Série curta demais para o
    lookback é CONTADA (o problema de N do short, honesto), nunca muda."""
    codigos = _codigos_cvm(sessao)
    company_ids = sessao.execute(sa.select(LendingPosition.company_id).distinct()).scalars().all()
    eventos: list[EventoMercado] = []
    serie_curta = 0
    for company_id in company_ids:
        for serie in series_aluguel(sessao, company_id):
            valores = [ponto.saldo_quantidade for ponto in serie.pontos]
            datas = [ponto.data for ponto in serie.pontos]
            if len(valores) <= lookback:
                serie_curta += 1
                continue
            for i in detectar_cruzamentos(
                valores, medir=variacao_pct, limiar=limiar, lookback=lookback
            ):
                magnitude = variacao_pct(valores[i - lookback : i + 1])
                assert magnitude is not None  # o cruzamento garante medida >= limiar
                eventos.append(
                    EventoMercado(
                        company_id, codigos[company_id], datas[i], serie.ticker, magnitude
                    )
                )
    return eventos, serie_curta


def eventos_spread_widening(
    sessao: Session,
    *,
    limiar: Decimal = LIMIAR_SPREAD_BPS,
    lookback: int = LOOKBACK_MERCADO,
    familia: str = FAMILIA_SPREAD,
) -> tuple[list[EventoMercado], int]:
    """Aberturas de spread de crédito de TODO o universo: só a família onde a
    taxa É o spread (DI+); IPCA+/prefixado ficam fora (§14, nunca mistura). Alta
    da taxa indicativa que cruza `limiar` bps sobre `lookback` pregões. Papel
    curto demais para o lookback é contado."""
    codigos = _codigos_cvm(sessao)
    company_ids = sessao.execute(sa.select(DebentureQuote.company_id).distinct()).scalars().all()
    eventos: list[EventoMercado] = []
    serie_curta = 0
    for company_id in company_ids:
        for serie in series_debentures(sessao, company_id):
            if familia_do_indice(serie.indice) != familia:
                continue
            valores = [ponto.taxa for ponto in serie.pontos]
            datas = [ponto.data for ponto in serie.pontos]
            if len(valores) <= lookback:
                serie_curta += 1
                continue
            for i in detectar_cruzamentos(
                valores, medir=variacao_bps, limiar=limiar, lookback=lookback
            ):
                magnitude = variacao_bps(valores[i - lookback : i + 1])
                assert magnitude is not None
                eventos.append(
                    EventoMercado(
                        company_id, codigos[company_id], datas[i], serie.codigo, magnitude
                    )
                )
    return eventos, serie_curta


def _eventos_dos_sinais(sessao: Session, versoes: Versoes) -> tuple[list[_Evento], Counter[str]]:
    excluidos: Counter[str] = Counter()
    eventos: list[_Evento] = []
    seed = carregar_seed_speakers()[1]

    frs, falhas_fr = candidatos_fato_relevante(sessao, versoes)
    flags, falhas_flag, nao_configuradas = candidatos_red_flag_nova(sessao, versoes)
    drifts, falhas_drift = candidatos_tom_drift(sessao, versoes, seed)
    if falhas_fr or falhas_flag or falhas_drift:
        excluidos["falha_de_evidencia"] = len(falhas_fr) + len(falhas_flag) + len(falhas_drift)
    if nao_configuradas:
        excluidos["flag_sem_detector_configurado"] = nao_configuradas

    for candidato in [*frs, *flags]:
        if candidato.data_mundo is None:
            excluidos[f"{candidato.tipo}:ancora_trimestral"] += 1
            continue
        eventos.append(
            _Evento(
                tipo=candidato.tipo,
                severidade=candidato.severidade,
                company_id=candidato.company_id,
                codigo_cvm=candidato.codigo_cvm,
                empresa="",
                ancora=candidato.data_mundo,
            )
        )

    from signals.insiders import eventos_insider

    eventos_de_insider, sem_entrega = eventos_insider(sessao)
    if sem_entrega:
        excluidos["insider_venda_relevante:sem_data_entrega"] = sem_entrega
    # dedup por (company_id, ancora): duas vendas relevantes no MESMO mês/empresa
    # (ex.: Diretoria + Conselho) partilham a data de entrega, e o CAR é função
    # pura de (série, âncora) — são a MESMA medição. Contá-las 2x inflaria o N do
    # maior peso do placar com observações idênticas duplicadas (gap-2-2). O
    # dedup é LOCAL ao estudo: o briefing (outro consumidor) segue vendo os dois.
    vistos_insider: set[tuple[int, date]] = set()
    for insider in eventos_de_insider:
        chave = (insider.company_id, insider.ancora)
        if chave in vistos_insider:
            continue
        vistos_insider.add(chave)
        eventos.append(
            _Evento(
                tipo="insider_venda_relevante",
                severidade="regua-v0",
                company_id=insider.company_id,
                codigo_cvm=insider.codigo_cvm,
                empresa="",
                ancora=insider.ancora,
            )
        )

    data_por_transcript = {
        transcript_id: event_date
        for transcript_id, event_date in sessao.execute(
            sa.select(Transcript.id, MediaAsset.event_date).join(
                MediaAsset, MediaAsset.id == Transcript.media_asset_id
            )
        ).all()
    }
    for candidato in drifts:
        datas = [
            data_por_transcript.get(tid) for tid in candidato.detalhe.get("transcript_ids", [])
        ]
        validas = [d for d in datas if d is not None]
        if not validas:
            excluidos["tom_drift:call_sem_event_date"] += 1
            continue
        eventos.append(
            _Evento(
                tipo=candidato.tipo,
                severidade=candidato.severidade,
                company_id=candidato.company_id,
                codigo_cvm=candidato.codigo_cvm,
                empresa="",
                ancora=max(validas),
            )
        )

    spikes, curta_short = eventos_short_spike(sessao)
    if curta_short:
        excluidos["aluguel_pico_relevante:serie_curta"] = curta_short
    for spike in spikes:
        eventos.append(
            _Evento(
                tipo="aluguel_pico_relevante",
                severidade="regua-v0",
                company_id=spike.company_id,
                codigo_cvm=spike.codigo_cvm,
                empresa="",
                ancora=spike.ancora,
            )
        )

    aberturas, curta_credito = eventos_spread_widening(sessao)
    if curta_credito:
        excluidos["spread_credito_abertura:serie_curta"] = curta_credito
    for abertura in aberturas:
        eventos.append(
            _Evento(
                tipo="spread_credito_abertura",
                severidade="regua-v0",
                company_id=abertura.company_id,
                codigo_cvm=abertura.codigo_cvm,
                empresa="",
                ancora=abertura.ancora,
            )
        )
    return eventos, excluidos


def executar_estudo(engine: sa.Engine) -> Relatorio:
    versoes = versoes_padrao(Settings().extraction_modelo)
    with registrar_execucao(engine, JOB_ESTUDO) as execucao:
        with Session(engine) as sessao:
            series_por_empresa, ibov = _carregar_series(sessao)
            if ibov is None:
                raise RuntimeError(
                    "sem série do benchmark — rode uv run python -m ingestion.carga_precos"
                )
            eventos, excluidos = _eventos_dos_sinais(sessao, versoes)
            nomes = {
                company_id: nome
                for company_id, nome in sessao.execute(
                    sa.text("select id, nome_pregao from companies")
                ).all()
            }

        retornos_ibov = retornos_por_data(ibov)
        linhas: list[LinhaEstudo] = []
        for evento in eventos:
            par = series_por_empresa.get(evento.company_id)
            if par is None:
                excluidos["sem_serie_de_preco"] += 1
                continue
            simbolo, serie = par
            janelas = {
                rotulo_janela(de, ate): calcular_janela(
                    serie, retornos_ibov, ancora=evento.ancora, de=de, ate=ate
                )
                for de, ate in JANELAS
            }
            if all(j is None for j in janelas.values()):
                excluidos["ancora_fora_da_serie_de_preco"] += 1
                continue
            linhas.append(
                LinhaEstudo(
                    tipo=evento.tipo,
                    severidade=evento.severidade,
                    codigo_cvm=evento.codigo_cvm,
                    empresa=nomes.get(evento.company_id, str(evento.codigo_cvm)),
                    simbolo=simbolo,
                    ancora=evento.ancora,
                    janelas=janelas,
                    pre=calcular_janela(
                        serie,
                        retornos_ibov,
                        ancora=evento.ancora,
                        de=PRE_JANELA[0],
                        ate=PRE_JANELA[1],
                    ),
                )
            )
        execucao.docs_processados = len(linhas)
        execucao.detalhe = {"excluidos": dict(excluidos)}
    return Relatorio(linhas=linhas, excluidos=dict(excluidos))


# ---------------------------------------------------------------------------
# relatório
# ---------------------------------------------------------------------------


def _pct(valor: float) -> str:
    return f"{valor * 100:+.2f}%".replace(".", ",")


def _ic_bootstrap(valores: Sequence[float]) -> str:
    ic = bootstrap_ic_mediana(valores)
    return f"[{_pct(ic.inferior)}, {_pct(ic.superior)}]"


def _celula_p(valores: Sequence[float]) -> str:
    teste = teste_sinal_binomial(valores)
    sufixo = f" ({teste.zeros} zero(s) fora)" if teste.zeros else ""
    return f"{teste.p_valor:.3f}".replace(".", ",") + sufixo


def render_relatorio(relatorio: Relatorio) -> str:
    grupos: dict[tuple[str, str], list[LinhaEstudo]] = {}
    for linha in relatorio.linhas:
        grupos.setdefault((linha.tipo, linha.severidade), []).append(linha)

    partes = [
        "# Estudo de evento — sinais Binah vs reação da ação",
        "",
        f"Gerado em {datetime.now(tz=FUSO_SP).date().isoformat()} · "
        f"{len(relatorio.linhas)} eventos medidos · AR = retorno do ativo - IBOV "
        "(fechamento ajustado) · janelas em pregões.",
        "",
        "**Leitura honesta (§7.5):** sinais recomputados com as réguas de hoje sobre o "
        "passado (viés de look-ahead da régua); promessa abandonada fora (âncora "
        "trimestral). Isto valida DIREÇÃO — não é backtest de estratégia. "
        "Significância: IC 95% da MEDIANA por bootstrap (seed fixa, "
        "reamostragem com reposição) e teste de sinal exato (binomial bicaudal vs "
        "50%) — medem se a direção difere do acaso; o caveat de look-ahead permanece.",
        "",
        "**Clustering por emissor:** sinais de mercado contam por SÉRIE — ticker no "
        "short, papel no crédito. Vários papéis de um mesmo emissor viram vários "
        "eventos correlacionados; leia o N ao lado das empresas distintas do grupo.",
        "",
    ]

    rotulos_destaque = ("+1..+20", "+1..+60")
    linhas_destaque: list[str] = []
    for (tipo, severidade), linhas in sorted(grupos.items()):
        for rotulo in rotulos_destaque:
            valores = [
                janela.car for li in linhas if (janela := li.janelas.get(rotulo)) is not None
            ]
            if not valores:
                continue
            negativos = sum(1 for v in valores if v < 0) / len(valores)
            linhas_destaque.append(
                f"| {tipo} · {severidade} | {rotulo} | {len(valores)} | "
                f"{_pct(median(valores))} | {_ic_bootstrap(valores)} | "
                f"{negativos * 100:.0f}% | {_celula_p(valores)} |"
            )
    if linhas_destaque:
        partes.extend(
            [
                "## Destaque: +1..+20 vs +1..+60",
                "",
                "A janela que ancora os pesos vs a janela em que a deriva se esgota — "
                "mediana, IC bootstrap e teste de sinal lado a lado (a pergunta da "
                "auditoria ao pilar insider).",
                "",
                "| sinal | janela | N | CAR mediano | IC95% mediana | % negativo | p sinal |",
                "|---|---|---|---|---|---|---|",
                *linhas_destaque,
                "",
            ]
        )
    for (tipo, severidade), linhas in sorted(grupos.items()):
        emissores = len({linha.codigo_cvm for linha in linhas})
        rotulo_emp = "empresa" if emissores == 1 else "empresas"
        partes.append(
            f"## {tipo} · severidade {severidade} (N={len(linhas)} · {emissores} {rotulo_emp})"
        )
        partes.append("")
        partes.append(
            "| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | "
            "% negativo | p sinal |"
        )
        partes.append("|---|---|---|---|---|---|---|")
        rotulos = [rotulo_janela(de, ate) for de, ate in JANELAS]
        for rotulo in ["pré -5..-1", *rotulos]:
            if rotulo == "pré -5..-1":
                valores = [li.pre.car for li in linhas if li.pre is not None]
            else:
                valores = [
                    janela.car for li in linhas if (janela := li.janelas.get(rotulo)) is not None
                ]
            if not valores:
                partes.append(f"| {rotulo} | 0 | — | — | — | — | — |")
                continue
            negativos = sum(1 for v in valores if v < 0) / len(valores)
            partes.append(
                f"| {rotulo} | {len(valores)} | {_pct(sum(valores) / len(valores))} | "
                f"{_pct(median(valores))} | {_ic_bootstrap(valores)} | "
                f"{negativos * 100:.0f}% | {_celula_p(valores)} |"
            )
        partes.append("")
    if relatorio.excluidos:
        partes.append("## Excluídos (contados, nunca mudos)")
        partes.append("")
        for motivo, quantidade in sorted(relatorio.excluidos.items()):
            partes.append(f"- {motivo}: {quantidade}")
        partes.append("")
    return "\n".join(partes)


def main() -> int:
    engine = sa.create_engine(Settings().database_url)
    relatorio = executar_estudo(engine)
    texto = render_relatorio(relatorio)
    destino = Path("saidas")
    destino.mkdir(exist_ok=True)
    arquivo = destino / f"estudo_evento_{datetime.now(tz=UTC).strftime('%Y%m%d_%H%M')}.md"
    arquivo.write_text(texto, encoding="utf-8")
    print(texto)
    print(f"[relatório gravado em {arquivo}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
