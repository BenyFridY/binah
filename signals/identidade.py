"""Identidade canônica de porta-voz por empresa — Etapa 9.

O ASR gera variantes do MESMO executivo entre calls ("Ricardo" / "Ricardo
Gontijo" / "Ricardo Ribeiro Valadares"; typos como "Gontígio") e a revisão
adversarial da etapa provou que string matching sozinho não resolve (o typo só
fecha com unaccent; fuzzy solto mescla Fernanda↔Fernando; subset não liga
"Ricardo Gontijo" a "Ricardo Ribeiro Valadares"). A hierarquia é:

1. **Seed curado** (`signals/dados/speaker_aliases.csv`, dado versionado) —
   resolve os executivos conhecidos com nome canônico + cargo.
2. **Fallback determinístico conservador** — só mescla o que é seguro:
   subset de tokens; igualdade fuzzy de token (d<=2) APENAS quando os nomes já
   compartilham >=1 token exato, nunca em nome de token único e nunca em flip
   de gênero (Fernanda↔Fernando); ambiguidade não mescla.
3. **Não-mapeado** — fica como está e é listável para curadoria (fila em
   `pipeline_runs.erros`); rótulos SPEAKER_XX nunca são mesclados.
"""

import csv
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

_SEED_PADRAO = Path(__file__).parent / "dados" / "speaker_aliases.csv"
_ROTULO_DIARIZACAO = re.compile(r"^SPEAKER_\d+$")
_VERSAO_SEED = re.compile(r"seed (v\d+)")

_LEN_MINIMO_FUZZY = 5
_DISTANCIA_MAXIMA_TOKEN = 2

ORIGEM_SEED = "seed"
ORIGEM_FALLBACK = "fallback"
ORIGEM_NAO_MAPEADO = "nao_mapeado"


@dataclass(frozen=True)
class Identidade:
    """Resultado da canonicalização de um nome observado."""

    canonico: str
    cargo: str | None
    origem: str  # seed | fallback | nao_mapeado


def _normalizar(texto: str) -> str:
    """casefold + unaccent + colapso de espaços — SÓ para comparação.

    O valor exibido/persistido é sempre o original (acentos preservados).
    """
    sem_acentos = "".join(
        c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
    )
    return " ".join(sem_acentos.casefold().split())


def carregar_seed_speakers(
    caminho: Path = _SEED_PADRAO,
) -> tuple[str, dict[int, dict[str, tuple[str, str | None]]]]:
    """Carrega o seed curado: (versão, {codigo_cvm: {alias_norm: (canônico, cargo)}}).

    A versão vem do cabeçalho do arquivo ("seed vN") e é parte da régua (§7.4):
    editar o seed exige bump — o loader falha alto se o cabeçalho não a declarar.
    """
    linhas = caminho.read_text(encoding="utf-8").splitlines()
    m = _VERSAO_SEED.search(linhas[0]) if linhas else None
    if m is None:
        msg = f"seed sem versão declarada no cabeçalho: {caminho}"
        raise ValueError(msg)
    corpo = [linha for linha in linhas if linha and not linha.startswith("#")]
    seed: dict[int, dict[str, tuple[str, str | None]]] = {}
    for registro in csv.DictReader(corpo, delimiter=";"):
        codigo = int(registro["codigo_cvm"])
        seed.setdefault(codigo, {})[_normalizar(registro["alias"])] = (
            registro["canonico"],
            registro["cargo"] or None,
        )
    return m.group(1), seed


def _distancia(a: str, b: str) -> int:
    """Levenshtein iterativo (tokens são curtos; sem dependência externa)."""
    if a == b:
        return 0
    anterior = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        atual = [i]
        for j, cb in enumerate(b, start=1):
            custo = 0 if ca == cb else 1
            atual.append(min(anterior[j] + 1, atual[j - 1] + 1, anterior[j - 1] + custo))
        anterior = atual
    return anterior[-1]


def _flip_de_genero(a: str, b: str) -> bool:
    """Fernanda↔Fernando: mesmo radical com final a/o trocado — nunca mesclar."""
    return a[:-1] == b[:-1] and {a[-1], b[-1]} == {"a", "o"}


def _tokens_equivalentes(a: str, b: str, compartilham_exato: bool) -> bool:
    if a == b:
        return True
    if not compartilham_exato:
        return False
    if len(a) < _LEN_MINIMO_FUZZY or len(b) < _LEN_MINIMO_FUZZY:
        return False
    if _flip_de_genero(a, b):
        return False
    return _distancia(a, b) <= _DISTANCIA_MAXIMA_TOKEN


def _absorve(tokens_maior: list[str], tokens_menor: list[str]) -> bool:
    """O nome menor cabe no maior (cada token com um par distinto no maior)."""
    compartilham_exato = bool(set(tokens_maior) & set(tokens_menor))
    if len(tokens_menor) == 1 and tokens_menor[0] not in set(tokens_maior):
        return False  # token único: só igualdade exata, nunca fuzzy
    disponiveis = list(tokens_maior)
    for token in tokens_menor:
        for i, candidato in enumerate(disponiveis):
            if _tokens_equivalentes(token, candidato, compartilham_exato):
                disponiveis.pop(i)
                break
        else:
            return False
    return True


def canonicalizar(
    nomes: list[str], seed_empresa: dict[str, tuple[str, str | None]]
) -> dict[str, Identidade]:
    """Mapeia cada nome observado à sua identidade canônica (seed > fallback)."""
    resultado: dict[str, Identidade] = {}
    restantes: list[str] = []
    for nome in dict.fromkeys(nomes):
        chave = _normalizar(nome)
        if chave in seed_empresa:
            canonico, cargo = seed_empresa[chave]
            resultado[nome] = Identidade(canonico, cargo, ORIGEM_SEED)
        elif _ROTULO_DIARIZACAO.match(nome):
            resultado[nome] = Identidade(nome, None, ORIGEM_NAO_MAPEADO)
        else:
            restantes.append(nome)

    # ordem determinística: mais tokens primeiro, depois mais longo, depois A-Z —
    # greedy incremental re-clusterizaria diferente a cada ordem de chegada
    # (apontado na revisão adversarial).
    restantes.sort(key=lambda n: (-len(_normalizar(n).split()), -len(n), n))
    grupos: list[list[str]] = []
    for nome in restantes:
        tokens = _normalizar(nome).split()
        candidatos = [g for g in grupos if _absorve(_normalizar(g[0]).split(), tokens)]
        if len(candidatos) == 1:
            candidatos[0].append(nome)
        else:
            # 0 candidatos = nome novo; >=2 = AMBÍGUO ("André" caberia em dois
            # Andrés da WEG) — grupo próprio, nunca chute.
            grupos.append([nome])

    for grupo in grupos:
        representante = grupo[0]
        origem = ORIGEM_FALLBACK if len(grupo) > 1 else ORIGEM_NAO_MAPEADO
        for nome in grupo:
            resultado[nome] = Identidade(representante, None, origem)
    return resultado
