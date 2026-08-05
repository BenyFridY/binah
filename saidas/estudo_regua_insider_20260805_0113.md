# Estudo de régua — pilar insider: bruta vs líquida vs não-rotineira

Gerado em 2026-08-04 · 22127 meses-grupo no universo · AR = retorno do ativo - IBOV (fechamento ajustado) · janelas em pregões · IC 95% da mediana por bootstrap (seed fixa) · teste de sinal exato (binomial bicaudal vs 50%).

**Leitura honesta (§7.5):** réguas recomputadas sobre o passado (viés de look-ahead da régua) — isto compara DIREÇÃO entre réguas, não é backtest de estratégia. Motivação: Lakonishok & Lee 2001 (vendas pouco informativas; usar líquido), Cohen, Malloy & Pomorski 2012 (rotina não informa; só oportunista), Ke, Huddart & Petroni 2003 (a venda precede a má notícia em trimestres). O proxy de rotina é adaptado ao CVM 44 agregado (sem identidade individual): mesmo grupo, mesmo mês-calendário, >= 2 anos anteriores.

## Derivação dos limiares

| distribuição | N | P50 | P75 | P90 | P95 |
|---|---|---|---|---|---|
| bruta (venda/saldo) | 1577 | 1,4% | 6,1% | 20,9% | 49,7% |
| líquida (venda-compra/saldo) | 1568 | 1,3% | 6,0% | 21,4% | 45,2% |
| absoluta (venda em R$, todos os cargos) | 2625 | R$ 0,6 mi | R$ 3,2 mi | R$ 12,3 mi | R$ 38,6 mi |
| venda R$ / ADTV 21 pregões | 2317 | 0,01x | 0,04x | 0,18x | 0,46x |

Calibração documentada da régua de produção (2026-07-16): P90 21,3% sobre 1778 meses-grupo — divergência da bruta re-derivada acima é nota, não silêncio (a calibração original sofria do subcount de linhas byte-idênticas, gap-1-2).

## Régua bruta_20 — produção: venda bruta >= 20% do saldo do grupo no mês (limiar 20,0% · N=151 eventos medidos · 50 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 122 | +0,38% | -0,13% | [-0,79%, +1,35%] | 51% | 0,928 |
| +1 | 151 | -0,07% | +0,18% | [-0,21%, +0,34%] | 45% | 0,255 |
| +1..+5 | 151 | -4,39% | -0,48% | [-1,27%, +0,37%] | 53% | 0,515 |
| +1..+20 | 151 | -5,38% | -1,97% | [-3,28%, -0,56%] | 64% | 0,001 |
| +1..+60 | 151 | -4,67% | -0,92% | [-4,44%, +1,28%] | 53% | 0,515 |

Excluídos: dedup_mesma_ancora: 13 · sem_serie_de_preco: 1

## Régua liquida_p90 — venda líquida (vendido - comprado) >= P90 da distribuição líquida (limiar 21,4% · N=142 eventos medidos · 52 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 118 | +0,07% | +0,38% | [-0,71%, +1,47%] | 49% | 0,927 |
| +1 | 142 | -0,15% | +0,10% | [-0,41%, +0,25%] | 49% | 0,801 |
| +1..+5 | 142 | -4,39% | -0,61% | [-1,55%, +0,12%] | 56% | 0,153 |
| +1..+20 | 142 | -5,18% | -2,25% | [-3,66%, -0,82%] | 63% | 0,002 |
| +1..+60 | 142 | -4,63% | -1,60% | [-4,54%, +0,94%] | 54% | 0,356 |

Excluídos: dedup_mesma_ancora: 14 · sem_serie_de_preco: 1

## Régua bruta_nao_rotineira — bruta 20% excluindo meses rotineiros (mesmo mês-calendário em >= 2 anos anteriores) (limiar 20,0% · N=140 eventos medidos · 48 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 111 | +0,28% | -0,19% | [-0,82%, +1,47%] | 51% | 0,850 |
| +1 | 140 | -0,02% | +0,18% | [-0,04%, +0,44%] | 43% | 0,108 |
| +1..+5 | 140 | -4,80% | -0,45% | [-1,52%, +0,37%] | 53% | 0,554 |
| +1..+20 | 140 | -5,89% | -2,18% | [-3,34%, -0,58%] | 65% | 0,000 |
| +1..+60 | 140 | -5,25% | -1,19% | [-5,32%, +1,07%] | 54% | 0,353 |

Excluídos: dedup_mesma_ancora: 11 · rotineiro_filtrado: 13 · sem_serie_de_preco: 1

## Régua absoluta_p90 — venda do mês em R$ >= P90 dos meses com venda — todos os cargos, incl. controlador (limiar R$ 12,3 mi · N=248 eventos medidos · 54 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 232 | +0,17% | +0,48% | [-0,18%, +0,85%] | 46% | 0,264 |
| +1 | 248 | -0,37% | -0,26% | [-0,48%, -0,08%] | 57% | 0,026 |
| +1..+5 | 248 | -0,58% | -0,52% | [-1,16%, +0,04%] | 56% | 0,065 |
| +1..+20 | 248 | -0,90% | -0,60% | [-1,25%, +0,72%] | 53% | 0,341 |
| +1..+60 | 248 | -2,42% | -2,40% | [-4,14%, -0,87%] | 59% | 0,006 |

Excluídos: dedup_mesma_ancora: 13 · sem_serie_de_preco: 2

## Régua adtv_p90 — venda R$ / ADTV(21 pregões anteriores) >= P90 — todos os cargos, incl. controlador (limiar 0,18x do ADTV · N=221 eventos medidos · 56 empresas)

| janela | N | CAR médio | CAR mediano | IC95% mediana (bootstrap) | % negativo | p sinal |
|---|---|---|---|---|---|---|
| pré -5..-1 | 221 | +0,07% | +0,54% | [-0,00%, +1,14%] | 44% | 0,106 |
| +1 | 221 | -0,14% | -0,10% | [-0,35%, +0,19%] | 52% | 0,591 |
| +1..+5 | 221 | -0,65% | -0,98% | [-1,29%, -0,58%] | 62% | 0,000 |
| +1..+20 | 221 | -0,90% | -0,74% | [-1,79%, +0,17%] | 55% | 0,139 |
| +1..+60 | 221 | -1,71% | -1,71% | [-3,62%, -0,16%] | 57% | 0,043 |

Excluídos: dedup_mesma_ancora: 11 · sem_adtv: 308

## Comparativo: +1..+20 vs +1..+60 — a tabela de decisão

| régua | janela | N | CAR mediano | IC95% mediana | % negativo | p sinal |
|---|---|---|---|---|---|---|
| bruta_20 | +1..+20 | 151 | -1,97% | [-3,28%, -0,56%] | 64% | 0,001 |
| bruta_20 | +1..+60 | 151 | -0,92% | [-4,44%, +1,28%] | 53% | 0,515 |
| liquida_p90 | +1..+20 | 142 | -2,25% | [-3,66%, -0,82%] | 63% | 0,002 |
| liquida_p90 | +1..+60 | 142 | -1,60% | [-4,54%, +0,94%] | 54% | 0,356 |
| bruta_nao_rotineira | +1..+20 | 140 | -2,18% | [-3,34%, -0,58%] | 65% | 0,000 |
| bruta_nao_rotineira | +1..+60 | 140 | -1,19% | [-5,32%, +1,07%] | 54% | 0,353 |
| absoluta_p90 | +1..+20 | 248 | -0,60% | [-1,25%, +0,72%] | 53% | 0,341 |
| absoluta_p90 | +1..+60 | 248 | -2,40% | [-4,14%, -0,87%] | 59% | 0,006 |
| adtv_p90 | +1..+20 | 221 | -0,74% | [-1,79%, +0,17%] | 55% | 0,139 |
| adtv_p90 | +1..+60 | 221 | -1,71% | [-3,62%, -0,16%] | 57% | 0,043 |

## Rotina por ano (meses-grupo relevantes -> rotineiros)

| ano | relevantes | rotineiros (filtrados pela régua c) |
|---|---|---|
| 2021 | 40 | 0 |
| 2022 | 28 | 0 |
| 2023 | 20 | 2 |
| 2024 | 29 | 4 |
| 2025 | 31 | 5 |
| 2026 | 17 | 2 |

Nota: os primeiros anos da série (2021-22) nunca são rotineiros por falta de histórico anterior — o filtro da régua (c) é conservador neles.

## Caso de referência — DIRR3 dez/2025 — venda do controlador (R$ ~40 mi, 1,2% da posição)

| régua | teria disparado? |
|---|---|
| bruta_20 | não |
| liquida_p90 | não |
| bruta_nao_rotineira | não |
| absoluta_p90 | SIM |
| adtv_p90 | SIM |
