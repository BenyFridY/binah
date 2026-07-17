"""Placar Binah v0 (P3.2) — score determinístico por empresa, 100% código (§14).

Desenho combinado com o Beny (2026-07-16; a spec §16 não define score de
empresa — desvio registrado, precedente financials_derived): a empresa começa
em 100 e cada sinal RECENTE desconta pontos. O placar É a soma explicável
(filosofia da citação §7.1): todo desconto carrega o achado que o causou —
sem breakdown não há número.

Janelas: sinais trimestrais/de estado usam a MESMA régua de recência do
dossiê (12 meses, api.dossie._e_recente); fato relevante material usa 90 dias
(evento pontual — o estudo de evento P1 mostrou que a deriva se esgota em
~60 pregões). Cortes (caps) são DECLARADOS no breakdown, nunca silenciosos.

PESOS v0 FIXADOS pelo Beny em 2026-07-17, com a distribuição real nas 96 na
mesa (43 empresas em 100; 30 em 90-99; 16 em 80-89; 6 em 70-79; piso Iguatemi
30 — em parte assimetria de cobertura: só 5 empresas têm calls analisadas,
então tom/promessa só descontam nelas). Mudar peso = mudar VERSAO_PLACAR.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

VERSAO_PLACAR = "placar-v0"

PESO_TOM_DRIFT = 15  # piora de tom confirmada pela régua estatística (§7.3)
PESO_PROMESSA_ABANDONADA = 10  # promessa viva que sumiu do discurso sem explicação
PESOS_RED_FLAG = {"alta": 15, "media": 6, "baixa": 2}  # enum §13.1: alta/media/baixa
PESO_INSIDER_VENDA = 8  # mês de venda >= 20% do saldo (P90 real) por Diretoria/Conselho
CAP_INSIDER_MESES = 3  # meses descontados por ano; o excedente é declarado
PESO_FR_MATERIAL = 4  # fato relevante de materialidade alta (régua do alerta §13.2)
CAP_FR_MATERIAIS = 3
JANELA_FR_DIAS = 90


@dataclass(frozen=True)
class Desconto:
    """Um achado que tira pontos: tipo + descrição humana + quando + pontos (<0)."""

    tipo: str  # tom_drift | promessa_abandonada | red_flag | insider_venda | fato_relevante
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
