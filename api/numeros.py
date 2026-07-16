"""Read-model dos números fundamentais (P3.1) — Tier 1 oficial da CVM.

Tudo determinístico sobre `financials`/`financials_derived` (§14: LLM nunca faz
trabalho que código faz melhor). Regras nascidas da validação com dado real
(2026-07-16, as 95 empresas com consolidado no banco):

- cd_conta sozinho NÃO identifica conta entre planos de contas: 3.05 é EBIT em
  88 empresas, mas "Resultado Antes dos Tributos" nos bancos → toda conta tem
  guarda de ds_conta; sem casamento o indicador fica n/d ROTULADO, nunca um
  número errado publicado como certo;
- o LPA mora no FILHO com ds_conta='ON' (o código do filho varia; o pai 3.99.01
  vale zero na maioria) — fallback para o pai só quando ele é não-zero;
- a DRE do ITR traz tri isolado (dt_fim - dt_ini de ~90 dias) e acumulado na
  MESMA conta → só a janela _DIAS_TRI entra na série;
- o DFC só existe acumulado → tri = diferença de acumulados CONSECUTIVOS
  (passo de ~90 dias; sobre buraco não se deriva); o 4T (DRE e DFC) vem pronto
  de financials_derived (§15.5), nunca recalculado aqui;
- reapresentações convivem (§12.3): a leitura usa a MAIOR versão por entrega.

Helpers de aritmética de trimestre espelham api/dossie.py (_recua_tris) — locais
para o read-model de números não depender da cadeia de imports do dossiê.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Financial, FinancialDerived

Tri = tuple[int, int]
Serie = dict[Tri, Decimal]

# Janela de um trimestre em dias (dado real: 89-91; folga p/ exercício torto),
# a mesma filosofia da _JANELA_3T_DIAS da derivação do 4T (§15.5).
_DIAS_TRI = range(80, 101)
_METODO_4T = "derivado_4t"

_SEM_LTM = "sem 4 trimestres consecutivos publicados"
_SEM_CONTA = "conta não disponível no plano de contas publicado pela empresa"
_SEM_BASE = "sem base comparável no mesmo período"


@dataclass(frozen=True)
class _Conta:
    """Uma conta do template padrão: código exato + guarda de ds_conta."""

    metrica: str
    cd_conta: str
    padrao_ds: re.Pattern[str] | None  # None = semântica estável entre templates


# DRE — fluxo trimestral. 3.01/3.11 têm semântica estável entre os templates de
# indústria e de banco (validado na Etapa 4, METRICAS_SEMANTICAS); as demais
# exigem o ds_conta do template de indústria.
_CONTAS_DRE = (
    _Conta("receita", "3.01", None),
    _Conta("lucro_bruto", "3.03", re.compile(r"resultado bruto", re.IGNORECASE)),
    _Conta("ebit", "3.05", re.compile(r"antes do resultado financeiro", re.IGNORECASE)),
    _Conta("lucro_liquido", "3.11", re.compile(r"lucro|preju", re.IGNORECASE)),
    _Conta("lucro_controladores", "3.11.01", re.compile(r"controladora", re.IGNORECASE)),
)

# BP — posição (estoque, sem dt_ini_exerc).
_CONTAS_BP = (
    _Conta("ativo_total", "1", None),
    _Conta("ativo_circulante", "1.01", re.compile(r"circulante", re.IGNORECASE)),
    _Conta("caixa", "1.01.01", re.compile(r"caixa|disponib", re.IGNORECASE)),
    _Conta("aplicacoes", "1.01.02", re.compile(r"aplica", re.IGNORECASE)),
    _Conta("passivo_circulante", "2.01", re.compile(r"circulante", re.IGNORECASE)),
    _Conta("divida_cp", "2.01.04", re.compile(r"empr[eé]stimos", re.IGNORECASE)),
    _Conta("divida_lp", "2.02.01", re.compile(r"empr[eé]stimos", re.IGNORECASE)),
    _Conta("pl", "2.03", re.compile(r"patrim", re.IGNORECASE)),
)

# DFC — acumulado no ano fiscal (métodos direto e indireto têm os mesmos totais).
_CONTAS_DFC = (
    _Conta("ocf", "6.01", re.compile(r"caixa", re.IGNORECASE)),
    _Conta("caixa_investimento", "6.02", re.compile(r"caixa", re.IGNORECASE)),
    _Conta("caixa_financiamento", "6.03", re.compile(r"caixa", re.IGNORECASE)),
)

# LPA: o valor está no filho ds_conta='ON' de 3.99.01/3.99.02 (código varia).
_PAIS_LPA = (("lpa_basico", "3.99.01"), ("lpa_diluido", "3.99.02"))


@dataclass(frozen=True)
class Indicador:
    """Um número do dossiê: valor + de onde veio (metodo) ou por que falta."""

    chave: str
    valor: Decimal | None
    unidade: str  # "R$" | "R$/ação" | "%" | "x"
    periodo: str | None = None
    metodo: str | None = None  # None = oficial direto da CVM
    motivo_nd: str | None = None


def _tri_de(dia: date) -> Tri:
    return (dia.year, (dia.month - 1) // 3 + 1)


def _recua(tri: Tri, n: int) -> Tri:
    ordinal = tri[0] * 4 + (tri[1] - 1) - n
    return (ordinal // 4, ordinal % 4 + 1)


def _rotulo(tri: Tri) -> str:
    return f"{tri[0]}T{tri[1]}"


def _casa(conta: _Conta, cd_conta: str, ds_conta: str) -> bool:
    return conta.cd_conta == cd_conta and (
        conta.padrao_ds is None or conta.padrao_ds.search(ds_conta) is not None
    )


def _resolver(contas: tuple[_Conta, ...], cd_conta: str, ds_conta: str) -> str | None:
    for conta in contas:
        if _casa(conta, cd_conta, ds_conta):
            return conta.metrica
    return None


def _resolver_lpa(cd_conta: str, ds_conta: str) -> str | None:
    for metrica, pai in _PAIS_LPA:
        if cd_conta.startswith(f"{pai}.") and ds_conta.strip().upper() == "ON":
            return metrica
    return None


def _ultima_versao(linhas: list[Financial]) -> list[Financial]:
    """Reapresentações convivem no banco (§12.3); a leitura usa a maior versão."""
    versao_max: dict[tuple[str, date], int] = {}
    for linha in linhas:
        chave = (linha.doc_type, linha.dt_refer)
        versao_max[chave] = max(versao_max.get(chave, 0), linha.versao)
    return [
        linha for linha in linhas if linha.versao == versao_max[(linha.doc_type, linha.dt_refer)]
    ]


def _tris_de_acumulados(grupos: dict[date, list[Financial]]) -> Serie:
    """Tri isolado a partir de acumulados do MESMO exercício fiscal (dt_ini igual).

    O primeiro acumulado só vira tri se cobre ~1 trimestre; os seguintes viram
    diferença apenas quando o passo entre acumulados consecutivos é de ~1
    trimestre — sobre buraco (6M ausente) nada é derivado (9M - 3M NÃO é "T3").
    """
    serie: Serie = {}
    for inicio, grupo in grupos.items():
        grupo.sort(key=lambda linha: linha.dt_fim_exerc)
        anterior: Financial | None = None
        for linha in grupo:
            base_data = anterior.dt_fim_exerc if anterior is not None else inicio
            base_valor = anterior.vl_conta if anterior is not None else Decimal(0)
            passo = (linha.dt_fim_exerc - base_data).days
            if passo in _DIAS_TRI:
                serie[_tri_de(linha.dt_fim_exerc)] = linha.vl_conta - base_valor
            anterior = linha
    return serie


def coletar_series(sessao: Session, company_id: int) -> dict[str, Serie]:
    """Séries trimestrais consolidadas por métrica, resolvidas do plano de contas."""
    linhas = list(
        sessao.execute(
            sa.select(Financial).where(
                Financial.company_id == company_id, Financial.consolidado.is_(True)
            )
        )
        .scalars()
        .all()
    )
    vigentes = _ultima_versao(linhas)
    series: dict[str, Serie] = {}
    acumulados_dfc: dict[str, dict[date, list[Financial]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for linha in vigentes:
        if linha.demonstracao == "DRE" and linha.doc_type == "ITR":
            if linha.dt_ini_exerc is None:
                continue
            if (linha.dt_fim_exerc - linha.dt_ini_exerc).days not in _DIAS_TRI:
                continue  # acumulado do ITR — só o tri isolado entra na série
            metrica = _resolver(_CONTAS_DRE, linha.cd_conta, linha.ds_conta) or _resolver_lpa(
                linha.cd_conta, linha.ds_conta
            )
            if metrica is not None:
                series.setdefault(metrica, {})[_tri_de(linha.dt_fim_exerc)] = linha.vl_conta
        elif linha.demonstracao in ("BPA", "BPP"):
            metrica = _resolver(_CONTAS_BP, linha.cd_conta, linha.ds_conta)
            if metrica is not None:
                series.setdefault(metrica, {})[_tri_de(linha.dt_refer)] = linha.vl_conta
        elif linha.demonstracao.startswith("DFC") and linha.doc_type == "ITR":
            metrica = _resolver(_CONTAS_DFC, linha.cd_conta, linha.ds_conta)
            if metrica is not None and linha.dt_ini_exerc is not None:
                acumulados_dfc[metrica][linha.dt_ini_exerc].append(linha)

    for metrica, grupos in acumulados_dfc.items():
        for tri, valor in _tris_de_acumulados(grupos).items():
            series.setdefault(metrica, {})[tri] = valor

    derivadas = sessao.execute(
        sa.select(FinancialDerived)
        .where(
            FinancialDerived.company_id == company_id,
            FinancialDerived.consolidado.is_(True),
            FinancialDerived.metodo == _METODO_4T,
        )
        .order_by(FinancialDerived.demonstracao, FinancialDerived.cd_conta)
    ).scalars()
    for derivada in derivadas:
        if derivada.demonstracao == "DRE":
            metrica = _resolver(_CONTAS_DRE, derivada.cd_conta, derivada.ds_conta) or _resolver_lpa(
                derivada.cd_conta, derivada.ds_conta
            )
        elif derivada.demonstracao.startswith("DFC"):
            metrica = _resolver(_CONTAS_DFC, derivada.cd_conta, derivada.ds_conta)
        else:
            metrica = None
        if metrica is not None:
            ano_txt, tri_txt = derivada.periodo.split("T")
            series.setdefault(metrica, {})[(int(ano_txt), int(tri_txt))] = derivada.valor

    return series


def _ltm(serie: Serie | None) -> tuple[Decimal, Tri] | None:
    """Soma dos 4 tris mais recentes CONSECUTIVOS; com buraco não há LTM."""
    if not serie:
        return None
    fim = max(serie)
    janela = [_recua(fim, n) for n in range(4)]
    if not all(tri in serie for tri in janela):
        return None
    return sum((serie[tri] for tri in janela), Decimal(0)), fim


def _posicao(serie: Serie | None) -> tuple[Decimal, Tri] | None:
    if not serie:
        return None
    fim = max(serie)
    return serie[fim], fim


def _pct(numerador: Decimal, denominador: Decimal) -> Decimal:
    return 100 * numerador / denominador


def indicadores_tier1(series: dict[str, Serie]) -> dict[str, Indicador]:
    """Indicadores Tier 1 (oficiais diretos + composições aritméticas rotuladas)."""
    indicadores: dict[str, Indicador] = {}

    def registrar(indicador: Indicador) -> None:
        indicadores[indicador.chave] = indicador

    def nd(chave: str, unidade: str, motivo: str, metodo: str | None = None) -> None:
        registrar(Indicador(chave, None, unidade, metodo=metodo, motivo_nd=motivo))

    ltms: dict[str, tuple[Decimal, Tri]] = {}
    for metrica in ("receita", "lucro_bruto", "ebit", "lucro_liquido", "ocf"):
        resultado = _ltm(series.get(metrica))
        if resultado is not None:
            ltms[metrica] = resultado

    # fluxos LTM oficiais
    for metrica, chave in (
        ("receita", "receita_ltm"),
        ("lucro_bruto", "lucro_bruto_ltm"),
        ("ebit", "ebit_ltm"),
        ("lucro_liquido", "lucro_liquido_ltm"),
        ("ocf", "ocf_ltm"),
    ):
        if metrica in ltms:
            valor, fim = ltms[metrica]
            registrar(Indicador(chave, valor, "R$", periodo=f"LTM {_rotulo(fim)}"))
        elif metrica in series:
            nd(chave, "R$", _SEM_LTM)
        else:
            nd(chave, "R$", _SEM_CONTA)

    # YoY do tri mais recente contra o mesmo tri do ano anterior
    for metrica, chave in (("receita", "receita_yoy"), ("lucro_liquido", "lucro_yoy")):
        serie = series.get(metrica)
        if serie:
            atual = max(serie)
            base = (atual[0] - 1, atual[1])
            if base in serie and serie[base] > 0:
                registrar(
                    Indicador(
                        chave,
                        _pct(serie[atual] - serie[base], serie[base]),
                        "%",
                        periodo=f"{_rotulo(atual)} vs {_rotulo(base)}",
                    )
                )
            else:
                nd(chave, "%", _SEM_BASE)
        else:
            nd(chave, "%", _SEM_CONTA)

    # margens LTM — só quando numerador e receita fecham no MESMO tri
    receita_ltm = ltms.get("receita")
    for metrica, chave in (
        ("lucro_bruto", "margem_bruta_ltm"),
        ("ebit", "margem_ebit_ltm"),
        ("lucro_liquido", "margem_liquida_ltm"),
    ):
        numerador = ltms.get(metrica)
        if (
            numerador is not None
            and receita_ltm is not None
            and numerador[1] == receita_ltm[1]
            and receita_ltm[0] > 0
        ):
            registrar(
                Indicador(
                    chave,
                    _pct(numerador[0], receita_ltm[0]),
                    "%",
                    periodo=f"LTM {_rotulo(numerador[1])}",
                )
            )
        elif metrica not in series:
            nd(chave, "%", _SEM_CONTA)
        else:
            nd(chave, "%", _SEM_BASE)

    # LPA LTM: soma dos 4 tris (aproximação — a média ponderada de ações varia
    # entre períodos; rotulado como derivado)
    lpa = _ltm(series.get("lpa_basico"))
    if lpa is not None:
        registrar(
            Indicador(
                "lpa_ltm",
                lpa[0],
                "R$/ação",
                periodo=f"LTM {_rotulo(lpa[1])}",
                metodo="soma dos 4 tris de Lucro Básico por Ação (ON)",
            )
        )
    else:
        nd("lpa_ltm", "R$/ação", _SEM_LTM if "lpa_basico" in series else _SEM_CONTA)

    # posições de balanço
    pl = _posicao(series.get("pl"))
    if pl is not None:
        registrar(Indicador("pl", pl[0], "R$", periodo=f"posição {_rotulo(pl[1])}"))
    else:
        nd("pl", "R$", _SEM_CONTA)

    divida_cp = _posicao(series.get("divida_cp"))
    divida_lp = _posicao(series.get("divida_lp"))
    caixa = _posicao(series.get("caixa"))
    if divida_cp is not None and divida_lp is not None and divida_cp[1] == divida_lp[1]:
        bruta = divida_cp[0] + divida_lp[0]
        tri_bp = divida_cp[1]
        registrar(
            Indicador(
                "divida_bruta",
                bruta,
                "R$",
                periodo=f"posição {_rotulo(tri_bp)}",
                metodo="empréstimos e financiamentos CP (2.01.04) + LP (2.02.01)",
            )
        )
        if caixa is not None and caixa[1] == tri_bp:
            aplicacoes = series.get("aplicacoes", {}).get(tri_bp, Decimal(0))
            registrar(
                Indicador(
                    "divida_liquida",
                    bruta - caixa[0] - aplicacoes,
                    "R$",
                    periodo=f"posição {_rotulo(tri_bp)}",
                    metodo="dívida bruta - caixa (1.01.01) - aplicações (1.01.02)",
                )
            )
        else:
            nd("divida_liquida", "R$", _SEM_BASE, metodo="dívida bruta - caixa - aplicações")
    else:
        nd("divida_bruta", "R$", _SEM_CONTA)
        nd("divida_liquida", "R$", _SEM_CONTA)

    ativo_circ = _posicao(series.get("ativo_circulante"))
    passivo_circ = _posicao(series.get("passivo_circulante"))
    if (
        ativo_circ is not None
        and passivo_circ is not None
        and ativo_circ[1] == passivo_circ[1]
        and passivo_circ[0] > 0
    ):
        registrar(
            Indicador(
                "liquidez_corrente",
                ativo_circ[0] / passivo_circ[0],
                "x",
                periodo=f"posição {_rotulo(ativo_circ[1])}",
                metodo="ativo circulante (1.01) / passivo circulante (2.01)",
            )
        )
    else:
        nd("liquidez_corrente", "x", _SEM_CONTA)

    return indicadores
