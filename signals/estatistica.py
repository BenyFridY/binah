"""Estatística determinística para os estudos de evento (stdlib puro, zero I/O).

Três peças, todas conferíveis à mão (§7.5 — honestidade estatística):
- `bootstrap_ic_mediana`: IC 95% da MEDIANA por percentile bootstrap com seed
  fixa (mesmo banco → mesmo relatório). Mediana, não média: a média dos CARs é
  dominada por outliers (a crítica da auditoria ao estudo original).
- `teste_sinal_binomial`: a fração negativa difere de 50%? Binomial EXATA
  bicaudal via `math.comb` (sem aproximação normal); zeros são excluídos e
  contados — empate não é evidência de direção.
- `percentil`: interpolação linear "inclusive" (idêntica a
  `statistics.quantiles(method="inclusive")`) — o método documentado é o
  contrato de re-derivação de limiares (P90 da régua de insiders).

O projeto não usa numpy/scipy de propósito: N máximo ≈ centenas de eventos,
big ints do Python cobrem o binomial exato e o bootstrap é sort puro.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from math import comb
from statistics import median

SEED_BOOTSTRAP = 20260722
N_REAMOSTRAGENS = 10_000


@dataclass(frozen=True)
class IntervaloBootstrap:
    inferior: float
    superior: float
    n_reamostragens: int


@dataclass(frozen=True)
class TesteSinal:
    n: int  # observações != 0
    negativos: int
    zeros: int
    p_valor: float  # binomial exata bicaudal vs p = 0,5


def percentil(valores: Sequence[float], p: float) -> float:
    """Percentil `p` (0..100) por interpolação linear inclusive: posição
    (n-1)·p/100 sobre os valores ordenados."""
    if not valores:
        raise ValueError("percentil de amostra vazia")
    ordenados = sorted(valores)
    if len(ordenados) == 1:
        return ordenados[0]
    posicao = (len(ordenados) - 1) * (p / 100)
    base = min(int(posicao), len(ordenados) - 2)
    resto = posicao - base
    return ordenados[base] + resto * (ordenados[base + 1] - ordenados[base])


def bootstrap_ic_mediana(
    valores: Sequence[float],
    *,
    seed: int = SEED_BOOTSTRAP,
    n_reamostragens: int = N_REAMOSTRAGENS,
    confianca: float = 0.95,
) -> IntervaloBootstrap:
    """IC da mediana por percentile bootstrap (reamostragem com reposição).

    O gerador é LOCAL à chamada — o resultado não depende da ordem em que os
    grupos do relatório são processados."""
    if not valores:
        raise ValueError("bootstrap de amostra vazia")
    gerador = random.Random(seed)
    tamanho = len(valores)
    medianas = sorted(median(gerador.choices(valores, k=tamanho)) for _ in range(n_reamostragens))
    alfa = (1.0 - confianca) / 2.0
    return IntervaloBootstrap(
        inferior=percentil(medianas, alfa * 100),
        superior=percentil(medianas, (1.0 - alfa) * 100),
        n_reamostragens=n_reamostragens,
    )


def teste_sinal_binomial(valores: Sequence[float]) -> TesteSinal:
    """Teste de sinal exato: sob H0 (mediana zero), negativos ~ Bin(n, 1/2)."""
    nao_zero = [v for v in valores if v != 0.0]
    n = len(nao_zero)
    negativos = sum(1 for v in nao_zero if v < 0)
    zeros = len(valores) - n
    if n == 0:
        return TesteSinal(n=0, negativos=0, zeros=zeros, p_valor=1.0)
    total = 2**n
    p_ate = sum(comb(n, i) for i in range(0, negativos + 1)) / total
    p_desde = sum(comb(n, i) for i in range(negativos, n + 1)) / total
    return TesteSinal(
        n=n,
        negativos=negativos,
        zeros=zeros,
        p_valor=min(1.0, 2.0 * min(p_ate, p_desde)),
    )
