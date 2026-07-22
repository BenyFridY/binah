# Estudo de régua — pilar insider: bruta vs líquida vs não-rotineira

Gerado em 2026-07-22 · 22123 meses-grupo no universo · AR = retorno do ativo - IBOV (fechamento ajustado) · janelas em pregões · IC 95% da mediana por bootstrap (seed fixa) · teste de sinal exato (binomial bicaudal vs 50%).

**Leitura honesta (§7.5):** réguas recomputadas sobre o passado (viés de look-ahead da régua) — isto compara DIREÇÃO entre réguas, não é backtest de estratégia. Motivação: Lakonishok & Lee 2001 (vendas pouco informativas; usar líquido), Cohen, Malloy & Pomorski 2012 (rotina não informa; só oportunista), Ke, Huddart & Petroni 2003 (a venda precede a má notícia em trimestres). O proxy de rotina é adaptado ao CVM 44 agregado (sem identidade individual): mesmo grupo, mesmo mês-calendário, >= 2 anos anteriores.

## Derivação dos limiares

| distribuição | N | P50 | P75 | P90 | P95 |
|---|---|---|---|---|---|
| bruta (venda/saldo) | 1770 | 1,3% | 6,0% | 21,3% | 45,7% |
| líquida (venda-compra/saldo) | 1576 | 1,4% | 6,0% | 21,3% | 44,6% |

Calibração documentada da régua de produção (2026-07-16): P90 21,3% sobre 1778 meses-grupo — divergência da bruta re-derivada acima é nota, não silêncio (a calibração original sofria do subcount de linhas byte-idênticas, gap-1-2).

## Régua bruta_20 — produção: venda bruta >= 20% do saldo do grupo no mês (limiar 20,0% · N=167 eventos medidos · 53 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 137 | +0,11% | -0,19% | [-0,71%, +1,19%] | 51% | 0,864 |
| +1 | 167 | -0,19% | +0,09% | [-0,41%, +0,18%] | 49% | 0,877 |
| +1..+5 | 167 | -4,04% | -0,48% | [-1,21%, +0,37%] | 53% | 0,536 |
| +1..+20 | 167 | -4,38% | -1,09% | [-2,72%, -0,03%] | 59% | 0,020 |
| +1..+60 | 167 | -3,58% | +0,11% | [-3,65%, +1,70%] | 50% | 1,000 |

Excluídos: dedup_mesma_ancora: 17 · sem_serie_de_preco: 1

## Régua liquida_p90 — venda líquida (vendido - comprado) >= P90 da distribuição líquida (limiar 21,3% · N=144 eventos medidos · 52 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 120 | +0,17% | +0,38% | [-0,71%, +1,47%] | 49% | 0,927 |
| +1 | 144 | -0,17% | +0,10% | [-0,42%, +0,24%] | 49% | 0,934 |
| +1..+5 | 144 | -4,26% | -0,57% | [-1,52%, +0,16%] | 56% | 0,211 |
| +1..+20 | 144 | -4,65% | -1,39% | [-2,96%, -0,32%] | 60% | 0,015 |
| +1..+60 | 144 | -4,13% | -0,35% | [-3,90%, +1,28%] | 51% | 0,803 |

Excluídos: dedup_mesma_ancora: 14 · sem_serie_de_preco: 1

## Régua bruta_nao_rotineira — bruta 20% excluindo meses rotineiros (mesmo mês-calendário em >= 2 anos anteriores) (limiar 20,0% · N=154 eventos medidos · 51 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 124 | +0,07% | -0,25% | [-0,75%, +1,21%] | 52% | 0,788 |
| +1 | 154 | -0,12% | +0,14% | [-0,28%, +0,27%] | 47% | 0,468 |
| +1..+5 | 154 | -4,42% | -0,45% | [-1,29%, +0,37%] | 53% | 0,573 |
| +1..+20 | 154 | -4,94% | -1,39% | [-2,93%, -0,10%] | 60% | 0,012 |
| +1..+60 | 154 | -4,25% | -0,35% | [-4,36%, +1,29%] | 51% | 0,809 |

Excluídos: dedup_mesma_ancora: 12 · rotineiro_filtrado: 18 · sem_serie_de_preco: 1

## Comparativo: +1..+20 vs +1..+60 — a tabela de decisão

| régua | janela | N | CAR mediano | IC95% mediana | % negativo | p sinal |
|---|---|---|---|---|---|---|
| bruta_20 | +1..+20 | 167 | -1,09% | [-2,72%, -0,03%] | 59% | 0,020 |
| bruta_20 | +1..+60 | 167 | +0,11% | [-3,65%, +1,70%] | 50% | 1,000 |
| liquida_p90 | +1..+20 | 144 | -1,39% | [-2,96%, -0,32%] | 60% | 0,015 |
| liquida_p90 | +1..+60 | 144 | -0,35% | [-3,90%, +1,28%] | 51% | 0,803 |
| bruta_nao_rotineira | +1..+20 | 154 | -1,39% | [-2,93%, -0,10%] | 60% | 0,012 |
| bruta_nao_rotineira | +1..+60 | 154 | -0,35% | [-4,36%, +1,29%] | 51% | 0,809 |

## Rotina por ano (meses-grupo relevantes -> rotineiros)

| ano | relevantes | rotineiros (filtrados pela régua c) |
|---|---|---|
| 2021 | 44 | 0 |
| 2022 | 31 | 0 |
| 2023 | 24 | 4 |
| 2024 | 32 | 5 |
| 2025 | 34 | 6 |
| 2026 | 20 | 3 |

Nota: os primeiros anos da série (2021-22) nunca são rotineiros por falta de histórico anterior — o filtro da régua (c) é conservador neles.
