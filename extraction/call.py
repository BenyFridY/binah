"""Extração de call transcrita (Etapa 8) — a parte que é CÓDIGO, não LLM.

Tudo aqui é determinístico (§14: LLM nunca faz trabalho que código faz
melhor): tipo do evento vem do TÍTULO, fonte degradada vem da DIARIZAÇÃO,
timestamp da citação vem dos SEGMENTS, e a divergência entre passadas é
comparação de campos. O prompt com a rubrica ancorada (§7.2) entra neste
módulo quando o Beny aprovar a rubrica v1 — `versao_pipeline` nomeia
prompt+modelo (§7.4) e muda junto com ela.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import anthropic
import pydantic

from extraction.citacao import TrechoNaoEncontrado, localizar_span
from extraction.fato_relevante import TENTATIVAS, ExtracaoInvalida
from extraction.schemas import (
    AvaliacaoDimensao,
    AvaliacaoDimensaoLocalizada,
    ExtracaoCall,
    GuidanceCallLocalizado,
    ParQALocalizado,
    RedFlagCandidataLocalizada,
    RespostaCall,
    TomSpeakerLocalizado,
    TrechoCall,
)

SCHEMA_TYPE_CALL = "call"
SCHEMA_VERSAO_CALL = 1
VERSAO_PROMPT_CALL = "call-v1"
# Resposta de call é grande (participantes + Q&A inteiro + tom + trechos) e o
# thinking adaptativo consome do MESMO orçamento — 16384 estourou no piloto
# real (Direcional 4T25, 84min) e 32768 estourou no eval do golden (JSON
# truncado, 2026-07-13). O teto alto não custa nada quando não é usado;
# estourar custa a chamada inteira.
MAX_TOKENS_RESPOSTA_CALL = 65536

# Prompt call-v1 = rubrica v1.1, VALIDADA pelo Beny em 2026-07-13 após
# pesquisa de literatura (Loughran-McDonald 2011; Gow/Larcker/Zakolyukina JAR
# 2021; Larcker/Zakolyukina JAR 2012; EvasionBench 2026; Autorubric 2026).
# Âncoras 100% reais das nossas 54 calls, em TODOS os níveis (anti-tendência-
# central), avaliação POR DIMENSÃO com evidência própria (anti-halo). Mudar
# QUALQUER trecho daqui é mudar a régua: incrementar VERSAO_PROMPT_CALL e
# re-pontuar o histórico (§7.4).
PROMPT_CALL_V1 = """\
Você é um analista buy-side sênior que cobre empresas listadas da B3. Você \
receberá a transcrição diarizada de uma teleconferência de resultados, uma \
fala por linha, no formato `[h:mm:ss] SPEAKER_XX: fala`. Extraia os campos \
pedidos, em português.

REGRA DE CITAÇÃO (vale para TODO campo `trecho`): copie a FALA literal, \
caractere por caractere — nunca inclua o prefixo `[tempo] SPEAKER_XX:`, não \
traduza, não parafraseie, não corrija erros de transcrição nem hesitações \
(elas são sinal, não ruído). O trecho é UMA passagem CONTÍGUA de 1 a 3 \
frases seguidas da mesma fala — NUNCA emende partes distantes com \
reticências (...), colchetes ou cortes: se duas partes importam, escolha a \
mais forte. Não omita nem "arrume" palavra alguma dentro da passagem — \
conectivos ("mas", "também", "então") e repetições fazem parte da cópia.

participantes: os porta-vozes DA EMPRESA (CEO, CFO, VPs, RI...), mapeados da \
abertura ("estão presentes o senhor X, diretor-presidente...") e das trocas \
de palavra ("passo a palavra ao Y", "obrigado, Z"). Operador de call e \
analistas de bancos NÃO entram. speaker_label = o rótulo SPEAKER_XX da voz \
correspondente quando você conseguir amarrar; senão null.

guidances: projeções e metas declaradas pela empresa (formais ou informais): \
metrica, valor COMO DITO ("550 milhões", "crescer dois dígitos"), prazo se \
houver, trecho.

qa: um item por par pergunta-resposta da sessão de Q&A. pergunta = resumo em \
uma frase; tema = 1-3 palavras (ex.: "margem", "geração de caixa", \
"alavancagem"); trecho = a passagem literal da RESPOSTA que melhor revela o \
tipo. Julgue resposta_tipo contra o NÚCLEO da pergunta: núcleo quantitativo \
("quanto?") pede número; núcleo causal ("por quê?") pede mecanismo. ATENÇÃO: \
hedging NÃO rebaixa o tipo — "esperamos ficar em torno de X" é resposta \
DIRETA, apesar da cautela (confundir cautela com evasão é o erro mais comum).
- direta: aborda o núcleo com conteúdo próprio (dado, mecanismo ou posição \
clara). Ex. real: perguntado sobre impacto caixa da compra de terrenos → "a \
exposição de caixa na compra de terrenos tem sido mínima [...] foram mais ou \
menos 90 milhões de reais".
- parcial: responde parte do núcleo; recusa ou contorna o resto (recusa \
explícita conta como parcial quando vem com conteúdo real no que sobra; \
núcleo quantitativo respondido só com direção qualitativa também é parcial). \
Ex. real: perguntado sobre alavancagem+capex+dividendo → "A gente não dá \
guidance mais de alavancagem nem de dividendo. O CapEx a gente deu guidance, \
então o CapEx para esse ano é 550 milhões".
- evasiva: o núcleo não é abordado. As três formas clássicas: RECUSA ("não \
abrimos esse número"), INCAPACIDADE ("não tenho esse dado aqui agora") e \
ADIAMENTO ("levamos offline", "divulgaremos em momento oportuno") — qualquer \
uma sem conteúdo substituto, ou generalidade circular que não usa nada da \
pergunta. Ex. real: perguntado o que farão com o potencial construtivo \
comprado → "estudos e briefing daquilo que faria sentido [...] em momento \
oportuno, a gente vai divulgar".

tom_por_speaker: UM item por porta-voz da empresa que fala substancialmente \
(operador e analistas nunca). Avalie a call INTEIRA do speaker (frase \
isolada não define nível), pelas palavras ditas. As escalas são MEDIDAS \
descritivas, não notas morais. Para CADA dimensão: nota + justificativa \
(1-2 frases) + trecho que sustenta AQUELA dimensão. Avalie cada dimensão de \
forma INDEPENDENTE — a nota de uma não pode contaminar a outra (um speaker \
muito confiante pode ser pouco específico; um muito hedgeado pode responder \
tudo). Prefira trechos DIFERENTES para dimensões diferentes. Use 1 e 5 sem \
medo quando as âncoras baterem: a escala não é curva de sino.

confianca — compromisso do speaker com as próprias afirmações. Marcadores \
de nível alto: "vamos", "com certeza", "sem dúvida", "temos convicção", \
"está contratado". Indicadores de nível baixo: apelo a conhecimento geral \
("como todos sabem"), culpa só em fatores externos, emoção positiva \
exagerada sem número que a sustente, sumiço da primeira pessoa.
1 = defensivo/acuado: evita qualquer compromisso, respostas curtas e \
protetivas, atribui resultados só a fatores externos.
2 = cauteloso-defensivo: reconhece dificuldade repetidamente e se apoia em \
qualidades genéricas, sem plano concreto. Âncora real: "o cenário tem sido \
bastante desafiador [...] o ano de 2025 é bastante desafiador [...] mas eu \
acho que a nossa multicanalidade, a nossa expertise..."
3 = equilibrado: reconhece a dificuldade E aponta caminho concreto. Âncora: \
"é um momento delicado, difícil de se incrementar VSO, mas a gente vê \
especialmente no segmento do Casa Verde Amarela oportunidades bastante \
interessantes".
4 = confiante: afirmação positiva justificada por mecanismo, sem superlativo \
nem juramento. Âncora: "Mais uma vez a gente teve um trimestre sólido, o \
resultado de uma execução bastante consistente da nossa estratégia de \
crescimento com eficiência."
5 = assertivo-comprometido: convicção explícita, nega dúvida, assume \
compromisso público. Âncora: "não tem a menor dúvida [...] superar 25 não \
tem absolutamente nenhum pushback aqui do nosso lado".

hedging — densidade de qualificadores. Marcadores: "esperamos", \
"acreditamos", "pode ser", "talvez", "eventualmente", "aproximadamente", \
"a depender", "se as condições permitirem", "a gente imagina", \
"possivelmente", "tende a", "deve" (no sentido de provável). A densidade \
DESSES marcadores na fala é o núcleo da dimensão.
1 = categórico, sem qualificadores. Âncora: "A gente repassa quase 80, 85% \
do que a gente vende na planta. Então o fluxo de caixa é dado. Depois que \
você vendeu e repassou, basta construir."
2 = qualificador pontual em tema específico; resto categórico. Âncora: "a \
gente tem operado com margens bastante saudáveis [...] não tem nenhum \
impacto, nenhuma perspectiva de continuidade de ajuste na REF para baixo, \
pelo contrário, deve ficar nesse patamar".
3 = condicionais técnicos com mecanismo explicado (o "se" tem causa \
nomeada). Âncora: "existe um possível menor incremento de preço [...] mas \
por outro lado é provável que [...] deveria vir desde que haja um \
correspondente aumento de VSO".
4 = qualificadores frequentes; compromissos sistematicamente amortecidos. \
Âncora: "o CapEx do ano que vem a gente ainda vai ver, mas depende das \
obras [...] a gente deve ter um CAPEX ou um pouco menor [...] considerando \
uma possível queda maior da taxa de juros [...] nós estamos reavaliando a \
possibilidade de payout".
5 = quase toda frase condicionada; nada é prometido. Âncora: "está um pouco \
cedo para a gente comentar [...] muita coisa que pode mudar [...] vai \
depender muito da dinâmica [...] a gente vai precisar acompanhar".

evasao — o speaker responde o que os analistas perguntam? (padrão no Q&A \
inteiro; lembre: hedging não é evasão).
1 = responde diretamente, com dado quando pedido. Âncora: perguntado \
impacto caixa dos terrenos → "a exposição de caixa na compra de terrenos \
[...] tem sido mínima [...] foram mais ou menos 90 milhões de reais".
2 = responde o essencial; contorna só detalhe menor. Âncora: "Eu prefiro \
não abrir muito regiões que a gente tem priorizado aqui nesse momento, mas \
o que eu posso dizer é o seguinte, onde a VSO subir mais, nós vamos lançar \
mais."
3 = recusa explícita de parte das perguntas, compensada com conteúdo real \
no resto. Âncora: "A gente não dá guidance mais de alavancagem nem de \
dividendo. O CapEx a gente deu guidance, então o CapEx para esse ano é 550 \
milhões."
4 = responde "ao redor": discurso que tangencia sem abordar o específico. \
Âncora: perguntado expectativa de geração de caixa → "vai depender muito do \
cenário do mercado [...] precipitado dizer qualquer questão a respeito de \
perspectivas [...] a gente pretende continuar trabalhando com as mesmas \
práticas [...] de forma macro, sem entrar em números".
5 = desvia sistematicamente: recusa, incapacidade ou adiamento sem \
substituto. Âncora: perguntado o que farão com o potencial construtivo → \
"estudos e briefing daquilo que faria sentido [...] em momento oportuno, a \
gente vai divulgar". Caso extremo (adiamento): "André, se você quiser falar \
com a gente offline, a gente responde suas perguntas aqui no offline."

especificidade — números vs adjetivos (management confiante dá números; \
management em apuro dá adjetivos):
1 = só adjetivos e generalidades; pedido de número respondido sem número. \
Âncora: "são várias moving parts, até é difícil comentar o principal \
impacto, acho que é um pouco de tudo que você comentou".
2 = direção qualitativa clara, sem quantificar. Âncora: "A gente quer \
manter o nosso pace de olhar oportunidades, a gente sempre está olhando \
oportunidades com cautela, mas mantendo a nossa capacidade e diligência de \
manter o nosso endividamento sob controle."
3 = itens concretos nomeados e direção clara, números esparsos. Âncora: "a \
parte de compensadores síncronos vem melhorando bastante, entrada de \
pedidos bastante saudável [...] já construindo uma boa carteira".
4 = números nos pontos principais, sem amarrar as pontas numa conta. \
Âncora: "a nossa dívida líquida fechou o trimestre em 533 milhões de reais \
[...] mais de 2 bi de caixa, na verdade quase 2.200, crescendo 35% [...] \
uma dívida muito longa, 64 meses de prazo médio".
5 = números verificáveis encadeados numa conta que o analista consegue \
refazer. Âncora: "considerando o percentual de avanço médio das nossas \
obras um pouco acima de 40% [...] um aumento de mais ou menos 1% na VSO \
trimestral significa praticamente 100 milhões de geração de caixa a mais \
no ano".

mencoes_alavancagem: trechos literais onde a EMPRESA fala de dívida, \
alavancagem, refinanciamento ou covenants (lista vazia se não houver).

red_flags_candidatas: só com evidência clara no texto (lista vazia é a \
norma); tipo restrito ao enum; justificativa objetiva + trecho.

Call em inglês: aplique a MESMA rubrica (as âncoras são em português — \
avalie o comportamento equivalente em inglês); resumos, temas e \
justificativas em português; trechos SEMPRE no idioma original da fala.\
"""

# Call de resultados tem operador + ≥2 executivos + analistas: nas 50 calls
# limpas do corpus a diarização acha 8-16 vozes. Menos de 6 é faixa de
# tradução simultânea (Vale: 2-3 vozes de intérprete cobrem CEO+CFO+VPs) ou
# diarização colapsada (Iguatemi 4T24: 1 voz com ~98% da fala) — o tom medido
# não seria do executivo. Achado real da Fase 0 de 2026-07-13.
MINIMO_VOZES_CALL = 6

# §7.2 self-consistency: |Δdim| ≥ 2 é leitura instável da régua (Δ=1 é ruído
# esperado de escala ordinal); ≥1/3 dos pares de Q&A mudando de tipo idem.
DELTA_DIM_INCERTO = 2
FRACAO_QA_INCERTO = 1 / 3

# Os 4 formatos reais de trimestre em título (§15.10): 1T25, 3T24 (pt);
# Q1 2026, 1Q26, Q4 25 (en). 4º trimestre cobre o ano fechado → call anual
# (§7.3: comparar tom preferencialmente com o mesmo tipo de evento).
_TRIMESTRE_TITULO = re.compile(r"\b([1-4])T\d{2}\b|\b([1-4])Q\s?\d{2,4}\b|\bQ([1-4])\s?\d{2,4}\b")


def derivar_event_type(titulo: str | None) -> str:
    """tri | anual | extraordinaria — do título, por código (§12.2)."""
    encontrado = _TRIMESTRE_TITULO.search(titulo or "")
    if encontrado is None:
        return "extraordinaria"
    trimestre = next(g for g in encontrado.groups() if g)
    return "anual" if trimestre == "4" else "tri"


def tom_fonte_degradada(segments: list[dict[str, Any]]) -> bool:
    """Menos de MINIMO_VOZES_CALL vozes distintas na diarização → tom degradado."""
    vozes = {s.get("speaker") for s in segments if s.get("speaker")}
    return len(vozes) < MINIMO_VOZES_CALL


_ULTIMA_PALAVRA = re.compile(r"(\S+?)[.…]*\s*$")
_PRIMEIRA_PALAVRA = re.compile(r"^(\S+)(\s*)")
_RETICENCIAS_FINAIS = re.compile(r"(?:\.{2,}|…)\s*$")


def _texto_busca_segments(segments: list[dict[str, Any]]) -> tuple[str, list[int]]:
    """Espaço de busca tolerante aos artefatos de FRONTEIRA de segment do ASR.

    Dois modos reais do piloto de 2026-07-13 (Direcional 4T25): (a) gagueira —
    o falante repete a palavra da fronteira ("...do ponto de vista de" | "de
    capacidade...") e o alinhamento preserva as duas; (b) pausa — o Whisper
    encerra o segment com reticências decorativas ("proveniente dessa..." |
    "parceria..."). O modelo cita a fala como se ouve, sem os artefatos; aqui
    eles não entram no espaço de busca. O mapa devolve o offset ORIGINAL de
    cada char, então a prova gravada é o texto verbatim do transcript —
    gagueira e reticências incluídas.
    """
    busca: list[str] = []
    mapa: list[int] = []
    offset_original = 0
    anterior: str | None = None
    for segmento in segments:
        parte = segmento["texto"]
        if not parte:
            continue
        pular = 0
        if anterior is not None:
            ultima = _ULTIMA_PALAVRA.search(anterior)
            primeira = _PRIMEIRA_PALAVRA.match(parte)
            if ultima and primeira and ultima.group(1).casefold() == primeira.group(1).casefold():
                pular = primeira.end()  # a palavra repetida + espaço que a segue
        reticencias = _RETICENCIAS_FINAIS.search(parte)
        fim_util = reticencias.start() if reticencias else len(parte)
        for indice, char in enumerate(parte + "\n"):
            if indice >= pular and (indice < fim_util or indice >= len(parte)):
                busca.append(char)
                mapa.append(offset_original + indice)
        offset_original += len(parte) + 1
        anterior = parte
    if busca and busca[-1] == "\n":  # o join original não tem "\n" final
        busca.pop()
        mapa.pop()
    return "".join(busca), mapa


def localizar_trecho_call(texto: str, segments: list[dict[str, Any]], citacao: str) -> TrechoCall:
    """Citação literal → span no texto do transcript → timestamp do segment.

    O texto do transcript é "\\n".join dos segments não-vazios (contrato de
    parsing.transcrever_calls.importar_resultado); o timestamp vem do segment
    onde o span COMEÇA, por offsets acumulados. Citação que atravessa a
    fronteira de segments ancora no primeiro — é onde a fala começa no áudio.
    Fallback: citação sem os artefatos de fronteira do ASR (gagueira
    duplicada, reticências de pausa) casa no espaço de busca colapsado
    (_texto_busca_segments).
    """
    try:
        inicio, fim = localizar_span(texto, citacao)
    except TrechoNaoEncontrado:
        texto_busca, mapa = _texto_busca_segments(segments)
        inicio_busca, fim_busca = localizar_span(texto_busca, citacao)
        inicio, fim = mapa[inicio_busca], mapa[fim_busca - 1] + 1
    acumulado = 0
    for segmento in segments:
        parte = segmento["texto"]
        if not parte:
            continue  # segment vazio não entra no texto (mesmo filtro do import)
        if inicio < acumulado + len(parte):
            return TrechoCall(
                texto=texto[inicio:fim], timestamp_inicio_seg=float(segmento["inicio"])
            )
        acumulado += len(parte) + 1  # +1 do "\n" separador
    raise AssertionError("span localizado fora dos segments — texto e segments divergem")


def _localizar_dimensao(
    avaliacao: AvaliacaoDimensao, achar: Callable[[str], TrechoCall]
) -> AvaliacaoDimensaoLocalizada:
    return AvaliacaoDimensaoLocalizada(
        nota=avaliacao.nota,
        justificativa=avaliacao.justificativa,
        trecho=achar(avaliacao.trecho),
    )


def montar_extracao_call(
    resposta: RespostaCall, texto: str, segments: list[dict[str, Any]]
) -> ExtracaoCall:
    """Valida TODA citação da resposta contra o transcript e deriva timestamps.

    Qualquer trecho inventado levanta TrechoNaoEncontrado — quem chama trata
    como falha de validação (§14: retry 1x → DLQ).
    """

    def achar(citacao: str) -> TrechoCall:
        return localizar_trecho_call(texto, segments, citacao)

    return ExtracaoCall(
        participantes=resposta.participantes,
        guidances=[
            GuidanceCallLocalizado(
                metrica=g.metrica, valor=g.valor, prazo=g.prazo, trecho=achar(g.trecho)
            )
            for g in resposta.guidances
        ],
        qa=[
            ParQALocalizado(
                pergunta=q.pergunta,
                tema=q.tema,
                resposta_tipo=q.resposta_tipo,
                trecho=achar(q.trecho),
            )
            for q in resposta.qa
        ],
        tom_por_speaker=[
            TomSpeakerLocalizado(
                speaker_label=t.speaker_label,
                confianca=_localizar_dimensao(t.confianca, achar),
                hedging=_localizar_dimensao(t.hedging, achar),
                evasao=_localizar_dimensao(t.evasao, achar),
                especificidade=_localizar_dimensao(t.especificidade, achar),
            )
            for t in resposta.tom_por_speaker
        ],
        mencoes_alavancagem=[achar(m) for m in resposta.mencoes_alavancagem],
        red_flags_candidatas=[
            RedFlagCandidataLocalizada(
                tipo=r.tipo, justificativa=r.justificativa, trecho=achar(r.trecho)
            )
            for r in resposta.red_flags_candidatas
        ],
    )


@dataclass(frozen=True)
class DivergenciaTom:
    """Resultado da self-consistency entre as duas passadas (§7.2)."""

    divergente: bool
    speakers_incertos: frozenset[str]
    qa_divergente: bool  # a LEITURA do Q&A mudou → todo score da call é incerto


def divergem_call(a: RespostaCall, b: RespostaCall) -> DivergenciaTom:
    """Leituras instáveis entre passadas, por CÓDIGO: |Δdim| ≥ 2 em qualquer
    dimensão do speaker OU resposta_tipo diferente em ≥1/3 dos pares de Q&A.
    Speaker/par presente numa passada só também é instabilidade."""
    dims_a = {t.speaker_label: t for t in a.tom_por_speaker}
    dims_b = {t.speaker_label: t for t in b.tom_por_speaker}
    incertos = set(dims_a.keys() ^ dims_b.keys())
    for speaker in dims_a.keys() & dims_b.keys():
        tom_a, tom_b = dims_a[speaker], dims_b[speaker]
        deltas = (
            abs(tom_a.confianca.nota - tom_b.confianca.nota),
            abs(tom_a.hedging.nota - tom_b.hedging.nota),
            abs(tom_a.evasao.nota - tom_b.evasao.nota),
            abs(tom_a.especificidade.nota - tom_b.especificidade.nota),
        )
        if max(deltas) >= DELTA_DIM_INCERTO:
            incertos.add(speaker)

    qa_divergente = False
    total_pares = max(len(a.qa), len(b.qa))
    if total_pares:
        diferentes = abs(len(a.qa) - len(b.qa)) + sum(
            1
            for par_a, par_b in zip(a.qa, b.qa, strict=False)
            if par_a.resposta_tipo != par_b.resposta_tipo
        )
        qa_divergente = diferentes / total_pares >= FRACAO_QA_INCERTO

    return DivergenciaTom(
        divergente=bool(incertos) or qa_divergente,
        speakers_incertos=frozenset(incertos),
        qa_divergente=qa_divergente,
    )


def versao_pipeline_call(modelo: str) -> str:
    """§7.4: prompt nomeado + modelo fixado — nada muda de régua sem trocar isto."""
    return f"{VERSAO_PROMPT_CALL}/{modelo}"


def formatar_transcript_prompt(segments: list[dict[str, Any]]) -> str:
    """O transcript como o LLM vê: `[h:mm:ss] SPEAKER_XX: fala` por segment.

    O prefixo é navegação (o prompt manda citar só a FALA, verbatim); a
    validação da citação roda contra o texto CRU do transcript, nunca contra
    esta visão formatada.
    """

    def hms(segundos: float) -> str:
        minutos, seg = divmod(int(segundos), 60)
        horas, minutos = divmod(minutos, 60)
        return f"{horas}:{minutos:02d}:{seg:02d}" if horas else f"{minutos:02d}:{seg:02d}"

    return "\n".join(
        f"[{hms(s['inicio'])}] {s.get('speaker') or '???'}: {s['texto']}"
        for s in segments
        if s["texto"]
    )


@dataclass(frozen=True)
class RespostaCallComUso:
    resposta: RespostaCall
    tokens_entrada: int
    tokens_saida: int


@dataclass(frozen=True)
class ResultadoExtracaoCall:
    """Uma passada validada: a resposta crua (p/ divergência) e o payload
    localizado (p/ gravação), com o custo real de todas as tentativas."""

    resposta: RespostaCall
    extracao: ExtracaoCall
    tokens_entrada: int
    tokens_saida: int


def extrair_call(
    chamar: Callable[[str | None], RespostaCallComUso],
    texto: str,
    segments: list[dict[str, Any]],
) -> ResultadoExtracaoCall:
    """Uma passada com retry 1x (§14) — retry COM FEEDBACK, não cego.

    Piloto real de 2026-07-13: uma resposta de call tem ~25 citações; sem
    saber qual foi rejeitada, a 2ª tentativa repete o erro (e custa ~US$ 0,50
    cada). `chamar(correcao)` recebe o motivo da falha anterior (None na 1ª).
    Os testes injetam `chamar`; o job usa a API real.
    """
    entrada = saida = 0
    ultima_falha: Exception | None = None
    correcao: str | None = None
    for _ in range(TENTATIVAS):
        try:
            resposta = chamar(correcao)
        except ExtracaoInvalida as excecao:
            # truncamento/sem payload: tokens JÁ gastos — conta e retenta (§14)
            entrada += excecao.tokens_entrada
            saida += excecao.tokens_saida
            ultima_falha = excecao
            correcao = str(excecao)
            continue
        except pydantic.ValidationError as excecao:
            ultima_falha = excecao
            correcao = f"a resposta anterior violou o schema: {excecao}"
            continue
        except anthropic.APIError as excecao:
            # erro de API no meio do retry: anexa o já-cobrado p/ o custo não sumir
            excecao.tokens_entrada = entrada  # type: ignore[attr-defined]
            excecao.tokens_saida = saida  # type: ignore[attr-defined]
            raise
        entrada += resposta.tokens_entrada
        saida += resposta.tokens_saida
        try:
            extracao = montar_extracao_call(resposta.resposta, texto, segments)
        except TrechoNaoEncontrado as excecao:
            ultima_falha = excecao
            correcao = str(excecao)
            continue
        return ResultadoExtracaoCall(resposta.resposta, extracao, entrada, saida)
    raise ExtracaoInvalida(
        str(ultima_falha), tokens_entrada=entrada, tokens_saida=saida
    ) from ultima_falha


def chamador_api_call(
    cliente: anthropic.Anthropic, modelo: str, transcript_formatado: str
) -> Callable[[str | None], RespostaCallComUso]:
    """Fábrica da chamada real: structured outputs validam `RespostaCall` na borda.

    `correcao` (retry com feedback) entra como segunda mensagem de usuário —
    o modelo corrige a citação rejeitada em vez de repetir o erro às cegas.
    """

    def chamar(correcao: str | None = None) -> RespostaCallComUso:
        mensagens: list[Any] = [{"role": "user", "content": transcript_formatado}]
        if correcao:
            mensagens.append(
                {
                    "role": "user",
                    "content": (
                        "ATENÇÃO — sua resposta anterior foi rejeitada pela validação: "
                        f"{correcao}\nRefaça a extração completa. Todo `trecho` deve ser "
                        "cópia caractere a caractere de UMA passagem contígua da "
                        "transcrição acima, sem omitir nem acrescentar palavras."
                    ),
                }
            )
        resposta = cliente.messages.parse(
            model=modelo,
            max_tokens=MAX_TOKENS_RESPOSTA_CALL,
            system=PROMPT_CALL_V1,
            messages=mensagens,
            output_format=RespostaCall,
            # teto de 64k excede a guarda de 10min do SDK p/ não-streaming;
            # o timeout explícito assume o risco (e derruba chamada travada)
            timeout=2400.0,
        )
        if resposta.parsed_output is None:
            raise ExtracaoInvalida(
                f"resposta sem payload estruturado ({resposta.stop_reason})",
                tokens_entrada=resposta.usage.input_tokens,
                tokens_saida=resposta.usage.output_tokens,
            )
        return RespostaCallComUso(
            resposta=resposta.parsed_output,
            tokens_entrada=resposta.usage.input_tokens,
            tokens_saida=resposta.usage.output_tokens,
        )

    return chamar


@dataclass(frozen=True)
class ToneScoreDerivado:
    """Uma linha de tone_scores derivada POR CÓDIGO da passada 1 (§12.2)."""

    speaker: str  # nome mapeado via participantes; senão o rótulo da diarização
    speaker_label: str
    dim_confianca: int
    dim_hedging: int
    dim_evasao: int
    dim_especificidade: int
    incerto: bool


def derivar_tone_scores(
    extracao_p1: ExtracaoCall, divergencia: DivergenciaTom
) -> list[ToneScoreDerivado]:
    """Dims da PASSADA 1; `incerto` marca a instabilidade entre passadas (§7.2):
    o speaker cujas dims oscilaram ≥2 OU a call inteira quando a leitura do
    Q&A mudou. Rótulo duplicado no tom_por_speaker: o primeiro vence (unique
    do banco protege de resto)."""
    nomes = {p.speaker_label: p.nome for p in extracao_p1.participantes if p.speaker_label}
    derivados: list[ToneScoreDerivado] = []
    vistos: set[str] = set()
    for tom in extracao_p1.tom_por_speaker:
        if tom.speaker_label in vistos:
            continue
        vistos.add(tom.speaker_label)
        derivados.append(
            ToneScoreDerivado(
                speaker=nomes.get(tom.speaker_label) or tom.speaker_label,
                speaker_label=tom.speaker_label,
                dim_confianca=tom.confianca.nota,
                dim_hedging=tom.hedging.nota,
                dim_evasao=tom.evasao.nota,
                dim_especificidade=tom.especificidade.nota,
                incerto=tom.speaker_label in divergencia.speakers_incertos
                or divergencia.qa_divergente,
            )
        )
    return derivados
