"""Citação verificável — matcher compartilhado entre documentos e calls (§14).

Nasceu na Etapa 6 (extraction/fato_relevante.py) e foi extraído aqui na
Etapa 8 SEM mudança de comportamento (a suíte da Etapa 6 é a prova): localiza
a citação literal do modelo no texto vigente e devolve o span ORIGINAL — o
que se grava como prova é sempre texto do documento/transcript, nunca o
teclado do modelo. Cada regra abaixo veio de um caso real de divergência
(piloto/e2e/backfill da Etapa 6, datados nos comentários); quem deriva o
endereço da prova (página por offsets no FR, timestamp por segments na call)
é o chamador — LLM nunca faz trabalho que código faz melhor.
"""

from __future__ import annotations

import re


class TrechoNaoEncontrado(Exception):
    """A citação do modelo não existe no texto vigente — falha de validação."""


# Marcação do markdown (Etapa 5) que o modelo tende a omitir ao citar — caso
# real do piloto de 2026-07-12: "( _US_ _Securities..." citado sem sublinhados.
# Colchetes: sintaxe de link '[texto](url)' — o '](url)' some via
# _LINK_MARKDOWN; o '[' (e ']' órfão) somem aqui, simétrico nos dois lados.
# Crase: code span do markdown (caso real 1454311) — nunca é conteúdo da CVM.
_MARCACAO_MARKDOWN = frozenset("*_[]`")

# Bullet do Word em code span: listas viram '`o`' no markdown (caso real da
# onda 1, carta 1454311) e o modelo cita o item limpo. Só spans CURTOS
# (≤3 chars) — span longo é conteúdo mal-embrulhado e apenas perde as crases.
_CODESPAN_BULLET = re.compile(r"`[^`\n]{0,3}`")

# Entidade HTML que o docling escapa — caso real da onda 1 (carta 1431242):
# 'grupo J&amp;F S.A.' citado como 'J&F'. Mantém o '&', descarta o 'amp;'.
_ENTIDADE_AMP = re.compile(r"&(amp;)")

# Tags HTML de formatação que o pymupdf4llm emite no markdown (sublinhado,
# sobrescrito...) e o modelo omite ao citar — caso real do e2e de 2026-07-12:
# '<u>exerceu de forma irrevogável</u><u>,...' citado como texto limpo.
# 'mark' (e a família em/strong/span) é caso real do piloto do backfill:
# '...Atlântica</mark><mark>Hospitais...' citado limpo (carta 1419786).
_TAGS_HTML = re.compile(r"</?(?:u|sup|sub|b|i|br|mark|em|strong|span)\s*/?>", re.IGNORECASE)

# Link do markdown: o modelo cita o texto VISÍVEL e omite a URL — caso real do
# piloto do backfill (carta 1232833): '[...ente controlador da](https://www.
# aen.pr.gov...)' citado sem o link. A URL não é conteúdo do documento.
_LINK_MARKDOWN = re.compile(r"\]\([^()\s]*\)")

# Enumeradores que o modelo omite ao citar — casos reais da onda de 2026-07-12:
# '(ii) Projeção de custo...' citado sem o '(ii)' (1489307) e '.a) Quantidade'
# citado sem o 'a)' (1133715). O conteúdo que segue ancora o span; o marcador
# é navegação. Romanos enumerados explicitamente ('(civil)' é conteúdo e não
# casa); 'x)' solto exige não-letra antes ('empresa)' não casa).
_ENUMERADOR = re.compile(
    r"\((?:ii|iii|iv|vi|vii|viii|ix|xi|xii|xiii|xiv|xv|\d{1,2}|[a-z])\)"
    r"|(?<![0-9A-Za-zÀ-ÖØ-öø-ÿ])[a-z]\)"
)

# Glifos tipográficos que o modelo achata para ASCII ao citar — caso real do
# eval de 2026-07-12: a Cosan escreve “Credores Signatários” (aspas curvas) e
# o Sonnet 5 cita com aspas retas. Dobrar os DOIS lados preserva a prova: o
# span devolvido é sempre o texto original do documento.
_GLIFOS_EQUIVALENTES = {
    "“": '"',  # aspas duplas curvas (abertura)
    "”": '"',  # aspas duplas curvas (fechamento)
    "„": '"',  # aspas duplas baixas
    "«": '"',  # aspas angulares (abertura)
    "»": '"',  # aspas angulares (fechamento)
    "‘": "'",  # aspas simples curvas (abertura)  # noqa: RUF001
    "’": "'",  # aspas simples curvas (fechamento)  # noqa: RUF001
    "‚": "'",  # aspas simples baixas  # noqa: RUF001
    "–": "-",  # meia-risca (en dash)  # noqa: RUF001
    "—": "-",  # travessão (em dash)
    "º": "o",  # ordinal masculino — caso real 1538216: doc 'parágrafo 1o',
    "ª": "a",  # modelo cita '1º' (e vice-versa)
}


def _normalizar_com_mapa(texto: str) -> tuple[str, list[int]]:
    """Remove marcação, whitespace e dobra glifos, com offset ORIGINAL por char.

    Whitespace some POR COMPLETO (não é colapsado): o markdown da Etapa 5
    insere quebras e espaços onde o PDF quebra linha, marca negrito ou tem
    kerning — caso real do e2e de 2026-07-12: '(“ **Aquisição** ”)' citado
    pelo modelo como '("Aquisição")'. A classe de equivalência de "mesmo
    texto" ignora espaçamento; o mapa permite recuperar o span verbatim do
    documento, então a citação gravada continua sendo texto literal.
    """
    dentro_de_tag = bytearray(len(texto))
    for padrao in (_TAGS_HTML, _LINK_MARKDOWN, _ENUMERADOR, _CODESPAN_BULLET):
        for trecho_marcado in padrao.finditer(texto):
            for posicao in range(trecho_marcado.start(), trecho_marcado.end()):
                dentro_de_tag[posicao] = 1
    for entidade in _ENTIDADE_AMP.finditer(texto):
        for posicao in range(entidade.start(1), entidade.end(1)):
            dentro_de_tag[posicao] = 1  # o '&' fica; o 'amp;' some
    chars: list[str] = []
    mapa: list[int] = []
    for offset, char in enumerate(texto):
        if dentro_de_tag[offset] or char in _MARCACAO_MARKDOWN or char.isspace():
            continue
        if char in ",;:!?…" or (
            char == "."
            and not (
                0 < offset < len(texto) - 1
                and texto[offset - 1].isdigit()
                and texto[offset + 1].isdigit()
            )
        ):
            # Pontuação some do espaço de COMPARAÇÃO — caso real do piloto da
            # Etapa 8 (2026-07-13): o Whisper transcreve "Então, eu acho que"
            # e o modelo cita "então eu acho que" — a pontuação de ASR é
            # decoração da transcrição, não conteúdo. Ponto ENTRE DÍGITOS fica
            # ('42.8', '1.500'): aí é conteúdo numérico. O span devolvido é
            # sempre o original, pontuação incluída.
            continue
        if "" <= char <= "":
            # Área privada do Unicode: glifo de fonte (bullet Wingdings do
            # docling, caso real 1467295) — nunca é conteúdo textual.
            continue
        if char == "-":
            solto = (
                offset == 0
                or texto[offset - 1].isspace()
                or offset + 1 == len(texto)
                or texto[offset + 1].isspace()
            )
            entre_letras = (
                0 < offset < len(texto) - 1
                and texto[offset - 1].isalpha()
                and texto[offset + 1].isalpha()
            )
            if solto or entre_letras:
                # Traço SOLTO (vizinho de whitespace): item de lista
                # ';\n- Uma opção' (1533419) ou hífen na quebra de linha
                # 'com -\nsuporte' (1460586). Hífen ENTRE LETRAS: composto
                # que o parse perdeu na quebra ('econômico-financeiras' vs
                # 'econômicofinanceiras', 1426830) ou que o modelo grafou
                # ('Data-Limite' vs 'Data Limite', 1418285). Dígitos ficam:
                # '45,0-47,0', '20-B' e sinais negativos são conteúdo.
                continue
        equivalente = _GLIFOS_EQUIVALENTES.get(char, char)
        # Caixa alta some do espaço de COMPARAÇÃO — caso real do piloto da
        # Etapa 8 (2026-07-13): a fala é "E eu diria que ao longo de 26..."
        # e o modelo cita "e eu diria..." (rebaixa a maiúscula da fronteira
        # de frase ao citar do meio). Só quando lower() preserva o tamanho
        # (İ→i̇ dobraria e quebraria o mapa de offsets); a prova devolvida é
        # sempre o span original, com a caixa do documento.
        minusculo = equivalente.lower()
        chars.append(minusculo if len(minusculo) == 1 else equivalente)
        mapa.append(offset)
    return "".join(chars), mapa


# Pontuação que o modelo acrescenta ao ENCERRAR a citação numa fronteira de
# frase — casos reais do e2e de 2026-07-12: '...condições.' citado onde o
# documento segue '...condições, que incluem...'; e '...Grosso."' (ponto
# DENTRO das aspas, estilo americano) onde o documento tem '...Grosso".'.
# Descartar o rabo de pontuação/aspas da citação só ENCURTA a prova; o span
# devolvido segue literal. (Aspas já chegam dobradas para ASCII aqui.)
_PONTUACAO_TERMINAL = ".,;:!?…\"'"


def localizar_span(texto: str, citacao: str) -> tuple[int, int]:
    """Acha a citação literal e devolve o span (início, fim) no texto ORIGINAL.

    Fallback normalizado (whitespace colapsado, marcação markdown ignorada,
    glifos tipográficos dobrados, pontuação terminal descartada): o parse dos
    documentos e o teclado do modelo divergem nesses detalhes. Qualquer coisa
    além (paráfrase, tradução, "correção") é rejeitada: a citação é a prova.
    """
    citacao = citacao.strip()
    if not citacao:
        raise TrechoNaoEncontrado("citação vazia")
    inicio = texto.find(citacao)
    if inicio >= 0:
        return inicio, inicio + len(citacao)

    alvo, _ = _normalizar_com_mapa(citacao)
    normalizado, mapa = _normalizar_com_mapa(texto)
    posicao = normalizado.find(alvo) if alvo else -1
    if posicao < 0 and alvo:
        aparado = alvo.rstrip(_PONTUACAO_TERMINAL).rstrip()
        if aparado != alvo and aparado:
            alvo = aparado
            posicao = normalizado.find(alvo)
    if posicao < 0:
        # Citação INTEIRA no erro: a carta é o insumo da perícia (o corte em
        # 120 chars cegou 6 dos 13 diagnósticos do piloto de 2026-07-12).
        raise TrechoNaoEncontrado(f"citação não está no texto: {citacao!r}")
    return mapa[posicao], mapa[posicao + len(alvo) - 1] + 1
