"""Estatística determinística do estudo de evento (stdlib puro, sem banco).

Casos conferidos à mão:
- teste de sinal exato: 5 negativos em 5 → p = 2·P(X≥5) = 2/32 = 0,0625;
  2 negativos em 4 → bicaudal estoura e capa em 1,0.
- percentil "inclusive": em [1..10], P90 = 9 + 0,1·(10-9) = 9,1 (posição
  0,9·(n-1) = 8,1), o MESMO método de statistics.quantiles(method="inclusive").
"""

from statistics import median, quantiles

import pytest

from signals import estatistica
from signals.estatistica import bootstrap_ic_mediana, percentil


def test_bootstrap_ic_mediana_deterministico_e_contem_a_mediana() -> None:
    amostra = [-3.0, -2.0, -1.5, -1.0, 0.0, 0.5, 1.0, 1.5, 2.0, 3.0]
    primeiro = bootstrap_ic_mediana(amostra, n_reamostragens=500)
    segundo = bootstrap_ic_mediana(amostra, n_reamostragens=500)
    assert primeiro == segundo  # mesma seed → mesmo IC, sempre
    assert primeiro.n_reamostragens == 500
    assert primeiro.inferior <= median(amostra) <= primeiro.superior
    assert primeiro.inferior >= min(amostra)
    assert primeiro.superior <= max(amostra)


def test_bootstrap_ic_mediana_amostra_constante_colapsa_no_valor() -> None:
    ic = bootstrap_ic_mediana([5.0] * 20, n_reamostragens=200)
    assert (ic.inferior, ic.superior) == (5.0, 5.0)


def test_bootstrap_ic_mediana_exige_amostra() -> None:
    with pytest.raises(ValueError):
        bootstrap_ic_mediana([])


def test_teste_sinal_binomial_conferido_a_mao() -> None:
    todos_negativos = estatistica.teste_sinal_binomial([-1.0, -0.5, -2.0, -0.1, -3.0])
    assert (todos_negativos.n, todos_negativos.negativos, todos_negativos.zeros) == (5, 5, 0)
    assert todos_negativos.p_valor == pytest.approx(0.0625)

    equilibrado = estatistica.teste_sinal_binomial([-1.0, -2.0, 1.0, 2.0])
    assert equilibrado.p_valor == 1.0  # 2·min(11/16, 11/16) capa em 1,0


def test_teste_sinal_exclui_zeros_contando() -> None:
    resultado = estatistica.teste_sinal_binomial([0.0, -1.0, -2.0, 1.0])
    assert (resultado.n, resultado.negativos, resultado.zeros) == (3, 2, 1)
    assert resultado.p_valor == 1.0  # 2·min(7/8, 4/8) = 1,0

    so_zeros = estatistica.teste_sinal_binomial([0.0, 0.0])
    assert (so_zeros.n, so_zeros.negativos, so_zeros.zeros) == (0, 0, 2)
    assert so_zeros.p_valor == 1.0  # sem observação ≠ 0 não há evidência


def test_percentil_metodo_inclusive_conferido_a_mao() -> None:
    dados = [7.0, 1.0, 10.0, 3.0, 5.0, 8.0, 2.0, 9.0, 4.0, 6.0]  # 1..10 embaralhado
    assert percentil(dados, 90) == pytest.approx(9.1)
    assert percentil(dados, 50) == pytest.approx(5.5)
    assert percentil(dados, 0) == 1.0
    assert percentil(dados, 100) == 10.0
    # contrato: mesmo método do stdlib
    assert percentil(dados, 90) == pytest.approx(quantiles(dados, n=100, method="inclusive")[89])
    assert percentil([4.2], 90) == 4.2
    with pytest.raises(ValueError):
        percentil([], 50)
