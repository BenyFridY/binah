"""Casamento determinístico de fatores de risco entre dois FREs — ciclo 9.2.

O §14 manda: o diff é calculado FORA do LLM (hash/similaridade); o LLM apenas
classifica mudanças já detectadas. Camadas (desenho da revisão adversarial):

1. **Título-chave normalizado** (unaccent não; casefold, sem marcação, sem
   soft-hyphen, sem pontuação final) — decide por hash: igual → inalterado;
   hash mascarado igual → alterado_numerico; senão diff de sentenças.
2. **Corpo é a identidade**: os não-casados entram numa matriz de similaridade
   de trigramas sobre o corpo MASCARADO (títulos compartilham boilerplate
   demais); atribuição global gulosa por score com **margem mínima** — sem
   margem, não casa (casar errado é pior que não casar).
3. **Contenção assimétrica** para fusão (2→1) e divisão (1→2) — sem isso a
   fusão viraria red flag falsa de "risco removido".
4. Sobras: novo / removido (viram red flag POR REGRA na camada seguinte).

Degrau de sentenças (nunca threshold escalar): o diff mascarado por sentença
separa "só números/datas mudaram" (alterado_numerico — rotina anual, nunca vai
ao LLM) de "sentença adicionada/removida/reescrita" (alterado — vai ao LLM com
os hunks dos DOIS lados como evidência).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

from parsing.parse_fre import ResultadoParse41, _normalizar

MATCHER_VERSAO = "fre-match-v1"
LIMIAR_CORPO = 0.7
MARGEM_MINIMA = 0.15
LIMIAR_CONTENCAO = 0.6

_NUMEROS = re.compile(r"\d+(?:[.,]\d+)*")
_FIM_SENTENCA = re.compile(r"(?<=[.!?])\s+")
_SOFT_HYPHEN = "­"


@dataclass(frozen=True)
class FatorEntrada:
    """Um fator de um dos lados do par (do banco ou direto do parse)."""

    id: int | None
    categoria: str | None
    titulo: str
    corpo: str
    hash: str
    hash_mascarado: str
    ordem: int


@dataclass(frozen=True)
class Casamento:
    """Um fator casado (ou órfão) — vira linha de fre_fator_casamentos."""

    fator_a: FatorEntrada | None
    fator_b: FatorEntrada | None
    status: str
    metodo: str | None
    score: float | None
    delta_ordem: int | None
    mudanca_categoria: bool
    hunks: dict[str, list[str]] | None


def fatores_de_parse(resultado: ResultadoParse41) -> list[FatorEntrada]:
    """Converte a saída do parse (bucket=fator) para o formato do matcher."""
    return [
        FatorEntrada(
            id=None,
            categoria=f.categoria,
            titulo=f.titulo or "",
            corpo=f.corpo,
            hash=f.hash,
            hash_mascarado=f.hash_mascarado,
            ordem=f.ordem,
        )
        for f in resultado.fatores
        if f.bucket == "fator"
    ]


def _chave_titulo(titulo: str) -> str:
    norm = _normalizar(titulo).replace(_SOFT_HYPHEN, "")
    return norm.rstrip(" .!?:;,")


def _mascarar(texto: str) -> str:
    return _NUMEROS.sub("9", texto)


def _trigramas(texto: str) -> set[str]:
    base = _mascarar(_normalizar(texto))
    if len(base) < 3:
        return {base} if base else set()
    return {base[i : i + 3] for i in range(len(base) - 2)}


def _jaccard(a: set[str], b: set[str]) -> float:
    uniao = len(a | b)
    return len(a & b) / uniao if uniao else 0.0


def _contencao(menor: set[str], maior: set[str]) -> float:
    return len(menor & maior) / len(menor) if menor else 0.0


def _sentencas(texto: str) -> list[str]:
    return [s.strip() for s in _FIM_SENTENCA.split(_normalizar(texto)) if s.strip()]


def _analisar_sentencas(corpo_a: str, corpo_b: str) -> tuple[str, dict[str, list[str]] | None]:
    """ "numerico" quando toda edição é troca de número/data; senão hunks."""
    sent_a, sent_b = _sentencas(corpo_a), _sentencas(corpo_b)
    masc_a = [_mascarar(s) for s in sent_a]
    masc_b = [_mascarar(s) for s in sent_b]
    sm = difflib.SequenceMatcher(None, masc_a, masc_b, autojunk=False)
    removidas: list[str] = []
    adicionadas: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        removidas += sent_a[i1:i2]
        adicionadas += sent_b[j1:j2]
    if not removidas and not adicionadas:
        return "numerico", None
    return "textual", {"removidas": removidas, "adicionadas": adicionadas}


def _status_do_par(a: FatorEntrada, b: FatorEntrada) -> tuple[str, dict[str, list[str]] | None]:
    if a.hash == b.hash:
        return "inalterado", None
    if a.hash_mascarado == b.hash_mascarado:
        return "alterado_numerico", None
    tipo, hunks = _analisar_sentencas(a.corpo, b.corpo)
    if tipo == "numerico":
        return "alterado_numerico", None
    return "alterado", hunks


def _casamento(
    a: FatorEntrada | None,
    b: FatorEntrada | None,
    status: str,
    metodo: str | None = None,
    score: float | None = None,
    hunks: dict[str, list[str]] | None = None,
) -> Casamento:
    delta_ordem = b.ordem - a.ordem if a is not None and b is not None else None
    mudanca_categoria = bool(
        a is not None
        and b is not None
        and _normalizar(a.categoria or "") != _normalizar(b.categoria or "")
    )
    return Casamento(
        fator_a=a,
        fator_b=b,
        status=status,
        metodo=metodo,
        score=score,
        delta_ordem=delta_ordem,
        mudanca_categoria=mudanca_categoria,
        hunks=hunks,
    )


def casar_fatores(lado_a: list[FatorEntrada], lado_b: list[FatorEntrada]) -> list[Casamento]:
    """Casa os fatores do ano A com os do ano B nas 4 camadas determinísticas."""
    casamentos: list[Casamento] = []
    livres_a = list(lado_a)
    livres_b = list(lado_b)

    # (1) título-chave idêntico — preferência: mesma categoria, depois ordem
    indice_b: dict[str, list[FatorEntrada]] = {}
    for b in livres_b:
        indice_b.setdefault(_chave_titulo(b.titulo), []).append(b)
    for a in list(livres_a):
        candidatos = [b for b in indice_b.get(_chave_titulo(a.titulo), []) if b in livres_b]
        if not candidatos:
            continue
        candidatos.sort(
            key=lambda b: (
                _normalizar(b.categoria or "") != _normalizar(a.categoria or ""),
                abs(b.ordem - a.ordem),
                b.ordem,
            )
        )
        b = candidatos[0]
        status, hunks = _status_do_par(a, b)
        casamentos.append(_casamento(a, b, status, metodo="titulo", hunks=hunks))
        livres_a.remove(a)
        livres_b.remove(b)

    # (2) similaridade de CORPO com atribuição global + margem
    if livres_a and livres_b:
        tri_a = {a.ordem: _trigramas(a.corpo) for a in livres_a}
        tri_b = {b.ordem: _trigramas(b.corpo) for b in livres_b}
        pares = sorted(
            ((_jaccard(tri_a[a.ordem], tri_b[b.ordem]), a, b) for a in livres_a for b in livres_b),
            key=lambda t: (-t[0], t[1].ordem, t[2].ordem),
        )
        melhor_por_item: dict[tuple[str, int], list[float]] = {}
        for score, a, b in pares:
            melhor_por_item.setdefault(("a", a.ordem), []).append(score)
            melhor_por_item.setdefault(("b", b.ordem), []).append(score)
        for score, a, b in pares:
            if score < LIMIAR_CORPO or a not in livres_a or b not in livres_b:
                continue
            # segundo melhor concorrente de CADA lado: remove só a PRÓPRIA entrada
            # do par (a,b) — uma ocorrência de score — e pega o máximo do resto.
            # Um EMPATE exato (dois candidatos no mesmo score) deixa segundo ==
            # score, margem 0 → abstém (casar errado é pior que não casar).
            resta_a = list(melhor_por_item[("a", a.ordem)])
            resta_a.remove(score)
            resta_b = list(melhor_por_item[("b", b.ordem)])
            resta_b.remove(score)
            segundo = max(max(resta_a, default=0.0), max(resta_b, default=0.0))
            if score - segundo < MARGEM_MINIMA:
                continue
            status, hunks = _status_do_par(a, b)
            casamentos.append(_casamento(a, b, status, metodo="corpo", score=score, hunks=hunks))
            livres_a.remove(a)
            livres_b.remove(b)

    # (3) contenção assimétrica: fusão (A ⊂ B) e divisão (B ⊂ A). O alvo tem de
    # ser um fator que PÔDE crescer: um fator que casou 'inalterado'/'
    # alterado_numerico' não mudou de tamanho e não pode ter fundido/dividido
    # nada — usá-lo como alvo transformaria uma remoção/introdução REAL em
    # fusão/divisão falsa e engoliria a red flag (§13.1). Numa fusão genuína o
    # alvo cresceu e casou 'alterado', então continua elegível.
    _ESTAVEIS = ("inalterado", "alterado_numerico")
    estaveis_b = {
        c.fator_b.ordem for c in casamentos if c.fator_b is not None and c.status in _ESTAVEIS
    }
    estaveis_a = {
        c.fator_a.ordem for c in casamentos if c.fator_a is not None and c.status in _ESTAVEIS
    }
    alvos_b = [b for b in lado_b if b.ordem not in estaveis_b]
    alvos_a = [a for a in lado_a if a.ordem not in estaveis_a]
    for a in list(livres_a):
        tri = _trigramas(a.corpo)
        alvo = max(alvos_b, key=lambda b: _contencao(tri, _trigramas(b.corpo)), default=None)
        if alvo is not None and _contencao(tri, _trigramas(alvo.corpo)) >= LIMIAR_CONTENCAO:
            casamentos.append(
                _casamento(
                    a,
                    alvo,
                    "fundido",
                    metodo="contencao",
                    score=_contencao(tri, _trigramas(alvo.corpo)),
                )
            )
            livres_a.remove(a)
    for b in list(livres_b):
        tri = _trigramas(b.corpo)
        alvo = max(alvos_a, key=lambda a: _contencao(tri, _trigramas(a.corpo)), default=None)
        if alvo is not None and _contencao(tri, _trigramas(alvo.corpo)) >= LIMIAR_CONTENCAO:
            casamentos.append(
                _casamento(
                    alvo,
                    b,
                    "dividido",
                    metodo="contencao",
                    score=_contencao(tri, _trigramas(alvo.corpo)),
                )
            )
            livres_b.remove(b)

    # (4) sobras: novo / removido — red flag POR REGRA na camada seguinte
    casamentos += [_casamento(a, None, "removido") for a in livres_a]
    casamentos += [_casamento(None, b, "novo") for b in livres_b]
    return casamentos
