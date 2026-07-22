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
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

import sqlalchemy as sa
from sqlalchemy.orm import Session

from api import esquemas
from core.models import Company, Financial, FinancialDerived, Price

Tri = tuple[int, int]
Serie = dict[Tri, Decimal]

# Janela de um trimestre em dias (dado real: 89-91; folga p/ exercício torto),
# a mesma filosofia da _JANELA_3T_DIAS da derivação do 4T (§15.5).
_DIAS_TRI = range(80, 101)
_METODO_4T = "derivado_4t"

_SEM_LTM = "sem 4 trimestres consecutivos publicados"
_SEM_CONTA = "conta não disponível no plano de contas publicado pela empresa"
_SEM_BASE = "sem base comparável no mesmo período"
_SEM_DA = "empresa não destaca depreciação e amortização no fluxo de caixa"
_SEM_PRECO = "sem série de preço para a empresa"
_SEM_ACOES = "sem lucro dos controladores e LPA no mesmo trimestre para estimar ações"
PISO_LPA = Decimal("0.10")  # abaixo disto as 2 casas da CVM dominam o quociente
_LPA_PEQUENO = (
    "LPA do trimestre mais recente abaixo do piso de 0,10 — com 2 casas decimais "
    "da CVM a estimativa de ações poderia sair ~50% errada; n/d em vez de número errado"
)
_NAO_SE_APLICA_IF = (
    "não se aplica a instituição financeira (o caixa operacional de IF inclui "
    "captação; prática de mercado: usar P/L, P/VP, ROE e dividendos)"
)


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
    _Conta("despesas_financeiras", "3.06.02", re.compile(r"despesas financeiras", re.IGNORECASE)),
    # P3.3: alíquota efetiva do confronto guidancexrealizado (validado 2026-07-16:
    # 88 empresas casam; bancos têm outra semântica nesses códigos → guarda).
    _Conta("resultado_antes_tributos", "3.07", re.compile(r"antes dos tributos", re.IGNORECASE)),
    _Conta("impostos", "3.08", re.compile(r"imposto de renda", re.IGNORECASE)),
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

# PL de IF: o código do topo varia (Bradesco real: 2.07, não 2.03) mas o texto
# é o mesmo — fallback por ds_conta EXATO, ficando com o código MAIS CURTO
# (o topo, nunca o filho controlador/minoritário). Mercado usa P/VP e ROE
# para banco — o PL precisa resolver.
_RE_PL_TOTAL = re.compile(r"^patrim[ôo]nio l[ií]quido( consolidado)?$", re.IGNORECASE)


@dataclass(frozen=True)
class _ItemDfc:
    """Item de DFC identificado por ds_conta dentro de um prefixo.

    O cd_conta do MESMO item muda entre ITR e DFP da MESMA empresa (achado de
    2026-07-16: "Dividendos pagos" da Direcional é 6.03.02 no ITR e 6.03.03 na
    DFP) — por isso o 4T de financials_derived é PODRE para subitens (casa por
    código rubricas diferentes) e aqui o 4T sai inline: DFP - 9M, agregados
    por ds_conta dentro de cada entrega.
    """

    metrica: str
    prefixo: str
    padrao_ds: re.Pattern[str]
    excluir_ds: re.Pattern[str] | None = None


_ITENS_DFC = (
    _ItemDfc("da", "6.01.01.", re.compile(r"deprecia", re.IGNORECASE)),
    _ItemDfc(
        "capex_dfc",
        "6.02.",
        re.compile(r"imobilizado|intang", re.IGNORECASE),
        re.compile(r"arrendad|venda|aliena|receb|baixa", re.IGNORECASE),
    ),
    _ItemDfc(
        "dividendos_pagos",
        "6.03.",
        re.compile(r"dividendo|juros sobre.+capital", re.IGNORECASE),
        re.compile(r"receb|n[ãa]o controlador", re.IGNORECASE),
    ),
)


@dataclass(frozen=True)
class Indicador:
    """Um número do dossiê: valor + de onde veio (metodo) ou por que falta."""

    chave: str
    valor: Decimal | None
    unidade: str  # "R$" | "R$/ação" | "%" | "x" | "ações"
    periodo: str | None = None
    metodo: str | None = None  # None = oficial direto da CVM
    motivo_nd: str | None = None


@dataclass(frozen=True)
class Preco:
    """Último fechamento da classe mais líquida (fechamento CRU: casa com o
    número de ações de hoje; o ajustado serve a retornos, não a market cap)."""

    simbolo: str
    data: date
    fechamento: Decimal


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


def _resolver_item_dfc(cd_conta: str, ds_conta: str) -> str | None:
    for item in _ITENS_DFC:
        if (
            cd_conta.startswith(item.prefixo)
            and item.padrao_ds.search(ds_conta) is not None
            and (item.excluir_ds is None or item.excluir_ds.search(ds_conta) is None)
        ):
            return item.metrica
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


# dt_ini do exercício fiscal → {dt_fim do acumulado: valor (somado por ds)}
_Acumulados = dict[date, dict[date, Decimal]]


def _tris_de_acumulados(grupos: _Acumulados) -> Serie:
    """Tri isolado a partir de acumulados do MESMO exercício fiscal (dt_ini igual).

    O primeiro acumulado só vira tri se cobre ~1 trimestre; os seguintes viram
    diferença apenas quando o passo entre acumulados consecutivos é de ~1
    trimestre — sobre buraco (6M ausente) nada é derivado (9M - 3M NÃO é "T3").
    """
    serie: Serie = {}
    for inicio, por_fim in grupos.items():
        anterior: tuple[date, Decimal] | None = None
        for fim, valor in sorted(por_fim.items()):
            base_data, base_valor = anterior if anterior is not None else (inicio, Decimal(0))
            if (fim - base_data).days in _DIAS_TRI:
                serie[_tri_de(fim)] = valor - base_valor
            anterior = (fim, valor)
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
    # totais 6.01/6.02/6.03: código estável → ITR diferençado + 4T do derived.
    acumulados_dfc: dict[str, _Acumulados] = defaultdict(lambda: defaultdict(dict))
    # itens ds-casados (D&A/capex/dividendos): código INSTÁVEL entre ITR e DFP
    # → agrega por ds e diferença INCLUINDO a DFP (4T inline; derived é podre).
    itens_dfc: dict[str, _Acumulados] = defaultdict(lambda: defaultdict(dict))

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
        elif linha.demonstracao.startswith("DFC") and linha.dt_ini_exerc is not None:
            if linha.doc_type == "ITR":
                metrica = _resolver(_CONTAS_DFC, linha.cd_conta, linha.ds_conta)
                if metrica is not None:
                    acumulados = acumulados_dfc[metrica][linha.dt_ini_exerc]
                    acumulados[linha.dt_fim_exerc] = linha.vl_conta
            item = _resolver_item_dfc(linha.cd_conta, linha.ds_conta)
            if item is not None:
                por_fim = itens_dfc[item][linha.dt_ini_exerc]
                por_fim[linha.dt_fim_exerc] = (
                    por_fim.get(linha.dt_fim_exerc, Decimal(0)) + linha.vl_conta
                )

    for metrica, grupos in acumulados_dfc.items():
        for tri, valor in _tris_de_acumulados(grupos).items():
            series.setdefault(metrica, {})[tri] = valor
    for metrica, grupos in itens_dfc.items():
        for tri, valor in _tris_de_acumulados(grupos).items():
            series.setdefault(metrica, {})[tri] = valor

    if "pl" not in series:  # plano de contas de IF: PL fora do 2.03
        candidatos = [
            linha
            for linha in vigentes
            if linha.demonstracao == "BPP" and _RE_PL_TOTAL.match(linha.ds_conta.strip())
        ]
        if candidatos:
            topo = min(candidatos, key=lambda linha: len(linha.cd_conta)).cd_conta
            series["pl"] = {
                _tri_de(linha.dt_refer): linha.vl_conta
                for linha in candidatos
                if linha.cd_conta == topo
            }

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


def preco_mais_liquido(sessao: Session, company_id: int, *, janela_dias: int = 90) -> Preco | None:
    """Último fechamento da classe mais líquida (maior volume mediano na janela,
    desempate alfabético) — a mesma régua do estudo de evento (P1)."""
    ultima = sessao.execute(
        sa.select(sa.func.max(Price.data)).where(Price.company_id == company_id)
    ).scalar_one_or_none()
    if ultima is None:
        return None
    linhas = list(
        sessao.execute(
            sa.select(Price).where(
                Price.company_id == company_id,
                Price.data >= ultima - timedelta(days=janela_dias),
            )
        )
        .scalars()
        .all()
    )
    por_simbolo: dict[str, list[Price]] = defaultdict(list)
    for linha in linhas:
        por_simbolo[linha.simbolo].append(linha)

    def volume_mediano(simbolo: str) -> float:
        volumes = [linha.volume for linha in por_simbolo[simbolo] if linha.volume is not None]
        return float(median(volumes)) if volumes else 0.0

    escolhido = min(por_simbolo, key=lambda simbolo: (-volume_mediano(simbolo), simbolo))
    recente = max(por_simbolo[escolhido], key=lambda linha: linha.data)
    return Preco(escolhido, recente.data, recente.fechamento)


def _acoes_estimadas(series: dict[str, Serie]) -> tuple[Decimal, Tri] | None:
    """Nº de ações ≈ lucro dos controladores ÷ LPA básico do MESMO tri (aprox.
    honesta: o LPA da CVM tem 2 casas — erro da ordem de ~1% com LPA ~0,4;
    rotulado). Abaixo de PISO_LPA o arredondamento domina o quociente (0,0052
    publicado como 0,01 → ações ~48% erradas) → None em vez de número errado
    (api-2). Sem fallback a tri antigo: split mudaria a base de ações."""
    lucro = series.get("lucro_controladores", {})
    lpa = series.get("lpa_basico", {})
    comuns = [tri for tri in lucro.keys() & lpa.keys() if lpa[tri] != 0]
    if not comuns:
        return None
    tri = max(comuns)
    if abs(lpa[tri]) < PISO_LPA:
        return None
    return lucro[tri] / lpa[tri], tri


def _lpa_abaixo_do_piso(series: dict[str, Serie]) -> bool:
    lucro = series.get("lucro_controladores", {})
    lpa = series.get("lpa_basico", {})
    comuns = [tri for tri in lucro.keys() & lpa.keys() if lpa[tri] != 0]
    return bool(comuns) and abs(lpa[max(comuns)]) < PISO_LPA


def indicadores_tier2(
    series: dict[str, Serie], tier1: dict[str, Indicador], preco: Preco | None
) -> dict[str, Indicador]:
    """Indicadores derivados (Tier 2): todo valor carrega o MÉTODO da derivação.

    O que não dá para derivar honestamente fica n/d com motivo — nunca um
    número de método invisível.
    """
    indicadores: dict[str, Indicador] = {}

    def registrar(indicador: Indicador) -> None:
        indicadores[indicador.chave] = indicador

    def nd(chave: str, unidade: str, motivo: str, metodo: str | None = None) -> None:
        registrar(Indicador(chave, None, unidade, metodo=metodo, motivo_nd=motivo))

    ebit = _ltm(series.get("ebit"))
    da = _ltm(series.get("da"))
    receita = _ltm(series.get("receita"))
    lucro = _ltm(series.get("lucro_liquido"))
    lucro_ctrl = _ltm(series.get("lucro_controladores"))
    ocf = _ltm(series.get("ocf"))

    # EBITDA = EBIT + D&A do DFC (a CVM não publica EBITDA; método explícito)
    metodo_ebitda = "EBIT (3.05) + depreciação e amortização do DFC, ambos LTM"
    ebitda: tuple[Decimal, Tri] | None = None
    if ebit is not None and da is not None and ebit[1] == da[1]:
        ebitda = (ebit[0] + da[0], ebit[1])
        registrar(
            Indicador(
                "ebitda_ltm",
                ebitda[0],
                "R$",
                periodo=f"LTM {_rotulo(ebitda[1])}",
                metodo=metodo_ebitda,
            )
        )
    elif ebit is None:
        nd("ebitda_ltm", "R$", tier1["ebit_ltm"].motivo_nd or _SEM_CONTA, metodo=metodo_ebitda)
    else:
        nd("ebitda_ltm", "R$", _SEM_DA, metodo=metodo_ebitda)
    if ebitda is not None and receita is not None and ebitda[1] == receita[1] and receita[0] > 0:
        registrar(
            Indicador(
                "margem_ebitda_ltm",
                _pct(ebitda[0], receita[0]),
                "%",
                periodo=f"LTM {_rotulo(ebitda[1])}",
                metodo=metodo_ebitda,
            )
        )
    else:
        nd("margem_ebitda_ltm", "%", _SEM_DA if ebit is not None else _SEM_CONTA)

    # capex e FCF a partir do DFC (sinal invertido: saída de caixa). Prática de
    # mercado: a família FCF não se aplica a IF — banco valua por P/L, P/VP,
    # ROE e dividendos; detectamos IF pelo plano de contas (receita sem EBIT).
    plano_if = "receita" in series and "ebit" not in series
    metodo_capex = "aquisições de imobilizado e intangível no DFC (itens 6.02.x)"
    capex = _ltm(series.get("capex_dfc")) if not plano_if else None
    if plano_if:
        nd("capex_ltm", "R$", _NAO_SE_APLICA_IF)
        nd("fcf_ltm", "R$", _NAO_SE_APLICA_IF)
    else:
        if capex is not None:
            registrar(
                Indicador(
                    "capex_ltm",
                    -capex[0],
                    "R$",
                    periodo=f"LTM {_rotulo(capex[1])}",
                    metodo=metodo_capex,
                )
            )
        else:
            nd("capex_ltm", "R$", _SEM_CONTA, metodo=metodo_capex)
        if ocf is not None and capex is not None and ocf[1] == capex[1]:
            registrar(
                Indicador(
                    "fcf_ltm",
                    ocf[0] + capex[0],
                    "R$",
                    periodo=f"LTM {_rotulo(ocf[1])}",
                    metodo="caixa operacional (6.01) - capex, ambos LTM",
                )
            )
        else:
            nd("fcf_ltm", "R$", _SEM_CONTA, metodo="caixa operacional - capex")
    fcf = indicadores["fcf_ltm"]

    # dividendos pagos (regime caixa) e payout
    metodo_dividendos = "dividendos e JCP pagos no DFC (regime caixa), sem minoritários"
    dividendos = _ltm(series.get("dividendos_pagos"))
    if dividendos is not None:
        registrar(
            Indicador(
                "dividendos_ltm",
                -dividendos[0],
                "R$",
                periodo=f"LTM {_rotulo(dividendos[1])}",
                metodo=metodo_dividendos,
            )
        )
    else:
        nd("dividendos_ltm", "R$", _SEM_CONTA, metodo=metodo_dividendos)
    if dividendos is not None and lucro_ctrl is not None and lucro_ctrl[0] > 0:
        registrar(
            Indicador(
                "payout",
                _pct(-dividendos[0], lucro_ctrl[0]),
                "%",
                periodo=f"LTM {_rotulo(dividendos[1])}",
                metodo="dividendos pagos LTM / lucro dos controladores LTM (regime caixa)",
            )
        )
    else:
        nd("payout", "%", _SEM_BASE)

    # rentabilidade sobre a última posição (não é média de balanços; rotulado)
    pl = _posicao(series.get("pl"))
    ativo_total = _posicao(series.get("ativo_total"))
    if lucro is not None and pl is not None and pl[0] > 0:
        registrar(
            Indicador(
                "roe",
                _pct(lucro[0], pl[0]),
                "%",
                periodo=f"LTM {_rotulo(lucro[1])}",
                metodo="lucro líquido LTM / PL consolidado da última posição",
            )
        )
    else:
        nd("roe", "%", _SEM_BASE)
    if lucro is not None and ativo_total is not None and ativo_total[0] > 0:
        registrar(
            Indicador(
                "roa",
                _pct(lucro[0], ativo_total[0]),
                "%",
                periodo=f"LTM {_rotulo(lucro[1])}",
                metodo="lucro líquido LTM / ativo total da última posição",
            )
        )
    else:
        nd("roa", "%", _SEM_BASE)

    # alavancagem e juros
    divida_liquida = tier1["divida_liquida"].valor
    if divida_liquida is not None and ebitda is not None and ebitda[0] > 0:
        registrar(
            Indicador(
                "net_debt_ebitda",
                divida_liquida / ebitda[0],
                "x",
                periodo=f"LTM {_rotulo(ebitda[1])}",
                metodo="dívida líquida da última posição / EBITDA LTM",
            )
        )
    else:
        nd("net_debt_ebitda", "x", _SEM_BASE)
    despesas_fin = _ltm(series.get("despesas_financeiras"))
    if ebit is not None and despesas_fin is not None and despesas_fin[0] != 0:
        registrar(
            Indicador(
                "cobertura_juros",
                ebit[0] / abs(despesas_fin[0]),
                "x",
                periodo=f"LTM {_rotulo(ebit[1])}",
                metodo="EBIT LTM / despesas financeiras LTM (3.06.02)",
            )
        )
    else:
        nd("cobertura_juros", "x", _SEM_BASE)

    # ações estimadas e múltiplos de mercado
    metodo_acoes = "≈ lucro dos controladores (3.11.01) ÷ LPA básico ON do mesmo tri"
    acoes = _acoes_estimadas(series)
    motivo_acoes = _LPA_PEQUENO if _lpa_abaixo_do_piso(series) else _SEM_ACOES
    if acoes is not None:
        registrar(
            Indicador(
                "acoes_estimadas",
                acoes[0],
                "ações",
                periodo=_rotulo(acoes[1]),
                metodo=metodo_acoes,
            )
        )
        if pl is not None and acoes[0] > 0:
            registrar(
                Indicador(
                    "bvps",
                    pl[0] / acoes[0],
                    "R$/ação",
                    periodo=f"posição {_rotulo(pl[1])}",
                    metodo=f"PL / ações estimadas ({metodo_acoes})",
                )
            )
        else:
            nd("bvps", "R$/ação", _SEM_BASE)
    else:
        nd("acoes_estimadas", "ações", motivo_acoes, metodo=metodo_acoes)
        nd("bvps", "R$/ação", motivo_acoes)

    metodo_mcap = "preço da classe mais líquida vs ações estimadas"
    if preco is None or acoes is None or acoes[0] <= 0:
        motivo = _SEM_PRECO if preco is None else motivo_acoes
        for chave, unidade in (
            ("market_cap", "R$"),
            ("ev", "R$"),
            ("p_l", "x"),
            ("p_vp", "x"),
            ("p_s", "x"),
            ("ev_ebitda", "x"),
            ("dividend_yield", "%"),
        ):
            nd(chave, unidade, motivo, metodo=metodo_mcap)
        nd("fcf_yield", "%", _NAO_SE_APLICA_IF if plano_if else motivo, metodo=metodo_mcap)
        return indicadores

    quando = f"preço {preco.simbolo} {preco.data.isoformat()}"
    market_cap = preco.fechamento * acoes[0]
    registrar(Indicador("market_cap", market_cap, "R$", periodo=quando, metodo=metodo_mcap))

    def multiplo(
        chave: str, denominador: tuple[Decimal, Tri] | None, unidade: str, metodo: str
    ) -> None:
        if denominador is not None and denominador[0] > 0:
            valor = (
                _pct(denominador[0], market_cap) if unidade == "%" else market_cap / denominador[0]
            )
            registrar(Indicador(chave, valor, unidade, periodo=quando, metodo=metodo))
        else:
            nd(chave, unidade, _SEM_BASE, metodo=metodo)

    multiplo("p_l", lucro_ctrl, "x", "market cap / lucro dos controladores LTM")
    multiplo("p_vp", pl, "x", "market cap / PL consolidado da última posição")
    multiplo("p_s", receita, "x", "market cap / receita LTM")

    if divida_liquida is not None:
        ev = market_cap + divida_liquida
        registrar(
            Indicador(
                "ev",
                ev,
                "R$",
                periodo=quando,
                metodo="market cap + dívida líquida da última posição",
            )
        )
        if ebitda is not None and ebitda[0] > 0:
            registrar(
                Indicador(
                    "ev_ebitda",
                    ev / ebitda[0],
                    "x",
                    periodo=quando,
                    metodo="EV / EBITDA LTM (EBIT + D&A do DFC)",
                )
            )
        else:
            nd("ev_ebitda", "x", _SEM_DA if ebit is not None else _SEM_BASE)
    else:
        nd("ev", "R$", _SEM_BASE)
        nd("ev_ebitda", "x", _SEM_BASE)

    dividendos_valor = indicadores["dividendos_ltm"].valor
    if dividendos_valor is not None:
        registrar(
            Indicador(
                "dividend_yield",
                _pct(dividendos_valor, market_cap),
                "%",
                periodo=quando,
                metodo="dividendos e JCP pagos LTM (regime caixa) / market cap",
            )
        )
    else:
        nd("dividend_yield", "%", _SEM_BASE)
    if fcf.valor is not None:
        registrar(
            Indicador(
                "fcf_yield",
                _pct(fcf.valor, market_cap),
                "%",
                periodo=quando,
                metodo="FCF LTM (caixa operacional - capex) / market cap",
            )
        )
    else:
        nd("fcf_yield", "%", _NAO_SE_APLICA_IF if plano_if else _SEM_BASE)

    return indicadores


# ---------------------------------------------------------------------------
# montagem para a API (§16.1) — ordem de exibição e rótulos humanos
# ---------------------------------------------------------------------------

_ROTULOS: dict[str, str] = {
    "receita_ltm": "Receita (12m)",
    "receita_yoy": "Crescimento da receita (a/a)",
    "lucro_bruto_ltm": "Lucro bruto (12m)",
    "margem_bruta_ltm": "Margem bruta",
    "ebitda_ltm": "EBITDA (12m)",
    "margem_ebitda_ltm": "Margem EBITDA",
    "ebit_ltm": "EBIT (12m)",
    "margem_ebit_ltm": "Margem EBIT",
    "lucro_liquido_ltm": "Lucro líquido (12m)",
    "margem_liquida_ltm": "Margem líquida",
    "lucro_yoy": "Crescimento do lucro (a/a)",
    "lpa_ltm": "LPA (12m)",
    "ocf_ltm": "Caixa operacional (12m)",
    "capex_ltm": "Capex (12m)",
    "fcf_ltm": "Fluxo de caixa livre (12m)",
    "dividendos_ltm": "Dividendos pagos (12m)",
    "payout": "Payout",
    "pl": "Patrimônio líquido",
    "divida_bruta": "Dívida bruta",
    "divida_liquida": "Dívida líquida",
    "liquidez_corrente": "Liquidez corrente",
    "net_debt_ebitda": "Dívida líquida / EBITDA",
    "cobertura_juros": "Cobertura de juros",
    "roe": "ROE",
    "roa": "ROA",
    "market_cap": "Valor de mercado",
    "ev": "Enterprise value",
    "p_l": "P/L",
    "p_vp": "P/VP",
    "p_s": "P/Receita",
    "ev_ebitda": "EV/EBITDA",
    "dividend_yield": "Dividend yield",
    "fcf_yield": "FCF yield",
    "bvps": "Valor patrimonial por ação",
    "acoes_estimadas": "Ações em circulação (estimadas)",
}
# ordem de exibição da tabela (resultado → caixa → balanço → mercado)
_ORDEM = tuple(_ROTULOS)

_SERIES_UI = (
    ("receita", "Receita", "R$"),
    ("lucro_liquido", "Lucro líquido", "R$"),
    ("margem_liquida", "Margem líquida", "%"),
    ("ocf", "Caixa operacional", "R$"),
)
_TRIS_NA_SERIE = 12

NOTA_NUMEROS = (
    "Números oficiais dos ITR/DFP da CVM (consolidado, última reapresentação); "
    "4º tri derivado de DFP - 9M. Indicadores com método marcado são derivações "
    "da Binah — em especial, o EBITDA aqui é o contábil (EBIT + D&A do fluxo de "
    "caixa): o 'ajustado' que a empresa divulga pode diferir (ex.: IFRS-16). "
    "Valores de mercado usam ações estimadas por lucro÷LPA (aprox.)."
)


def montar_numeros(sessao: Session, company: Company) -> esquemas.NumerosResposta:
    """Resposta completa do endpoint de números: indicadores + séries p/ gráfico."""
    series = coletar_series(sessao, company.id)
    preco = preco_mais_liquido(sessao, company.id)
    indicadores = indicadores_tier1(series)
    indicadores.update(indicadores_tier2(series, indicadores, preco))

    lista = [
        esquemas.IndicadorNumero(
            chave=chave,
            rotulo=_ROTULOS[chave],
            valor=float(ind.valor) if ind.valor is not None else None,
            unidade=ind.unidade,
            periodo=ind.periodo,
            metodo=ind.metodo,
            motivo_nd=ind.motivo_nd,
        )
        for chave in _ORDEM
        if (ind := indicadores.get(chave)) is not None
    ]

    series_ui: list[esquemas.SerieNumeros] = []
    margem: Serie = {}
    receita = series.get("receita", {})
    lucro = series.get("lucro_liquido", {})
    for tri in receita.keys() & lucro.keys():
        if receita[tri] > 0:
            margem[tri] = _pct(lucro[tri], receita[tri])
    completas = {**series, "margem_liquida": margem}
    for metrica, rotulo, unidade in _SERIES_UI:
        pontos = completas.get(metrica, {})
        if not pontos:
            continue
        ultimos = sorted(pontos)[-_TRIS_NA_SERIE:]
        series_ui.append(
            esquemas.SerieNumeros(
                metrica=metrica,
                rotulo=rotulo,
                unidade=unidade,
                pontos=[
                    esquemas.PontoNumero(periodo=_rotulo(tri), valor=float(pontos[tri]))
                    for tri in ultimos
                ],
            )
        )

    return esquemas.NumerosResposta(indicadores=lista, series=series_ui, nota=NOTA_NUMEROS)
