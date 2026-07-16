"""Título e corpo dos alertas — templates determinísticos por tipo (§16.2).

O LLM NUNCA escreve alerta (§14): título de 1 linha ("o quê + direção") e
corpo de 2-3 frases com o contexto longitudinal vêm de f-string sobre os
números do sinal. Módulo puro (sem banco/rede) — testável isolado.

Números em formato pt-BR (vírgula decimal): o leitor é gestora brasileira.
"""

from dataclasses import dataclass

DIMENSAO_HUMANA = {
    "confianca": "confiança",
    "hedging": "hedging",
    "evasao": "evasão no Q&A",
    "especificidade": "especificidade numérica",
}

# Direção da PIORA por dimensão (§7.2): confiança/especificidade pioram
# caindo; hedging/evasão pioram subindo. O z do tone_drift já vem assinado
# na direção de piora — aqui é só o rótulo humano.
DIRECAO_PIORA = {
    "confianca": "em queda",
    "hedging": "em alta",
    "evasao": "em alta",
    "especificidade": "em queda",
}

TIER_HUMANO = {
    "mesmo_tipo": "do mesmo tipo de evento",
    "todos": "de todos os tipos de evento",
    "em_formacao": "com baseline ainda em formação",
}

TIPO_EVENTO_FR_HUMANO = {
    "ma": "M&A",
    "guidance": "guidance",
    "rj": "recuperação judicial",
    "executivo": "mudança de executivo",
    "auditor": "auditor",
    "investigacao": "investigação",
    "outro": "outro",
}

TIPO_FLAG_HUMANO = {
    "troca_auditor": "troca de auditor independente",
    "ressalva_auditor": "parecer de auditor com ressalva",
    "saida_executivo": "saída de executivo fora de ciclo",
    "atraso_balanco": "atraso de balanço",
    "reapresentacao": "reapresentação material",
    "guidance_retirado": "guidance retirado",
    "promessa_abandonada": "promessa abandonada",
    "evasao_qa_recorrente": "evasão recorrente no Q&A",
    "linguagem_alavancagem": "mudança de linguagem sobre alavancagem",
    "mudanca_fator_risco": "mudança de fator de risco no FRE",
    "partes_relacionadas": "transações com partes relacionadas atípicas",
    "mudanca_politica_contabil": "mudança de política contábil",
}

_TITULO_RESUMO_MAX = 90


def _num(valor: float, casas: int = 1) -> str:
    """Formato pt-BR: vírgula decimal."""
    return f"{valor:.{casas}f}".replace(".", ",")


@dataclass(frozen=True)
class DriftSpeaker:
    """Um porta-voz com drift confirmado dentro do mesmo (empresa, período, dimensão)."""

    speaker: str
    cargo: str | None
    nota: int
    media_baseline: float
    sigma: float
    n_baseline: int
    tier_baseline: str
    z: float
    periodo_anterior: str | None
    degradado: bool


def texto_tom_drift(
    *, empresa: str, periodo: str, dimensao: str, speakers: list[DriftSpeaker]
) -> tuple[str, str]:
    """TOM_DRIFT: piora confirmada em 2 eventos consecutivos (§13.2)."""
    titulo = (
        f"{DIMENSAO_HUMANA[dimensao].capitalize()} {DIRECAO_PIORA[dimensao]} "
        f"pela 2ª call seguida — {empresa}, {periodo}"
    )
    frases: list[str] = []
    for s in speakers:
        quem = f"{s.speaker} ({s.cargo})" if s.cargo else s.speaker
        consecutivo = (
            f" — 2º evento consecutivo ({s.periodo_anterior} → {periodo})"
            if s.periodo_anterior
            else ""
        )
        frases.append(
            f"{quem} marcou {s.nota} em {DIMENSAO_HUMANA[dimensao]} contra baseline "
            f"de {_num(s.media_baseline)}±{_num(s.sigma)} em {s.n_baseline} eventos "
            f"{TIER_HUMANO[s.tier_baseline]}, piora de {_num(s.z)}σ{consecutivo}"
        )
    corpo = (
        ". ".join(frases) + ". O drift é medido contra a variância histórica da própria empresa "
        "(§7.3), por porta-voz."
    )
    if any(s.degradado for s in speakers):
        corpo += (
            " Atenção: a fonte deste período é degradada (transcrição oficial/"
            "tradução, não o áudio original) — o limiar aplicado já é o conservador."
        )
    return titulo, corpo


def texto_promessa_abandonada(
    *,
    empresa: str,
    metrica: str,
    texto_original: str,
    periodo_origem: str,
    periodos_citados: int,
    ausencias: int,
    ultima_citacao: str,
) -> tuple[str, str]:
    """PROMESSA_ABANDONADA: meta citada ≥3 períodos que some ≥2 (§13.1)."""
    titulo = f"Promessa abandonada silenciosamente: {metrica} — {empresa}"
    corpo = (
        f'A meta "{texto_original}" (declarada em {periodo_origem}) foi citada em '
        f"{periodos_citados} períodos e desapareceu nas últimas {ausencias} calls "
        f"comparáveis, sem retirada formal. Última citação: {ultima_citacao}. "
        f"O desaparecimento silencioso — não a revisão explícita — é o sinal (§13.3)."
    )
    return titulo, corpo


def texto_red_flag_nova(
    *, empresa: str, tipo_flag: str, periodo_abertura: str, referencia_flag: str
) -> tuple[str, str]:
    """RED_FLAG_NOVA: abertura de qualquer flag §13.1 (exceto as com alerta próprio)."""
    humano = TIPO_FLAG_HUMANO.get(tipo_flag, tipo_flag)
    if tipo_flag == "mudanca_fator_risco" and "->" in referencia_flag:
        anos = referencia_flag.split(":", 1)[0]
        ano_a, ano_b = anos.split("->", 1)
        titulo = (
            f"Fator de risco novo ou materialmente alterado no FRE — {empresa}, {ano_a}→{ano_b}"
        )
        corpo = (
            f"O diff determinístico da seção 4.1 entre os FREs de {ano_a} e {ano_b} "
            f"detectou mudança material neste fator. A evidência anexa traz o trecho "
            f"exato dos dois lados; o link abre o documento na CVM."
        )
        return titulo, corpo
    titulo = f"Red flag: {humano} — {empresa}"
    corpo = (
        f"O detector abriu a flag '{humano}' no período {periodo_abertura} "
        f"(referência {referencia_flag}). A evidência anexa traz o trecho que "
        f"sustenta a flag; o link abre a fonte original."
    )
    return titulo, corpo


def texto_fato_relevante(
    *,
    empresa: str,
    tipo_evento: str,
    resumo: str,
    justificativa_materialidade: str,
    divergencia: bool,
    data_entrega: str,
) -> tuple[str, str]:
    """FATO_RELEVANTE_MATERIAL: FR classificado material pela extração (§13.2)."""
    resumo_curto = (
        resumo if len(resumo) <= _TITULO_RESUMO_MAX else resumo[: _TITULO_RESUMO_MAX - 1] + "…"
    )
    titulo = f"FR material ({TIPO_EVENTO_FR_HUMANO[tipo_evento]}): {resumo_curto}"
    corpo = (
        f"{empresa} protocolou Fato Relevante em {data_entrega}. {resumo} "
        f"Materialidade alta segundo a extração: {justificativa_materialidade}."
    )
    if divergencia:
        corpo += (
            " Atenção: as duas passadas da extração divergem na classificação — "
            "revisar com cuidado antes de aprovar (§7.1)."
        )
    return titulo, corpo
