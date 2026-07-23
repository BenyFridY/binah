"""Textos fixos compartilhados entre e-mail (§16.2) e app (§16.1).

O disclaimer é UMA string só, usada em todo canal — texto a validar no
parecer jurídico (§19).
"""

DISCLAIMER = "Este material é analítico e não constitui recomendação de investimento."

# Rótulo humano por tipo de red flag (§13.1) — UMA régua de linguagem para
# e-mail E dossiê: enum cru nunca chega na tela da gestora.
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
