"""Extração de Fato Relevante (Etapa 6): Claude + citação verificável + retry.

Fluxo de UMA passada: chamada com structured outputs (o SDK valida a resposta
contra `RespostaFR` por construção) → o CÓDIGO localiza a citação literal no
texto vigente e deriva a página dos offsets (§14: LLM nunca informa página).
Citação que não existe no documento é falha de validação: retry 1x e depois
`ExtracaoInvalida` — quem chama (o job) abre a carta na DLQ (§14). O custo em
tokens conta TODAS as tentativas: dinheiro gasto não some do registro.

Versionamento (§7.4): a régua é (prompt, modelo) — `versao_pipeline()` nomeia
os dois; mudar o texto do prompt exige incrementar VERSAO_PROMPT_FR, e mudar
campo dos contratos exige incrementar SCHEMA_VERSAO_FR.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

import anthropic
import pydantic

from extraction.schemas import ExtracaoFatoRelevante, RespostaFR, Trecho

SCHEMA_TYPE_FR = "fato_relevante"
SCHEMA_VERSAO_FR = 1
VERSAO_PROMPT_FR = "fr-v1"
TENTATIVAS = 2  # §14: falha de validação → retry 1x → DLQ
MAX_TOKENS_RESPOSTA = 8192  # payload é pequeno; a folga cobre o thinking adaptativo

# Prompt v1 (2026-07-11), calibrado na Fase 0 com 12 FRs reais: documentos são
# bilíngues (PT + EN no mesmo PDF), o rotineiro domina (~65% "outro") e docs
# roteados por OCR podem ter ruído — daí as três instruções finais.
PROMPT_FR_V1 = """\
Você é um analista buy-side sênior que cobre empresas listadas da B3. Leia o \
Fato Relevante fornecido e extraia os campos pedidos, em português.

tipo_evento — escolha exatamente um:
- ma: fusão, aquisição, incorporação, cisão, combinação de negócios, OPA, \
compra/venda de participação relevante
- guidance: divulgação, alteração, reafirmação ou retirada de projeções \
financeiras ou operacionais
- rj: recuperação judicial ou extrajudicial, falência ou reestruturação de \
dívida — da companhia, de controladas ou de investidas relevantes
- executivo: renúncia, destituição, eleição ou substituição de \
executivos-chave (CEO, CFO, DRI) ou de membros do conselho
- auditor: troca de auditor independente; parecer com ressalva, ênfase ou \
abstenção
- investigacao: investigação, inquérito, processo sancionador, acordo de \
leniência ou desdobramento judicial/regulatório relevante
- outro: qualquer outro tema (dividendos/JCP, recompra de ações, debêntures, \
formador de mercado, contratos, atualizações operacionais)

materialidade.nivel:
- alta: tende a alterar a tese de investimento ou o preço (M&A relevante, RJ, \
guidance novo/alterado/retirado, saída de CEO/CFO, investigação grave)
- media: relevante para acompanhamento, sem alterar a tese de imediato
- baixa: rotineiro ou administrativo (JCP/dividendos regulares, recompra \
pequena, formador de mercado)
materialidade.justificativa: uma frase objetiva.

resumo: 1 a 3 frases factuais em português (o quê, quem, números-chave).

entidades: empresas e pessoas centrais do evento, com os nomes como aparecem \
no texto.

trecho_chave: copie do texto a passagem de 1 a 3 frases contíguas que melhor \
sustenta tipo_evento e materialidade. A cópia deve ser LITERAL, caractere por \
caractere, incluindo pontuação e formatação — não traduza, não parafraseie, \
não corrija erros do documento.

Regras finais:
- Muitos documentos trazem a versão em inglês depois da portuguesa: use \
somente a parte em português.
- Se houver ruído de OCR, escolha o trecho_chave em uma parte limpa do texto.
- Classifique pelo evento principal do documento, não por temas citados de \
passagem.\
"""


class TrechoNaoEncontrado(Exception):
    """A citação do modelo não existe no texto vigente — falha de validação."""


class ExtracaoInvalida(Exception):
    """Duas tentativas falharam a validação — o documento vira carta na DLQ.

    Carrega os tokens consumidos: dinheiro gasto em tentativa perdida também
    entra no custo_llm do pipeline_runs (nada some do registro).
    """

    def __init__(self, mensagem: str, *, tokens_entrada: int = 0, tokens_saida: int = 0) -> None:
        super().__init__(mensagem)
        self.tokens_entrada = tokens_entrada
        self.tokens_saida = tokens_saida


@dataclass(frozen=True)
class RespostaComUso:
    resposta: RespostaFR
    tokens_entrada: int
    tokens_saida: int


@dataclass(frozen=True)
class ResultadoExtracao:
    extracao: ExtracaoFatoRelevante
    tokens_entrada: int  # soma de todas as tentativas (custo real)
    tokens_saida: int


def versao_pipeline(modelo: str) -> str:
    """§7.4: modelo fixado + prompt nomeado — nada muda de régua sem trocar isto."""
    return f"{VERSAO_PROMPT_FR}/{modelo}"


def _pagina_do_offset(paginas: list[dict[str, int]], offset: int) -> int:
    for pagina in paginas:
        if pagina["inicio"] <= offset < pagina["fim"]:
            return pagina["pagina"]
    return paginas[-1]["pagina"]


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
        chars.append(_GLIFOS_EQUIVALENTES.get(char, char))
        mapa.append(offset)
    return "".join(chars), mapa


# Pontuação que o modelo acrescenta ao ENCERRAR a citação numa fronteira de
# frase — casos reais do e2e de 2026-07-12: '...condições.' citado onde o
# documento segue '...condições, que incluem...'; e '...Grosso."' (ponto
# DENTRO das aspas, estilo americano) onde o documento tem '...Grosso".'.
# Descartar o rabo de pontuação/aspas da citação só ENCURTA a prova; o span
# devolvido segue literal. (Aspas já chegam dobradas para ASCII aqui.)
_PONTUACAO_TERMINAL = ".,;:!?…\"'"


def localizar_trecho(texto: str, paginas: list[dict[str, int]], citacao: str) -> Trecho:
    """Acha a citação literal e deriva a página dos offsets.

    Fallback normalizado (whitespace colapsado, marcação markdown ignorada,
    glifos tipográficos dobrados, pontuação terminal descartada): o markdown
    da Etapa 5 e o teclado do modelo divergem nesses detalhes. O trecho
    devolvido é sempre o span ORIGINAL do documento. Qualquer coisa além
    (paráfrase, tradução, "correção") é rejeitada: a citação é a prova.
    """
    citacao = citacao.strip()
    if not citacao or not paginas:
        raise TrechoNaoEncontrado("citação vazia ou documento sem offsets de página")
    inicio = texto.find(citacao)
    if inicio >= 0:
        return Trecho(texto=citacao, pagina=_pagina_do_offset(paginas, inicio))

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
    inicio = mapa[posicao]
    fim = mapa[posicao + len(alvo) - 1] + 1
    return Trecho(texto=texto[inicio:fim], pagina=_pagina_do_offset(paginas, inicio))


def montar_extracao(
    resposta: RespostaFR, texto: str, paginas: list[dict[str, int]]
) -> ExtracaoFatoRelevante:
    trecho = localizar_trecho(texto, paginas, resposta.trecho_chave)
    return ExtracaoFatoRelevante(
        tipo_evento=resposta.tipo_evento,
        resumo=resposta.resumo,
        materialidade=resposta.materialidade,
        entidades=resposta.entidades,
        trecho_chave=trecho,
    )


def divergem(a: ExtracaoFatoRelevante, b: ExtracaoFatoRelevante) -> bool:
    """Critério v0 da dupla passada (§6.5): só os campos de leitura fechada.

    resumo/entidades variam por natureza entre passadas (texto livre) — usá-los
    marcaria tudo divergente e a fila de revisão viraria ruído.
    """
    return a.tipo_evento != b.tipo_evento or a.materialidade.nivel != b.materialidade.nivel


def extrair_fato_relevante(
    chamar: Callable[[], RespostaComUso], texto: str, paginas: list[dict[str, int]]
) -> ResultadoExtracao:
    """Uma passada com retry 1x; os testes injetam `chamar`, o job usa a API real."""
    entrada = saida = 0
    ultima_falha: Exception | None = None
    for _ in range(TENTATIVAS):
        try:
            resposta = chamar()
        except pydantic.ValidationError as excecao:
            ultima_falha = excecao
            continue
        entrada += resposta.tokens_entrada
        saida += resposta.tokens_saida
        try:
            extracao = montar_extracao(resposta.resposta, texto, paginas)
        except TrechoNaoEncontrado as excecao:
            ultima_falha = excecao
            continue
        return ResultadoExtracao(extracao, entrada, saida)
    raise ExtracaoInvalida(
        str(ultima_falha), tokens_entrada=entrada, tokens_saida=saida
    ) from ultima_falha


def chamador_api(
    cliente: anthropic.Anthropic, modelo: str, texto: str
) -> Callable[[], RespostaComUso]:
    """Fábrica da chamada real: structured outputs validam `RespostaFR` na borda."""

    def chamar() -> RespostaComUso:
        resposta = cliente.messages.parse(
            model=modelo,
            max_tokens=MAX_TOKENS_RESPOSTA,
            system=PROMPT_FR_V1,
            messages=[{"role": "user", "content": texto}],
            output_format=RespostaFR,
        )
        if resposta.parsed_output is None:
            raise ExtracaoInvalida(f"resposta sem payload estruturado ({resposta.stop_reason})")
        return RespostaComUso(
            resposta=resposta.parsed_output,
            tokens_entrada=resposta.usage.input_tokens,
            tokens_saida=resposta.usage.output_tokens,
        )

    return chamar
