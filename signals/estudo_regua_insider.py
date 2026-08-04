"""Estudo de régua — pilar insider: a régua de produção comparada com a literatura.

O maior peso do placar (PESO_INSIDER_VENDA = 12) está ancorado na régua
"venda BRUTA >= 20% do saldo do grupo no mês". Este estudo mede, sobre os
MESMOS preços e o MESMO motor de CAR do estudo de evento, três réguas:

- ``bruta_20`` (produção): ``mes.relevante`` de signals/insiders.py, sem
  reimplementação — um teste trava baseline == produção.
- ``liquida_p90`` (Lakonishok & Lee, 2001 — net purchases): venda LÍQUIDA do
  mês (vendido - comprado) sobre o saldo, com limiar re-derivado como P90 da
  distribuição líquida — netar sem re-derivar o limiar descalibraria a régua.
- ``bruta_nao_rotineira`` (Cohen, Malloy & Pomorski, 2012 — routine vs
  opportunistic, adaptado): o CVM 44 é agregado por (empresa, mês, grupo),
  sem identidade individual; "rotina" aqui é o MESMO grupo vendendo no MESMO
  mês-calendário em >= 2 anos anteriores (vesting aparece assim no agregado).
- ``absoluta_p90`` (caso DIRR3, 2026-08-04): venda do mês em R$ (quantidade x
  preço do próprio formulário) >= P90 dos meses com venda — TODOS os cargos,
  INCLUINDO controlador (R$ 40 mi = 1,2% da posição dele: invisível ao %).
- ``adtv_p90``: a mesma venda em R$ normalizada pela liquidez do papel
  (mediana do financeiro diário dos 21 pregões anteriores ao mês) >= P90.

Só leitura do banco + relatório em ``saidas/`` + telemetria em pipeline_runs.
Nenhuma constante de produção muda — o relatório é a tabela de decisão do
dono (honestidade-1, sig-score-2).

Uso: uv run python -m signals.estudo_regua_insider  (custo de LLM: zero)
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from statistics import median

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, InsiderMove, Price
from ingestion.pipeline import registrar_execucao
from signals.estatistica import bootstrap_ic_mediana, percentil, teste_sinal_binomial
from signals.estudo_evento import (
    FUSO_SP,
    JANELAS,
    PRE_JANELA,
    _carregar_series,
    calcular_janela,
    retornos_por_data,
    rotulo_janela,
)
from signals.insiders import (
    ATIVO_REGUA,
    CARGOS_REGUA,
    MOVIMENTACOES_VENDA,
    MesInsider,
    _agregar,
    _linhas_ultima_versao,
)

JOB_ESTUDO_REGUA = "estudo_regua_insider"
MIN_ANOS_ROTINA = 2
ROTULO_PRE = "pré -5..-1"
PREGOES_ADTV = 21
MINIMO_PREGOES_ADTV = 10

# calibração documentada da régua de produção (insiders.py, 2026-07-16) — a
# distribuição bruta re-derivada é confrontada com isto no relatório
CALIBRACAO_DOCUMENTADA = {"n": 1_778, "p90": 0.213}

# o mês que motivou as réguas absolutas: venda do controlador da Direcional
# no mês do pico da ação — 1,2% da posição (invisível ao %), ~50x o R$ típico
CASO_REFERENCIA = {
    "codigo_cvm": 21350,
    "mes": date(2025, 12, 1),
    "cargo": "Controlador ou Vinculado",
    "rotulo": "DIRR3 dez/2025 — venda do controlador (R$ ~40 mi, 1,2% da posição)",
}

REGUAS: tuple[tuple[str, str], ...] = (
    ("bruta_20", "produção: venda bruta >= 20% do saldo do grupo no mês"),
    ("liquida_p90", "venda líquida (vendido - comprado) >= P90 da distribuição líquida"),
    (
        "bruta_nao_rotineira",
        "bruta 20% excluindo meses rotineiros (mesmo mês-calendário em >= 2 anos anteriores)",
    ),
    (
        "absoluta_p90",
        "venda do mês em R$ >= P90 dos meses com venda — todos os cargos, incl. controlador",
    ),
    (
        "adtv_p90",
        "venda R$ / ADTV(21 pregões anteriores) >= P90 — todos os cargos, incl. controlador",
    ),
)


@dataclass(frozen=True)
class MesGrupo:
    """MesInsider + a empresa dona — o que _agregar não devolve.

    `venda_reais` = soma de quantidade x preço unitário das linhas de venda do
    formulário; None quando alguma venda do mês veio sem preço (um total
    parcial subestimaria — número nenhum em vez de número podre)."""

    company_id: int
    resumo: MesInsider
    venda_reais: float | None = None


@dataclass(frozen=True)
class EventoRegua:
    company_id: int
    ancora: date  # data_entrega — quando o mercado soube


@dataclass(frozen=True)
class ResultadoRegua:
    nome: str
    descricao: str
    limiar: float
    eventos: int  # eventos com pelo menos uma janela medida
    empresas: int
    excluidos: dict[str, int]
    janelas: dict[str, list[float]]  # rótulo -> CARs válidos


@dataclass(frozen=True)
class RelatorioReguas:
    resultados: list[ResultadoRegua]
    n_meses_grupo: int
    dist_bruta: list[float]
    dist_liquida: list[float]
    limiar_liquido: float
    rotina_por_ano: dict[int, tuple[int, int]]  # ano -> (relevantes, rotineiros)
    dist_reais: list[float] = field(default_factory=list)
    dist_adtv: list[float] = field(default_factory=list)
    limiar_absoluto: float = float("inf")
    limiar_adtv: float = float("inf")
    # o mês de referência (DIRR3 dez/2025) teria disparado? régua -> veredito
    caso_referencia: dict[str, bool] | None = None


def _vendas_em_reais(
    linhas: list[InsiderMove],
) -> dict[tuple[int, date, str], float | None]:
    """Venda do mês em R$ por (empresa, mês, cargo) — None se alguma venda
    veio sem preço unitário (mês incompleto, nunca total parcial)."""
    total: dict[tuple[int, date, str], Decimal] = {}
    incompletos: set[tuple[int, date, str]] = set()
    for linha in linhas:
        if linha.tipo_ativo != ATIVO_REGUA or linha.tipo_movimentacao not in MOVIMENTACOES_VENDA:
            continue
        chave = (linha.company_id, linha.data_referencia, linha.tipo_cargo)
        if linha.preco_unitario is None:
            incompletos.add(chave)
            continue
        total[chave] = total.get(chave, Decimal(0)) + linha.quantidade * linha.preco_unitario
    return {
        chave: None if chave in incompletos else float(valor) for chave, valor in total.items()
    } | dict.fromkeys(incompletos)


def meses_grupo_universo(sessao: Session) -> list[MesGrupo]:
    """Todos os meses-grupo do universo (última versão por empresa/mês),
    agregados pela MESMA função da produção."""
    por_empresa: dict[int, list[InsiderMove]] = {}
    todas: list[InsiderMove] = _linhas_ultima_versao(sessao)
    for linha in todas:
        por_empresa.setdefault(linha.company_id, []).append(linha)
    reais = _vendas_em_reais(todas)
    return [
        MesGrupo(
            company_id=company_id,
            resumo=resumo,
            venda_reais=reais.get((company_id, resumo.mes, resumo.cargo)),
        )
        for company_id, linhas in sorted(por_empresa.items())
        for resumo in _agregar(linhas)
    ]


def adtv_anterior(
    financeiro: list[tuple[date, float]],
    mes: date,
    *,
    pregoes: int = PREGOES_ADTV,
    minimo: int = MINIMO_PREGOES_ADTV,
) -> float | None:
    """Mediana do financeiro diário (fechamento x volume) dos últimos
    `pregoes` pregões ESTRITAMENTE anteriores ao 1º dia do mês; None com
    menos de `minimo` pregões (liquidez não estimável)."""
    anteriores = [valor for dia, valor in financeiro if dia < mes]
    janela = anteriores[-pregoes:]
    if len(janela) < minimo:
        return None
    return float(median(janela))


def _carregar_financeiro_diario(sessao: Session) -> dict[int, list[tuple[date, float]]]:
    """Financeiro diário (fechamento cru x volume) por empresa, ordenado."""
    consulta = (
        sa.select(Price.company_id, Price.data, Price.fechamento, Price.volume)
        .where(Price.company_id.is_not(None), Price.volume.is_not(None), Price.volume > 0)
        .order_by(Price.company_id, Price.data)
    )
    series: dict[int, list[tuple[date, float]]] = {}
    for company_id, dia, fechamento, volume in sessao.execute(consulta):
        series.setdefault(company_id, []).append((dia, float(fechamento) * float(volume)))
    return series


def adtv_por_mes_universo(
    meses: list[MesGrupo], financeiro: dict[int, list[tuple[date, float]]]
) -> dict[tuple[int, date], float]:
    """ADTV por (empresa, mês) só para os meses que aparecem no VLMO."""
    resultado: dict[tuple[int, date], float] = {}
    for item in meses:
        chave = (item.company_id, item.resumo.mes)
        if chave in resultado:
            continue
        serie = financeiro.get(item.company_id)
        if serie is None:
            continue
        adtv = adtv_anterior(serie, item.resumo.mes)
        if adtv is not None:
            resultado[chave] = adtv
    return resultado


def pct_liquido(resumo: MesInsider) -> float | None:
    """Venda líquida do mês sobre o saldo inicial; sem venda líquida positiva
    (ou sem saldo) não há observação — espelha a semântica do pct bruto."""
    if resumo.saldo_inicial is None or resumo.saldo_inicial <= 0:
        return None
    liquido = resumo.vendido - resumo.comprado
    if liquido <= 0:
        return None
    return float(liquido / resumo.saldo_inicial)


def distribuicao_pct(meses: list[MesGrupo], *, liquida: bool) -> list[float]:
    """População de calibração: meses-grupo dos CARGOS_REGUA com venda (bruta
    ou líquida) positiva — a bruta deve reproduzir a calibração documentada."""
    valores: list[float] = []
    for item in meses:
        resumo = item.resumo
        if resumo.cargo not in CARGOS_REGUA:
            continue
        pct = pct_liquido(resumo) if liquida else resumo.pct_saldo_vendido
        if pct is not None:
            valores.append(pct)
    return valores


def distribuicao_reais(meses: list[MesGrupo]) -> list[float]:
    """Meses com venda em R$ completa e positiva — TODOS os cargos (o caso
    DIRR3 é do controlador, que a régua percentual exclui por desenho)."""
    return [
        item.venda_reais for item in meses if item.venda_reais is not None and item.venda_reais > 0
    ]


def distribuicao_adtv(
    meses: list[MesGrupo], adtv_por_mes: dict[tuple[int, date], float]
) -> list[float]:
    """Razão venda R$ / ADTV para os meses com ambos disponíveis."""
    valores: list[float] = []
    for item in meses:
        if item.venda_reais is None or item.venda_reais <= 0:
            continue
        adtv = adtv_por_mes.get((item.company_id, item.resumo.mes))
        if adtv:
            valores.append(item.venda_reais / adtv)
    return valores


def historico_vendas(meses: list[MesGrupo]) -> dict[tuple[int, str, int], set[int]]:
    """Anos com venda do grupo, por (empresa, cargo, mês-calendário)."""
    historico: dict[tuple[int, str, int], set[int]] = {}
    for item in meses:
        if item.resumo.vendido > 0:
            chave = (item.company_id, item.resumo.cargo, item.resumo.mes.month)
            historico.setdefault(chave, set()).add(item.resumo.mes.year)
    return historico


def e_rotineiro(
    historico: dict[tuple[int, str, int], set[int]],
    company_id: int,
    cargo: str,
    mes: date,
    *,
    min_anos: int = MIN_ANOS_ROTINA,
) -> bool:
    """Proxy CMP para dado agregado: o mesmo grupo vendeu no mesmo
    mês-calendário em >= min_anos anos anteriores distintos. 2021-22 nunca é
    rotineiro (sem histórico) — contado e declarado no relatório."""
    anos = historico.get((company_id, cargo, mes.month), set())
    return sum(1 for ano in anos if ano < mes.year) >= min_anos


def contagem_rotina_por_ano(
    meses: list[MesGrupo], historico: dict[tuple[int, str, int], set[int]]
) -> dict[int, tuple[int, int]]:
    """Por ano: (meses-grupo relevantes, dos quais rotineiros) — expõe a
    fraqueza do proxy nos primeiros anos da série."""
    contagem: dict[int, list[int]] = {}
    for item in meses:
        resumo = item.resumo
        if not resumo.relevante:
            continue
        registro = contagem.setdefault(resumo.mes.year, [0, 0])
        registro[0] += 1
        if e_rotineiro(historico, item.company_id, resumo.cargo, resumo.mes):
            registro[1] += 1
    return {ano: (r[0], r[1]) for ano, r in sorted(contagem.items())}


def eventos_da_regua(
    meses: list[MesGrupo],
    regua: str,
    *,
    limiar_liquido: float | None = None,
    historico: dict[tuple[int, str, int], set[int]] | None = None,
    limiar_absoluto: float | None = None,
    limiar_adtv: float | None = None,
    adtv_por_mes: dict[tuple[int, date], float] | None = None,
) -> tuple[list[EventoRegua], Counter[str]]:
    """Eventos (empresa, âncora=data_entrega) da régua, com o MESMO dedup por
    (empresa, âncora) do estudo de evento — CAR é função pura de (série,
    âncora); contar Diretoria + Conselho do mesmo mês 2x inflaria o N."""
    excluidos: Counter[str] = Counter()
    eventos: list[EventoRegua] = []
    vistos: set[tuple[int, date]] = set()
    for item in meses:
        resumo = item.resumo
        if regua == "bruta_20":
            dispara = resumo.relevante
        elif regua == "liquida_p90":
            if limiar_liquido is None:
                raise ValueError("liquida_p90 exige limiar_liquido derivado")
            liquido = pct_liquido(resumo)
            dispara = (
                resumo.cargo in CARGOS_REGUA and liquido is not None and liquido >= limiar_liquido
            )
        elif regua == "bruta_nao_rotineira":
            if historico is None:
                raise ValueError("bruta_nao_rotineira exige o histórico de vendas")
            dispara = resumo.relevante
            if dispara and e_rotineiro(historico, item.company_id, resumo.cargo, resumo.mes):
                excluidos["rotineiro_filtrado"] += 1
                dispara = False
        elif regua == "absoluta_p90":
            if limiar_absoluto is None:
                raise ValueError("absoluta_p90 exige limiar_absoluto derivado")
            if item.venda_reais is None and resumo.vendido > 0:
                excluidos["venda_sem_preco_unitario"] += 1
                continue
            dispara = item.venda_reais is not None and item.venda_reais >= limiar_absoluto
        elif regua == "adtv_p90":
            if limiar_adtv is None or adtv_por_mes is None:
                raise ValueError("adtv_p90 exige limiar_adtv derivado e o mapa de ADTV")
            if item.venda_reais is None and resumo.vendido > 0:
                excluidos["venda_sem_preco_unitario"] += 1
                continue
            if item.venda_reais is None or item.venda_reais <= 0:
                dispara = False
            else:
                adtv = adtv_por_mes.get((item.company_id, resumo.mes))
                if adtv is None:
                    excluidos["sem_adtv"] += 1
                    continue
                dispara = item.venda_reais / adtv >= limiar_adtv
        else:
            raise ValueError(f"régua desconhecida: {regua}")
        if not dispara:
            continue
        if resumo.data_entrega is None:
            excluidos["sem_data_entrega"] += 1
            continue
        chave = (item.company_id, resumo.data_entrega)
        if chave in vistos:
            excluidos["dedup_mesma_ancora"] += 1
            continue
        vistos.add(chave)
        eventos.append(EventoRegua(company_id=item.company_id, ancora=resumo.data_entrega))
    return eventos, excluidos


def _veredito_caso_referencia(
    meses: list[MesGrupo],
    adtv_por_mes: dict[tuple[int, date], float],
    historico: dict[tuple[int, str, int], set[int]],
    limiares: dict[str, float],
    company_id: int | None,
) -> dict[str, bool] | None:
    """O mês de CASO_REFERENCIA teria disparado cada régua? None sem o dado."""
    if company_id is None:
        return None
    alvo = next(
        (
            item
            for item in meses
            if item.company_id == company_id
            and item.resumo.mes == CASO_REFERENCIA["mes"]
            and item.resumo.cargo == CASO_REFERENCIA["cargo"]
        ),
        None,
    )
    if alvo is None:
        return None
    resumo = alvo.resumo
    liquido = pct_liquido(resumo)
    adtv = adtv_por_mes.get((company_id, resumo.mes))
    return {
        "bruta_20": resumo.relevante,
        "liquida_p90": (
            resumo.cargo in CARGOS_REGUA
            and liquido is not None
            and liquido >= limiares["liquida_p90"]
        ),
        "bruta_nao_rotineira": resumo.relevante
        and not e_rotineiro(historico, company_id, resumo.cargo, resumo.mes),
        "absoluta_p90": alvo.venda_reais is not None
        and alvo.venda_reais >= limiares["absoluta_p90"],
        "adtv_p90": (
            alvo.venda_reais is not None
            and adtv is not None
            and alvo.venda_reais / adtv >= limiares["adtv_p90"]
        ),
    }


def executar_estudo_reguas(engine: sa.Engine) -> RelatorioReguas:
    with registrar_execucao(engine, JOB_ESTUDO_REGUA) as execucao:
        with Session(engine) as sessao:
            series_por_empresa, ibov = _carregar_series(sessao)
            if ibov is None:
                raise RuntimeError(
                    "sem série do benchmark — rode uv run python -m ingestion.carga_precos"
                )
            meses = meses_grupo_universo(sessao)
            financeiro = _carregar_financeiro_diario(sessao)
            caso_company_id = sessao.execute(
                sa.select(Company.id).where(Company.codigo_cvm == CASO_REFERENCIA["codigo_cvm"])
            ).scalar_one_or_none()

        retornos_ibov = retornos_por_data(ibov)
        dist_bruta = distribuicao_pct(meses, liquida=False)
        dist_liquida = distribuicao_pct(meses, liquida=True)
        limiar_liquido = percentil(dist_liquida, 90) if dist_liquida else float("inf")
        historico = historico_vendas(meses)
        adtv_meses = adtv_por_mes_universo(meses, financeiro)
        dist_reais = distribuicao_reais(meses)
        dist_adtv = distribuicao_adtv(meses, adtv_meses)
        limiar_absoluto = percentil(dist_reais, 90) if dist_reais else float("inf")
        limiar_adtv = percentil(dist_adtv, 90) if dist_adtv else float("inf")

        from signals.insiders import LIMIAR_VENDA_RELEVANTE

        limiares = {
            "bruta_20": LIMIAR_VENDA_RELEVANTE,
            "liquida_p90": limiar_liquido,
            "bruta_nao_rotineira": LIMIAR_VENDA_RELEVANTE,
            "absoluta_p90": limiar_absoluto,
            "adtv_p90": limiar_adtv,
        }
        resultados: list[ResultadoRegua] = []
        for nome, descricao in REGUAS:
            eventos, excluidos = eventos_da_regua(
                meses,
                nome,
                limiar_liquido=limiar_liquido,
                historico=historico,
                limiar_absoluto=limiar_absoluto,
                limiar_adtv=limiar_adtv,
                adtv_por_mes=adtv_meses,
            )
            rotulos = [ROTULO_PRE, *(rotulo_janela(de, ate) for de, ate in JANELAS)]
            valores_por_janela: dict[str, list[float]] = {rotulo: [] for rotulo in rotulos}
            medidos: list[EventoRegua] = []
            for evento in eventos:
                par = series_por_empresa.get(evento.company_id)
                if par is None:
                    excluidos["sem_serie_de_preco"] += 1
                    continue
                _, serie = par
                janelas = {
                    rotulo_janela(de, ate): calcular_janela(
                        serie, retornos_ibov, ancora=evento.ancora, de=de, ate=ate
                    )
                    for de, ate in JANELAS
                }
                if all(janela is None for janela in janelas.values()):
                    excluidos["ancora_fora_da_serie_de_preco"] += 1
                    continue
                medidos.append(evento)
                for rotulo, janela in janelas.items():
                    if janela is not None:
                        valores_por_janela[rotulo].append(janela.car)
                pre = calcular_janela(
                    serie, retornos_ibov, ancora=evento.ancora, de=PRE_JANELA[0], ate=PRE_JANELA[1]
                )
                if pre is not None:
                    valores_por_janela[ROTULO_PRE].append(pre.car)
            resultados.append(
                ResultadoRegua(
                    nome=nome,
                    descricao=descricao,
                    limiar=limiares[nome],
                    eventos=len(medidos),
                    empresas=len({evento.company_id for evento in medidos}),
                    excluidos=dict(excluidos),
                    janelas=valores_por_janela,
                )
            )
        execucao.docs_processados = sum(resultado.eventos for resultado in resultados)
        execucao.detalhe = {
            "n_meses_grupo": len(meses),
            "limiar_liquido": limiar_liquido if dist_liquida else None,
            "eventos_por_regua": {r.nome: r.eventos for r in resultados},
        }
    return RelatorioReguas(
        resultados=resultados,
        n_meses_grupo=len(meses),
        dist_bruta=dist_bruta,
        dist_liquida=dist_liquida,
        limiar_liquido=limiar_liquido,
        rotina_por_ano=contagem_rotina_por_ano(meses, historico),
        dist_reais=dist_reais,
        dist_adtv=dist_adtv,
        limiar_absoluto=limiar_absoluto,
        limiar_adtv=limiar_adtv,
        caso_referencia=_veredito_caso_referencia(
            meses, adtv_meses, historico, limiares, caso_company_id
        ),
    )


# ---------------------------------------------------------------------------
# relatório
# ---------------------------------------------------------------------------


def _pct(valor: float) -> str:
    return f"{valor * 100:+.2f}%".replace(".", ",")


def _pct_simples(valor: float) -> str:
    return f"{valor * 100:.1f}%".replace(".", ",")


def _reais_mi(valor: float) -> str:
    return f"R$ {valor / 1e6:.1f} mi".replace(".", ",")


def _multiplo(valor: float) -> str:
    return f"{valor:.2f}x".replace(".", ",")


def _formato_limiar(nome: str, limiar: float) -> str:
    if limiar == float("inf"):
        return "n/d"
    if nome == "absoluta_p90":
        return _reais_mi(limiar)
    if nome == "adtv_p90":
        return f"{_multiplo(limiar)} do ADTV"
    return _pct_simples(limiar)


def _linha_distribuicao(
    nome: str, valores: list[float], formato: Callable[[float], str] = _pct_simples
) -> str:
    if not valores:
        return f"| {nome} | 0 | — | — | — | — |"
    celulas = " | ".join(formato(percentil(valores, p)) for p in (50, 75, 90, 95))
    return f"| {nome} | {len(valores)} | {celulas} |"


def _tabela_car(valores_por_janela: dict[str, list[float]]) -> list[str]:
    linhas = [
        "| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | "
        "% negativo | p sinal |",
        "|---|---|---|---|---|---|---|",
    ]
    for rotulo, valores in valores_por_janela.items():
        if not valores:
            linhas.append(f"| {rotulo} | 0 | — | — | — | — | — |")
            continue
        ic = bootstrap_ic_mediana(valores)
        teste = teste_sinal_binomial(valores)
        negativos = sum(1 for v in valores if v < 0) / len(valores)
        p_celula = f"{teste.p_valor:.3f}".replace(".", ",")
        if teste.zeros:
            p_celula += f" ({teste.zeros} zero(s) fora)"
        linhas.append(
            f"| {rotulo} | {len(valores)} | {_pct(sum(valores) / len(valores))} | "
            f"{_pct(median(valores))} | [{_pct(ic.inferior)}, {_pct(ic.superior)}] | "
            f"{negativos * 100:.0f}% | {p_celula} |"
        )
    return linhas


def render_relatorio_reguas(relatorio: RelatorioReguas) -> str:
    partes = [
        "# Estudo de régua — pilar insider: bruta vs líquida vs não-rotineira",
        "",
        f"Gerado em {datetime.now(tz=FUSO_SP).date().isoformat()} · "
        f"{relatorio.n_meses_grupo} meses-grupo no universo · AR = retorno do ativo - IBOV "
        "(fechamento ajustado) · janelas em pregões · IC 95% da mediana por bootstrap "
        "(seed fixa) · teste de sinal exato (binomial bicaudal vs 50%).",
        "",
        "**Leitura honesta (§7.5):** réguas recomputadas sobre o passado (viés de "
        "look-ahead da régua) — isto compara DIREÇÃO entre réguas, não é backtest de "
        "estratégia. Motivação: Lakonishok & Lee 2001 (vendas pouco informativas; usar "
        "líquido), Cohen, Malloy & Pomorski 2012 (rotina não informa; só oportunista), "
        "Ke, Huddart & Petroni 2003 (a venda precede a má notícia em trimestres). O "
        "proxy de rotina é adaptado ao CVM 44 agregado (sem identidade individual): "
        "mesmo grupo, mesmo mês-calendário, >= 2 anos anteriores.",
        "",
        "## Derivação dos limiares",
        "",
        "| distribuição | N | P50 | P75 | P90 | P95 |",
        "|---|---|---|---|---|---|",
        _linha_distribuicao("bruta (venda/saldo)", relatorio.dist_bruta),
        _linha_distribuicao("líquida (venda-compra/saldo)", relatorio.dist_liquida),
        _linha_distribuicao(
            "absoluta (venda em R$, todos os cargos)", relatorio.dist_reais, _reais_mi
        ),
        _linha_distribuicao("venda R$ / ADTV 21 pregões", relatorio.dist_adtv, _multiplo),
        "",
        f"Calibração documentada da régua de produção (2026-07-16): P90 "
        f"{_pct_simples(CALIBRACAO_DOCUMENTADA['p90'])} sobre "
        f"{CALIBRACAO_DOCUMENTADA['n']:.0f} meses-grupo — divergência da bruta "
        "re-derivada acima é nota, não silêncio (a calibração original sofria do "
        "subcount de linhas byte-idênticas, gap-1-2).",
        "",
    ]
    for resultado in relatorio.resultados:
        limiar = _formato_limiar(resultado.nome, resultado.limiar)
        partes.append(
            f"## Régua {resultado.nome} — {resultado.descricao} "
            f"(limiar {limiar} · "
            f"N={resultado.eventos} eventos medidos · {resultado.empresas} empresas)"
        )
        partes.append("")
        partes.extend(_tabela_car(resultado.janelas))
        if resultado.excluidos:
            partes.append("")
            partes.append(
                "Excluídos: "
                + " · ".join(f"{k}: {v}" for k, v in sorted(resultado.excluidos.items()))
            )
        partes.append("")

    partes.extend(
        [
            "## Comparativo: +1..+20 vs +1..+60 — a tabela de decisão",
            "",
            "| régua | janela | N | CAR mediano | IC95% mediana | % negativo | p sinal |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for resultado in relatorio.resultados:
        for rotulo in ("+1..+20", "+1..+60"):
            valores = resultado.janelas.get(rotulo, [])
            if not valores:
                partes.append(f"| {resultado.nome} | {rotulo} | 0 | — | — | — | — |")
                continue
            ic = bootstrap_ic_mediana(valores)
            teste = teste_sinal_binomial(valores)
            negativos = sum(1 for v in valores if v < 0) / len(valores)
            partes.append(
                f"| {resultado.nome} | {rotulo} | {len(valores)} | {_pct(median(valores))} | "
                f"[{_pct(ic.inferior)}, {_pct(ic.superior)}] | {negativos * 100:.0f}% | "
                + f"{teste.p_valor:.3f}".replace(".", ",")
                + " |"
            )
    partes.append("")

    partes.extend(
        [
            "## Rotina por ano (meses-grupo relevantes -> rotineiros)",
            "",
            "| ano | relevantes | rotineiros (filtrados pela régua c) |",
            "|---|---|---|",
        ]
    )
    for ano, (relevantes, rotineiros) in relatorio.rotina_por_ano.items():
        partes.append(f"| {ano} | {relevantes} | {rotineiros} |")
    partes.append("")
    partes.append(
        "Nota: os primeiros anos da série (2021-22) nunca são rotineiros por falta "
        "de histórico anterior — o filtro da régua (c) é conservador neles."
    )
    partes.append("")

    if relatorio.caso_referencia is not None:
        partes.extend(
            [
                f"## Caso de referência — {CASO_REFERENCIA['rotulo']}",
                "",
                "| régua | teria disparado? |",
                "|---|---|",
            ]
        )
        for nome, disparou in relatorio.caso_referencia.items():
            partes.append(f"| {nome} | {'SIM' if disparou else 'não'} |")
        partes.append("")
    return "\n".join(partes)


def main() -> int:
    engine = sa.create_engine(Settings().database_url)
    relatorio = executar_estudo_reguas(engine)
    texto = render_relatorio_reguas(relatorio)
    destino = Path("saidas")
    destino.mkdir(exist_ok=True)
    arquivo = destino / f"estudo_regua_insider_{datetime.now(tz=UTC).strftime('%Y%m%d_%H%M')}.md"
    arquivo.write_text(texto, encoding="utf-8")
    print(texto)
    print(f"[relatório gravado em {arquivo}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
