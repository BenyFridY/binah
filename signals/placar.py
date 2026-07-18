"""Placar Binah v1 (P-Placar-v1a) — score determinístico por empresa, 100% código (§14).

Desenho combinado com o Beny (2026-07-16; a spec §16 não define score de
empresa — desvio registrado, precedente financials_derived): a empresa começa
em 100 e cada sinal RECENTE desconta pontos. O placar É a soma explicável
(filosofia da citação §7.1): todo desconto carrega o achado que o causou —
sem breakdown não há número.

Janelas: sinais trimestrais/de estado usam a MESMA régua de recência do
dossiê (12 meses, api.dossie._e_recente); fato relevante material usa 90 dias
(evento pontual — o estudo de evento P1 mostrou que a deriva se esgota em
~60 pregões). Cortes (caps) são DECLARADOS no breakdown, nunca silenciosos.

PESOS RE-ANCORADOS NO ESTUDO DE EVENTO (v1a, 2026-07-18). O v0 fixou pesos a
olho e o Beny disse "não acho que tá bom"; o estudo de evento
(saidas/estudo_evento_20260716_2036.md) mostrou que estavam quase invertidos:
- insider venda relevante (N=184) tem a queda anormal mais clara e ampla
  (CAR +1..+20 mediana -1,07%, 59% negativo) → vira o peso MAIOR;
- red flag de diff de FRE (N=154) é não-direcional (CAR +1,93%, 29% negativo)
  → vira TOKEN (PESO_FATOR_RISCO_FRE), separado dos flags discretos de
  governança (troca de auditor/CFO), que seguem como PRIOR rotulado (não
  medidos pelo estudo);
- FR material: a materialidade *alta* não é a classe adversa → peso menor;
- tom (N=4), promessa e guidance têm âncora fora do estudo (N insuficiente ou
  trimestral) → PRIOR rotulado, honesto.
Regra: peso ∝ queda anormal medida onde N é adequado; prior rotulado onde não
é; sinal com CAR não-adverso → token. Pesos FIXADOS pelo Beny em 2026-07-18
com a distribuição nas 96 na mesa (ritual do v0). Decisão dele no fechamento:
FR material rebaixado a token (como o diff de FRE) — o estudo mostrou que a
classe de materialidade *alta*, justamente a que o placar dispara, não é a
adversa (sobe +1,50%). Mudar peso = mudar VERSAO_PLACAR.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

VERSAO_PLACAR = "placar-v1"

PESO_TOM_DRIFT = 8  # prior rotulado: N=4 no estudo é insuficiente; melhora com o corpus de calls
PESO_PROMESSA_ABANDONADA = 8  # prior: promessa viva que sumiu sem explicação (âncora trimestral)
PESO_GUIDANCE_ESTOURADA = 6  # prior: guidance datada não cumprida (shelf-life filtra as velhas)
PESOS_RED_FLAG = {"alta": 10, "media": 5, "baixa": 2}  # flags DISCRETOS de governança (prior)
PESO_FATOR_RISCO_FRE = 1  # diff de FRE: não-direcional no estudo (CAR +1,93%) → token declarado
PESO_INSIDER_VENDA = 12  # a queda anormal mais clara e ampla do estudo (N=184, -1,07%, 59% neg)
CAP_INSIDER_MESES = 3  # meses descontados por ano; o excedente é declarado
PESO_FR_MATERIAL = 1  # token: a classe alta (a que dispara) não é adversa no estudo (sobe +1,50%)
CAP_FR_MATERIAIS = 3
JANELA_FR_DIAS = 90


@dataclass(frozen=True)
class Desconto:
    """Um achado que tira pontos: tipo + descrição humana + quando + pontos (<0)."""

    # tom_drift|promessa_abandonada|guidance_estourada|red_flag|insider_venda|fato_relevante
    tipo: str
    descricao: str
    quando: str
    pontos: int


@dataclass(frozen=True)
class Placar:
    valor: int  # 0..100
    descontos: tuple[Desconto, ...]


def calcular_placar(descontos: Sequence[Desconto]) -> Placar:
    """100 + soma dos pontos (negativos), com piso em zero. Puro e conferível."""
    valor = 100 + sum(desconto.pontos for desconto in descontos)
    return Placar(valor=max(0, valor), descontos=tuple(descontos))
