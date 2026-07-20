"""Estruturação de guidance (P3.3): promessa em texto livre → alvo confrontável.

O LLM classifica a promessa numa conta mapeável (enum FECHADO — decisão do
plano aprovado; mudar = decisão do Beny) e extrai direção/valores/unidade/
período. O CÓDIGO guarda a coerência na borda (§14): unidade incompatível com
a conta, faixa sem min/max ou período fora do formato são falha de validação —
retry 1x e depois `ExtracaoInvalida` (DLQ), nunca um alvo incoerente
persistido. O confronto com o realizado é 100% determinístico
(signals/guidance.py); aqui só se estrutura o que foi DITO.

Versionamento (§7.4): a régua é (prompt, modelo) — `versao_pipeline_guidance`
nomeia os dois; mudar o prompt exige incrementar VERSAO_PROMPT_GUIDANCE e
mudar campo do contrato exige incrementar SCHEMA_VERSAO_GUIDANCE.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import anthropic
import pydantic

from extraction.fato_relevante import ExtracaoInvalida

__all__ = [
    "PROMPT_GUIDANCE_V2",
    "SCHEMA_VERSAO_GUIDANCE",
    "AlvoIncoerente",
    "ContaMapeavel",
    "GuidanceComUso",
    "RespostaGuidance",
    "ResultadoEstruturacao",
    "chamador_api",
    "divergem",
    "estruturar_promessa",
    "montar_conteudo",
    "validar_coerencia",
    "versao_pipeline_guidance",
]

SCHEMA_VERSAO_GUIDANCE = 1
# v2 (2026-07-17, OK do Beny): +margem_ebitda/payout/divida_liquida_pl.
# v3 (mesmo dia): o mini-golden do v2 pegou o modelo tentando mapear falas SEM
# número ("margens próximas à média") — regra final reforçada; réguas v2 ficam.
VERSAO_PROMPT_GUIDANCE = "guidance-v3"
TENTATIVAS = 2  # §14: falha de validação → retry 1x → DLQ
MAX_TOKENS_RESPOSTA = 2048  # payload minúsculo; folga p/ thinking adaptativo

ContaMapeavel = Literal[
    "crescimento_receita",
    "margem_bruta",
    "margem_liquida",
    "margem_ebitda",
    "capex",
    "alavancagem",
    "divida_liquida_pl",
    "aliquota_efetiva",
    "payout",
    "nao_mapeavel",
]
Direcao = Literal["minimo", "maximo", "faixa", "alvo"]
Unidade = Literal["pct", "brl_milhoes", "usd_milhoes", "x", "dias", "unidades"]

# Unidade que cada conta aceita — guarda determinística; fora disso o LLM
# entendeu a promessa errado e o retry decide.
_UNIDADES_DA_CONTA: dict[str, frozenset[str]] = {
    "crescimento_receita": frozenset({"pct"}),
    "margem_bruta": frozenset({"pct"}),
    "margem_liquida": frozenset({"pct"}),
    "margem_ebitda": frozenset({"pct"}),
    "aliquota_efetiva": frozenset({"pct"}),
    "payout": frozenset({"pct"}),
    "capex": frozenset({"brl_milhoes", "usd_milhoes"}),
    "alavancagem": frozenset({"x"}),
    "divida_liquida_pl": frozenset({"x", "pct"}),  # "0,5x o PL" ou "50% do PL"
}

# "2023" (ano fechado) | "2023T4" (trimestre) | "2023S2" (semestre); validado
# por CÓDIGO (não no wire schema) para o retry ter chance de corrigir.
_RE_PERIODO_ALVO = re.compile(r"^\d{4}(T[1-4]|S[12])?$")


class RespostaGuidance(pydantic.BaseModel):
    """Contrato do structured output — só tipos básicos + enums (como o FR)."""

    model_config = pydantic.ConfigDict(extra="forbid")

    conta_mapeavel: ContaMapeavel
    direcao: Direcao | None
    valor_alvo: float | None
    valor_min: float | None
    valor_max: float | None
    unidade: Unidade | None
    periodo_alvo: str | None
    justificativa: str


class AlvoIncoerente(Exception):
    """A leitura do LLM não fecha com as regras da conta — retry, nunca persistir."""


def validar_coerencia(resposta: RespostaGuidance) -> None:
    """Guardas por código (§14). nao_mapeavel não exige nada — os campos são ignorados."""
    if resposta.conta_mapeavel == "nao_mapeavel":
        return  # ignora TODOS os campos (inclusive periodo_alvo solto): nunca DLQ
    if resposta.periodo_alvo is not None and not _RE_PERIODO_ALVO.match(resposta.periodo_alvo):
        raise AlvoIncoerente(
            f"periodo_alvo {resposta.periodo_alvo!r} fora do formato AAAA/AAAATn/AAAASn"
        )
    if resposta.direcao is None:
        raise AlvoIncoerente("conta mapeável exige direcao")
    aceitas = _UNIDADES_DA_CONTA[resposta.conta_mapeavel]
    if resposta.unidade not in aceitas:
        raise AlvoIncoerente(
            f"unidade {resposta.unidade!r} incompatível com {resposta.conta_mapeavel} "
            f"(aceitas: {sorted(aceitas)})"
        )
    if resposta.direcao == "faixa":
        if resposta.valor_min is None or resposta.valor_max is None:
            raise AlvoIncoerente("direcao faixa exige valor_min e valor_max")
        if resposta.valor_min >= resposta.valor_max:
            raise AlvoIncoerente("direcao faixa exige valor_min < valor_max")
    elif resposta.direcao == "minimo" and resposta.valor_min is None:
        raise AlvoIncoerente("direcao minimo exige valor_min")
    elif resposta.direcao == "maximo" and resposta.valor_max is None:
        raise AlvoIncoerente("direcao maximo exige valor_max")
    elif resposta.direcao == "alvo" and resposta.valor_alvo is None:
        raise AlvoIncoerente("direcao alvo exige valor_alvo")


def divergem(a: RespostaGuidance, b: RespostaGuidance) -> bool:
    """Critério da dupla passada (§6.5): tudo que o confronto usa; a
    justificativa é texto livre e varia por natureza — fica de fora."""

    def leitura(r: RespostaGuidance) -> tuple[object, ...]:
        # nao_mapeavel ignora TODOS os campos downstream (nao_confrontavel), como
        # em validar_coerencia — comparar os residuais soltos só inflaria o
        # contador de divergências sem significado. (extr-guid-3)
        if r.conta_mapeavel == "nao_mapeavel":
            return ("nao_mapeavel",)
        return (
            r.conta_mapeavel,
            r.direcao,
            r.valor_alvo,
            r.valor_min,
            r.valor_max,
            r.unidade,
            r.periodo_alvo,
        )

    return leitura(a) != leitura(b)


def versao_pipeline_guidance(modelo: str) -> str:
    """§7.4: modelo fixado + prompt nomeado — nada muda de régua sem trocar isto."""
    return f"{VERSAO_PROMPT_GUIDANCE}/{modelo}"


@dataclass(frozen=True)
class GuidanceComUso:
    resposta: RespostaGuidance
    tokens_entrada: int
    tokens_saida: int


@dataclass(frozen=True)
class ResultadoEstruturacao:
    resposta: RespostaGuidance
    tokens_entrada: int  # soma de todas as tentativas (custo real)
    tokens_saida: int


def estruturar_promessa(chamar: Callable[[], GuidanceComUso]) -> ResultadoEstruturacao:
    """Uma passada com retry 1x; os testes injetam `chamar`, o job usa a API real."""
    entrada = saida = 0
    ultima_falha: Exception | None = None
    for _ in range(TENTATIVAS):
        try:
            resposta = chamar()
        except ExtracaoInvalida as excecao:
            # truncamento/sem payload: os tokens JÁ foram gastos — conta e retenta
            # (§14), nunca pula o retry nem perde o custo. (gap-2-4)
            entrada += excecao.tokens_entrada
            saida += excecao.tokens_saida
            ultima_falha = excecao
            continue
        except pydantic.ValidationError as excecao:
            ultima_falha = excecao
            continue
        except anthropic.APIError as excecao:
            # erro de API no meio do retry: anexa o já-cobrado p/ o custo não sumir
            # (extr-guid-2)
            excecao.tokens_entrada = entrada  # type: ignore[attr-defined]
            excecao.tokens_saida = saida  # type: ignore[attr-defined]
            raise
        entrada += resposta.tokens_entrada
        saida += resposta.tokens_saida
        try:
            validar_coerencia(resposta.resposta)
        except AlvoIncoerente as excecao:
            ultima_falha = excecao
            continue
        return ResultadoEstruturacao(resposta.resposta, entrada, saida)
    raise ExtracaoInvalida(
        str(ultima_falha), tokens_entrada=entrada, tokens_saida=saida
    ) from ultima_falha


def montar_conteudo(
    *, metrica: str, texto_original: str, prazo_declarado: str | None, periodo_origem: str
) -> str:
    return (
        f"métrica prometida: {metrica}\n"
        f"período de origem (call em que foi dita): {periodo_origem}\n"
        f"prazo declarado na fala: {prazo_declarado or 'não declarado'}\n"
        f"fala original (transcrição literal):\n{texto_original}"
    )


# Prompt v2 (2026-07-17, OK do Beny): v1 + margem_ebitda/payout/divida_liquida_pl
# — as 3 rejeições mais comuns da auditoria dos 103 nao_mapeavel que TÊM conta
# CVM honesta (EBITDA = EBIT + D&A; dividendos pagos no DFC; PL do balanço).
# Segmento continua nao_mapeavel; EBITDA absoluto em R$, dividend yield,
# recompra e frequência de pagamento também (sem conta/preço no confronto v0).
PROMPT_GUIDANCE_V2 = """\
Você é um analista buy-side sênior que cobre empresas listadas da B3. Abaixo \
está uma promessa/guidance dita pelo management em call de resultados. \
Estruture-a num alvo NUMÉRICO confrontável com as demonstrações consolidadas \
da CVM — ou declare que não é mapeável. Na dúvida, nao_mapeavel: confrontar \
contra a conta errada é pior do que não confrontar.

conta_mapeavel — escolha exatamente um, com definição ESTRITA:
- crescimento_receita: crescimento percentual da receita líquida consolidada \
TOTAL da companhia, ano contra ano
- margem_bruta: resultado bruto / receita líquida, consolidado TOTAL
- margem_liquida: lucro líquido consolidado / receita líquida, TOTAL
- margem_ebitda: EBITDA consolidado TOTAL / receita líquida — margem da \
COMPANHIA inteira; margem EBITDA de segmento ("dos shoppings", "do varejo") \
é nao_mapeavel
- capex: investimento TOTAL da companhia (aquisição de imobilizado e \
intangível), em dinheiro
- alavancagem: dívida líquida / EBITDA — APENAS essa definição
- divida_liquida_pl: dívida líquida / patrimônio líquido (em x ou em % do PL)
- aliquota_efetiva: (IR + CSLL) / lucro antes dos tributos
- payout: dividendos e JCP distribuídos como PERCENTUAL do lucro — apenas \
essa razão; valor absoluto de dividendo, dividend yield, recompra ou \
frequência de pagamento é nao_mapeavel
- nao_mapeavel: QUALQUER outra coisa — inclusive: métrica de SEGMENTO ou \
unidade de negócio ("receita de shoppings", "margem do varejo", "capex de um \
projeto específico"); EBITDA ABSOLUTO em R$ (só a MARGEM é mapeável); \
dividend yield ou recompra; KPI operacional (VSO, lojas, canteiros, \
produção, custo caixa, ciclo de caixa); cronograma ou evento; promessa SEM \
número verificável na fala.

Se nao_mapeavel: deixe direcao, valores, unidade e periodo_alvo nulos e \
explique o porquê na justificativa.

Se mapeável, preencha:
- direcao: minimo ("acima de X", "pelo menos X"), maximo ("abaixo de X", \
"até X"), faixa ("entre X e Y"), alvo ("em torno de X", "cerca de X")
- os valores da direcao: faixa → valor_min e valor_max; minimo → valor_min; \
maximo → valor_max; alvo → valor_alvo (os demais ficam nulos)
- unidade: pct (número percentual: 15 significa 15%), brl_milhoes (reais \
NORMALIZADO para milhões: "5,9 bilhões" → 5900), usd_milhoes (dólares em \
milhões), x (múltiplo, ex. alavancagem), dias, unidades
- periodo_alvo: quando a promessa deve se cumprir, no formato "AAAA" (ano \
fechado), "AAAATn" (trimestre) ou "AAAASn" (semestre). Resolva expressões \
relativas pelo período de origem ("ano que vem" dito em 2024 → "2025"). \
Expressão vaga (longo prazo, próximos trimestres, sem prazo) → nulo.

justificativa: uma frase objetiva explicando a decisão.

Regras finais:
- Sem número verificável NA FALA → nao_mapeavel SEMPRE, mesmo que a métrica \
exista na lista acima ("margem subindo", "próximo à média dos últimos anos" \
não são alvos numéricos).
- Estruture a promessa da MÉTRICA indicada; a fala pode citar números de \
outras métricas — ignore-os.
- Não converta moedas nem complete com inferências: estruture o que foi DITO.
- Números por extenso valem ("seis bilhões de reais" → 6000 em brl_milhoes).\
"""


def chamador_api(
    cliente: anthropic.Anthropic, modelo: str, conteudo: str
) -> Callable[[], GuidanceComUso]:
    """Fábrica da chamada real: structured outputs validam `RespostaGuidance` na borda."""

    def chamar() -> GuidanceComUso:
        resposta = cliente.messages.parse(
            model=modelo,
            max_tokens=MAX_TOKENS_RESPOSTA,
            system=PROMPT_GUIDANCE_V2,
            messages=[{"role": "user", "content": conteudo}],
            output_format=RespostaGuidance,
        )
        if resposta.parsed_output is None:
            raise ExtracaoInvalida(f"resposta sem payload estruturado ({resposta.stop_reason})")
        return GuidanceComUso(
            resposta=resposta.parsed_output,
            tokens_entrada=resposta.usage.input_tokens,
            tokens_saida=resposta.usage.output_tokens,
        )

    return chamar
