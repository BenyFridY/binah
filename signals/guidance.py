"""Confronto guidance x realizado (P3.3b) — 100% determinístico (§14).

Funções PURAS sobre o alvo estruturado (promise_targets, passada 1) e as
séries trimestrais do read-model de números (api/numeros.coletar_series):
o LLM estruturou o que foi DITO; aqui só há aritmética e regra explícita.

Decisões nascidas do dado real (2026-07-16, validação com as 5 empresas):
- alíquota efetiva usa 3.07/3.08 com guarda de ds_conta (3 variantes de plano
  de contas no universo) e NÃO publica número sobre base não-positiva —
  a Iguatemi 2022 real daria "109,8%" sobre prejuízo antes dos tributos;
- período fechado sem demonstração publicada fica `no_prazo` durante a janela
  legal de publicação (ITR 45 dias, DFP 3 meses → folga de 100 dias) — só
  depois vira `venceu_sem_dado`;
- statuses além do plano (registrado): `nao_confrontavel` com motivo — dobrar
  não-mapeável/US$/sem-prazo em `venceu_sem_dado` esconderia o porquê.

Divergência entre as passadas do LLM NÃO é confrontada (leitura instável não
vira número publicado). Tolerância de alvo pontual: ±10% relativos, rotulada.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

__all__ = [
    "JANELA_PUBLICACAO_DIAS",
    "TOLERANCIA_ALVO_REL",
    "VERSAO_CONFRONTO",
    "Alvo",
    "Confronto",
    "confrontar",
    "fim_do_periodo",
    "formatar_alvo",
    "tris_do_periodo",
]

Tri = tuple[int, int]
Serie = dict[Tri, Decimal]

VERSAO_CONFRONTO = "confronto-v1"
TOLERANCIA_ALVO_REL = Decimal("0.10")  # "em torno de X" → ±10% relativos, rotulado
JANELA_PUBLICACAO_DIAS = 100  # prazo legal: ITR 45 dias, DFP 3 meses — folga p/ ambos
# §14: num valor ABSOLUTO (capex em R$/US$), realizado que destoa do alvo por
# mais que este fator é implausível para um miss de guidance — é quase certo erro
# de unidade/moeda (a fala da VALE veio "R$ 5,9 bi" para um capex dado em US$) e o
# código marca nao_confrontavel para revisão, em vez de cravar "estourada".
FATOR_MAGNITUDE_IMPLAUSIVEL = Decimal(3)
_UNIDADES_ABSOLUTAS = frozenset({"brl_milhoes", "usd_milhoes"})

_MILHAO = Decimal(1_000_000)
_Q_PCT = Decimal("0.01")
_Q_MILHOES = Decimal("0.1")
_Q_X = Decimal("0.01")

_FIM_DO_TRI = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}


@dataclass(frozen=True)
class Alvo:
    """Alvo estruturado (payload validado do promise_targets, em Decimal)."""

    conta: str
    direcao: str | None
    valor_alvo: Decimal | None
    valor_min: Decimal | None
    valor_max: Decimal | None
    unidade: str | None
    periodo_alvo: str | None

    @classmethod
    def do_payload(cls, payload: dict[str, Any]) -> Alvo:
        def numero(chave: str) -> Decimal | None:
            bruto = payload.get(chave)
            return None if bruto is None else Decimal(str(bruto))

        return cls(
            conta=payload["conta_mapeavel"],
            direcao=payload.get("direcao"),
            valor_alvo=numero("valor_alvo"),
            valor_min=numero("valor_min"),
            valor_max=numero("valor_max"),
            unidade=payload.get("unidade"),
            periodo_alvo=payload.get("periodo_alvo"),
        )


@dataclass(frozen=True)
class Confronto:
    """Veredito determinístico: prometido x entregue, com método ou motivo."""

    status: str  # cumprida | estourada | no_prazo | venceu_sem_dado | nao_confrontavel
    realizado: Decimal | None  # na unidade do alvo (pct, R$ milhões, x)
    unidade: str | None
    periodo: str | None
    metodo: str | None  # como o realizado foi computado — sempre rotulado
    motivo: str | None  # por que não há veredito/número


def tris_do_periodo(periodo: str) -> list[Tri]:
    """ "2025" → 4 tris; "2025T4" → 1; "2025S2" → T3+T4. Formato já validado na borda."""
    ano = int(periodo[:4])
    if len(periodo) == 4:
        return [(ano, t) for t in (1, 2, 3, 4)]
    numero = int(periodo[5])
    if periodo[4] == "T":
        return [(ano, numero)]
    return [(ano, 1), (ano, 2)] if numero == 1 else [(ano, 3), (ano, 4)]


def fim_do_periodo(periodo: str) -> date:
    ultimo = tris_do_periodo(periodo)[-1]
    mes, dia = _FIM_DO_TRI[ultimo[1]]
    return date(ultimo[0], mes, dia)


def _recua(tri: Tri, n: int) -> Tri:
    ordinal = tri[0] * 4 + (tri[1] - 1) - n
    return (ordinal // 4, ordinal % 4 + 1)


def _soma(serie: Serie, tris: list[Tri]) -> Decimal | None:
    """Soma só quando TODOS os trimestres estão publicados — nunca anualizar."""
    if any(tri not in serie for tri in tris):
        return None
    return sum((serie[tri] for tri in tris), Decimal(0))


_SEM_TRIMESTRES = "sem todos os trimestres do período publicados nas contas necessárias"
_SEM_BASE_ANTERIOR = "sem a base do mesmo período anterior para calcular o crescimento"
_SEM_DA = "empresa não destaca depreciação e amortização no fluxo de caixa (EBITDA n/d)"
_BASE_TRIBUTOS = (
    "resultado antes dos tributos não-positivo no período — alíquota efetiva não tem sentido"
)
_EBITDA_NAO_POSITIVO = "EBITDA não-positivo no período — alavancagem não tem sentido"
_LUCRO_NAO_POSITIVO = "lucro dos controladores não-positivo no período — payout não tem sentido"
_PL_NAO_POSITIVO = "patrimônio líquido não-positivo no fim do período — razão não tem sentido"

_Realizado = tuple[Decimal | None, str | None, str | None]  # (valor, metodo, motivo)


def _margem(series: dict[str, Serie], tris: list[Tri], numerador: str, rotulo: str) -> _Realizado:
    receita = _soma(series.get("receita", {}), tris)
    valor = _soma(series.get(numerador, {}), tris)
    if receita is None or valor is None:
        return None, None, _SEM_TRIMESTRES
    if receita == 0:
        return None, None, "receita zero no período"
    return (valor / receita * 100).quantize(_Q_PCT), f"{rotulo} / receita CVM do período", None


def _divida_liquida(series: dict[str, Serie], fim: Tri) -> Decimal | None:
    """Dívida líquida na posição do fim do período; None sem as contas de dívida."""
    posicoes = [series.get("divida_cp", {}), series.get("divida_lp", {})]
    if any(fim not in posicao for posicao in posicoes):
        return None
    caixa = series.get("caixa", {}).get(fim, Decimal(0))
    aplicacoes = series.get("aplicacoes", {}).get(fim, Decimal(0))
    return posicoes[0][fim] + posicoes[1][fim] - caixa - aplicacoes


def _realizado(
    conta: str, tris: list[Tri], series: dict[str, Serie], unidade: str | None = None
) -> _Realizado:
    if conta == "crescimento_receita":
        atual = _soma(series.get("receita", {}), tris)
        base = _soma(series.get("receita", {}), [_recua(tri, 4) for tri in tris])
        if atual is None:
            return None, None, _SEM_TRIMESTRES
        if base is None or base <= 0:
            return None, None, _SEM_BASE_ANTERIOR
        valor = ((atual / base - 1) * 100).quantize(_Q_PCT)
        return valor, "receita CVM do período vs mesmo período do ano anterior", None
    if conta == "margem_bruta":
        return _margem(series, tris, "lucro_bruto", "resultado bruto")
    if conta == "margem_liquida":
        return _margem(series, tris, "lucro_liquido", "lucro líquido consolidado")
    if conta == "capex":
        total = _soma(series.get("capex_dfc", {}), tris)
        if total is None:
            return None, None, _SEM_TRIMESTRES
        # a série vem do DFC com sinal de caixa (saída = negativo); capex se
        # promete como desembolso positivo — mesma inversão do tier 2 (P3.1)
        valor = (-total / _MILHAO).quantize(_Q_MILHOES)
        return valor, "aquisições de imobilizado e intangível do DFC no período", None
    if conta == "aliquota_efetiva":
        base = _soma(series.get("resultado_antes_tributos", {}), tris)
        imposto = _soma(series.get("impostos", {}), tris)
        if base is None or imposto is None:
            return None, None, _SEM_TRIMESTRES
        if base <= 0:
            return None, None, _BASE_TRIBUTOS
        valor = (-imposto / base * 100).quantize(_Q_PCT)
        return valor, "IR+CSLL (3.08) / resultado antes dos tributos (3.07) do período", None
    if conta == "margem_ebitda":
        receita = _soma(series.get("receita", {}), tris)
        ebit = _soma(series.get("ebit", {}), tris)
        if receita is None or ebit is None:
            return None, None, _SEM_TRIMESTRES
        da = _soma(series.get("da", {}), tris)
        if da is None:
            return None, None, _SEM_DA
        if receita == 0:
            return None, None, "receita zero no período"
        valor = ((ebit + da) / receita * 100).quantize(_Q_PCT)
        return valor, "EBITDA (EBIT + D&A do DFC) / receita CVM do período", None
    if conta == "payout":
        # dividendos_pagos vem do DFC com sinal de caixa (saída = negativo) —
        # mesma inversão do capex; lucro dos CONTROLADORES, como o tier 2 (P3.1)
        dividendos = _soma(series.get("dividendos_pagos", {}), tris)
        lucro = _soma(series.get("lucro_controladores", {}), tris)
        if dividendos is None or lucro is None:
            return None, None, _SEM_TRIMESTRES
        if lucro <= 0:
            return None, None, _LUCRO_NAO_POSITIVO
        valor = (-dividendos / lucro * 100).quantize(_Q_PCT)
        return (
            valor,
            "dividendos e JCP pagos no DFC (regime caixa) / lucro dos controladores do período",
            None,
        )
    if conta == "alavancagem":
        fim = tris[-1]
        ltm = [_recua(fim, n) for n in range(3, -1, -1)]
        divida_liquida = _divida_liquida(series, fim)
        if divida_liquida is None:
            return None, None, _SEM_TRIMESTRES
        ebit = _soma(series.get("ebit", {}), ltm)
        if ebit is None:
            return None, None, _SEM_TRIMESTRES
        da = _soma(series.get("da", {}), ltm)
        if da is None:
            return None, None, _SEM_DA
        ebitda = ebit + da
        if ebitda <= 0:
            return None, None, _EBITDA_NAO_POSITIVO
        valor = (divida_liquida / ebitda).quantize(_Q_X)
        return valor, "dívida líquida no fim do período / EBITDA (EBIT + D&A do DFC) LTM", None
    if conta == "divida_liquida_pl":
        fim = tris[-1]
        divida_liquida = _divida_liquida(series, fim)
        pl = series.get("pl", {}).get(fim)
        if divida_liquida is None or pl is None:
            return None, None, _SEM_TRIMESTRES
        if pl <= 0:
            return None, None, _PL_NAO_POSITIVO
        razao = divida_liquida / pl
        metodo = "dívida líquida / patrimônio líquido, posições do fim do período"
        if unidade == "pct":
            return (razao * 100).quantize(_Q_PCT), metodo, None
        return razao.quantize(_Q_X), metodo, None
    return None, None, f"conta {conta!r} sem regra de confronto"


def _dentro(alvo: Alvo, valor: Decimal) -> bool:
    if alvo.direcao == "minimo":
        assert alvo.valor_min is not None
        return valor >= alvo.valor_min
    if alvo.direcao == "maximo":
        assert alvo.valor_max is not None
        return valor <= alvo.valor_max
    if alvo.direcao == "faixa":
        assert alvo.valor_min is not None and alvo.valor_max is not None
        return alvo.valor_min <= valor <= alvo.valor_max
    assert alvo.valor_alvo is not None
    return abs(valor - alvo.valor_alvo) <= TOLERANCIA_ALVO_REL * abs(alvo.valor_alvo)


def _numero_humano(valor: Decimal) -> str:
    texto = f"{valor:f}"
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto.replace(".", ",")


def _valor_humano(valor: Decimal, unidade: str | None) -> str:
    numero = _numero_humano(valor)
    formatos = {
        "pct": f"{numero}%",
        "brl_milhoes": f"R$ {numero} mi",
        "usd_milhoes": f"US$ {numero} mi",
        "x": f"{numero}x",
        "dias": f"{numero} dias",
    }
    return formatos.get(unidade or "", numero)


def formatar_alvo(alvo: Alvo) -> str:
    """O prometido em uma linha humana ("entre 33% e 34% em 2025")."""
    if alvo.direcao == "faixa":
        assert alvo.valor_min is not None and alvo.valor_max is not None
        corpo = (
            f"entre {_valor_humano(alvo.valor_min, alvo.unidade)} "
            f"e {_valor_humano(alvo.valor_max, alvo.unidade)}"
        )
    elif alvo.direcao == "minimo":
        assert alvo.valor_min is not None
        corpo = f"no mínimo {_valor_humano(alvo.valor_min, alvo.unidade)}"
    elif alvo.direcao == "maximo":
        assert alvo.valor_max is not None
        corpo = f"no máximo {_valor_humano(alvo.valor_max, alvo.unidade)}"
    else:
        assert alvo.valor_alvo is not None
        corpo = f"em torno de {_valor_humano(alvo.valor_alvo, alvo.unidade)}"
    if alvo.periodo_alvo is not None:
        corpo += f" em {alvo.periodo_alvo}"
    return corpo


def _nao_confrontavel(alvo: Alvo, motivo: str) -> Confronto:
    return Confronto("nao_confrontavel", None, alvo.unidade, alvo.periodo_alvo, None, motivo)


def _magnitude_alvo(alvo: Alvo) -> Decimal | None:
    """Uma magnitude positiva de referência do alvo (alvo pontual, ou um dos limites)."""
    for valor in (alvo.valor_alvo, alvo.valor_min, alvo.valor_max):
        if valor is not None:
            return abs(valor)
    return None


def _descasamento_de_escala(alvo: Alvo, valor: Decimal) -> Confronto | None:
    """Guarda de moeda/escala: só para valores absolutos; None se está tudo bem.

    Vale apenas para alvo PONTUAL/faixa, onde o realizado deveria ficar perto do
    número e "3x fora" cheira a erro de unidade (caso VALE). Num PISO/TETO
    (minimo/maximo) ficar longe do limite é o próprio sinal — beat ou estouro
    real —, então a guarda NÃO se aplica (senão engoliria o miss/beat).
    """
    if alvo.direcao in ("minimo", "maximo"):
        return None
    if alvo.unidade not in _UNIDADES_ABSOLUTAS:
        return None
    magnitude = _magnitude_alvo(alvo)
    if magnitude is None or magnitude == 0 or valor == 0:
        return None
    razao = max(abs(valor) / magnitude, magnitude / abs(valor))
    if razao < FATOR_MAGNITUDE_IMPLAUSIVEL:
        return None
    return _nao_confrontavel(
        alvo,
        f"realizado ({valor}) destoa do alvo (~{magnitude}) por ~{razao.quantize(Decimal('0.1'))}x "
        "— implausível para um valor absoluto; suspeita de erro de unidade/moeda "
        "(o alvo pode estar em outra moeda) — requer revisão",
    )


def confrontar(
    alvo: Alvo, series: dict[str, Serie], hoje: date, divergente: bool = False
) -> Confronto:
    if divergente:
        return _nao_confrontavel(
            alvo, "as duas passadas do LLM divergiram — aguarda revisão humana"
        )
    if alvo.conta == "nao_mapeavel":
        return _nao_confrontavel(alvo, "promessa não mapeável a conta CVM com segurança")
    if alvo.unidade == "usd_milhoes":
        return _nao_confrontavel(
            alvo, "alvo em dólar; as demonstrações CVM são em reais — sem conversão no v0"
        )
    if alvo.periodo_alvo is None:
        return _nao_confrontavel(alvo, "sem período-alvo verificável (fala sem prazo)")
    fim = fim_do_periodo(alvo.periodo_alvo)
    if fim >= hoje:
        return Confronto("no_prazo", None, alvo.unidade, alvo.periodo_alvo, None, None)
    valor, metodo, motivo = _realizado(
        alvo.conta, tris_do_periodo(alvo.periodo_alvo), series, alvo.unidade
    )
    if valor is None:
        if (hoje - fim).days <= JANELA_PUBLICACAO_DIAS:
            return Confronto(
                "no_prazo",
                None,
                alvo.unidade,
                alvo.periodo_alvo,
                None,
                "período fechado; demonstração ainda dentro do prazo legal de publicação",
            )
        return Confronto("venceu_sem_dado", None, alvo.unidade, alvo.periodo_alvo, None, motivo)
    descasamento = _descasamento_de_escala(alvo, valor)
    if descasamento is not None:
        return descasamento
    status = "cumprida" if _dentro(alvo, valor) else "estourada"
    if alvo.direcao == "alvo":
        assert metodo is not None
        metodo += f" (alvo pontual: tolerância de ±{int(TOLERANCIA_ALVO_REL * 100)}%)"
    return Confronto(status, valor, alvo.unidade, alvo.periodo_alvo, metodo, None)
