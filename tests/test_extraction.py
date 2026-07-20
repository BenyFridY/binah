"""Etapa 6 (unit) — contratos de extração, citação verificável, dupla passada.

O texto e os offsets usados nos testes de citação vêm de um PDF REAL da CVM
parseado pelo pipeline da Etapa 5 (nenhum byte inventado). Os payloads que
simulam a API são dublês do NOSSO contrato — a resposta real da Anthropic é
coberta por `test_payload_real_da_api_valida` (fixture gravada no piloto) e
pelo teste gated `TESTES_LLM=1`.
"""

import json
import os
from pathlib import Path

import pydantic
import pytest

from extraction.fato_relevante import (
    ExtracaoInvalida,
    RespostaComUso,
    TrechoNaoEncontrado,
    divergem,
    extrair_fato_relevante,
    localizar_trecho,
    montar_extracao,
)
from extraction.schemas import (
    ExtracaoFatoRelevante,
    Materialidade,
    RespostaFR,
    TipoEventoFR,
    Trecho,
)
from parsing.pdf import parsear_pymupdf

FIXTURES = Path(__file__).parent / "fixtures"

llm_local = pytest.mark.skipif(
    os.environ.get("TESTES_LLM") != "1",
    reason="chama a API real da Anthropic (custa dinheiro): rodar local com TESTES_LLM=1",
)


@pytest.fixture(scope="module")
def texto_real() -> tuple[str, list[dict[str, int]]]:
    """FR real da COPASA parseado pelo pipeline da Etapa 5 (texto + offsets)."""
    resultado = parsear_pymupdf(FIXTURES / "fr_copasa_1453700.pdf")
    return resultado.texto, resultado.paginas


def _resposta(tipo: TipoEventoFR, nivel: str, citacao: str) -> RespostaFR:
    return RespostaFR(
        tipo_evento=tipo,
        resumo="Resumo do evento em uma frase.",
        materialidade=Materialidade(nivel=nivel, justificativa="Justificativa da nota."),
        entidades=["COPASA"],
        trecho_chave=citacao,
    )


def test_schema_fr_rejeita_tipo_evento_fora_da_taxonomia() -> None:
    """Enum fechado (§14): o LLM não inventa categoria — validação dura rejeita."""
    with pytest.raises(pydantic.ValidationError):
        RespostaFR.model_validate(
            {
                "tipo_evento": "fusao_de_categorias_inventadas",
                "resumo": "x",
                "materialidade": {"nivel": "alta", "justificativa": "x"},
                "entidades": [],
                "trecho_chave": "x",
            }
        )
    with pytest.raises(pydantic.ValidationError):  # campo extra também é rejeitado
        RespostaFR.model_validate(
            {
                "tipo_evento": "outro",
                "resumo": "x",
                "materialidade": {"nivel": "alta", "justificativa": "x"},
                "entidades": [],
                "trecho_chave": "x",
                "campo_inventado": True,
            }
        )


def test_trecho_chave_localizado_e_pagina_derivada_dos_offsets(
    texto_real: tuple[str, list[dict[str, int]]],
) -> None:
    """O código localiza a citação literal e deriva a página — o LLM nunca a informa."""
    texto, paginas = texto_real
    ultima = paginas[-1]
    citacao = texto[ultima["inicio"] + 50 : ultima["inicio"] + 170].strip()
    assert citacao  # sanidade da fixture

    trecho = localizar_trecho(texto, paginas, citacao)
    assert trecho.texto == citacao
    assert trecho.pagina == ultima["pagina"]

    primeira = texto[paginas[0]["inicio"] : paginas[0]["inicio"] + 80].strip()
    assert localizar_trecho(texto, paginas, primeira).pagina == paginas[0]["pagina"]


def test_citacao_com_whitespace_de_markdown_e_encontrada(
    texto_real: tuple[str, list[dict[str, int]]],
) -> None:
    """Quebras de linha do markdown não invalidam citação legítima (fallback normalizado)."""
    texto, paginas = texto_real
    ultima = paginas[-1]
    original = texto[ultima["inicio"] + 50 : ultima["inicio"] + 170].strip()
    assert "\n" in original  # o caso só interessa se a fatia real tiver quebra
    citacao_normalizada = " ".join(original.split())
    assert citacao_normalizada != original

    trecho = localizar_trecho(texto, paginas, citacao_normalizada)
    assert trecho.pagina == ultima["pagina"]
    assert " ".join(trecho.texto.split()) == citacao_normalizada


def test_payload_real_da_api_valida() -> None:
    """Resposta REAL da API (gravada no piloto de 2026-07-12) valida no contrato.

    Prova que o mundo real satisfaz o schema: enum dentro da taxonomia, citação
    do modelo localizada no documento e página derivada por código."""
    gravado = json.loads(
        (FIXTURES / "resposta_api_fr_petrobras_1470713.json").read_text(encoding="utf-8")
    )
    resposta = RespostaFR.model_validate(gravado["resposta"])
    resultado_parse = parsear_pymupdf(FIXTURES / "fr_petrobras_1470713.pdf")
    extracao = montar_extracao(resposta, resultado_parse.texto, resultado_parse.paginas)
    assert extracao.trecho_chave.texto in resultado_parse.texto  # citação é literal
    assert extracao.trecho_chave.pagina >= 1
    assert gravado["tokens_entrada"] > 0


def test_citacao_sem_marcacao_markdown_e_encontrada() -> None:
    """Caso REAL do piloto (2026-07-12): o modelo omite a marcação markdown.

    O FR da Petrobras traz "( _US_ _Securities and Exchange Commission_...")
    e o modelo citou sem os sublinhados — a citação continua sendo o texto do
    documento; o localizador devolve o span ORIGINAL (com a marcação)."""
    resultado = parsear_pymupdf(FIXTURES / "fr_petrobras_1470713.pdf")
    ancora = resultado.texto.find("estimativas de reservas provadas")
    assert ancora > 0
    original = resultado.texto[ancora - 60 : ancora + 200]
    assert "_" in original  # o caso só interessa se a fatia real tiver marcação

    citacao_do_modelo = " ".join(original.replace("_", "").replace("*", "").split())
    trecho = localizar_trecho(resultado.texto, resultado.paginas, citacao_do_modelo)
    assert trecho.texto in resultado.texto  # span verbatim do documento
    assert "estimativas de reservas provadas" in trecho.texto
    assert trecho.pagina == 1


def test_citacao_com_aspas_retas_acha_texto_com_aspas_curvas() -> None:
    """Caso REAL do eval do golden (2026-07-12): o FR da Cosan usa aspas curvas
    (“Credores Signatários”) e o modelo cita com aspas retas — glifos
    equivalentes não podem invalidar citação legítima."""
    golden = Path(__file__).parents[1] / "evals" / "golden" / "fato_relevante"
    doc = json.loads((golden / "1488759.doc.json").read_text(encoding="utf-8"))
    texto, paginas = doc["texto"], doc["paginas"]
    ancora = texto.find("consensualmente estruturada")
    assert ancora > 0
    original = texto[ancora : ancora + 220]
    assert "“" in original  # a fatia real tem aspas curvas

    citacao_do_modelo = " ".join(original.replace("“", '"').replace("”", '"').split())
    trecho = localizar_trecho(texto, paginas, citacao_do_modelo)
    assert trecho.texto in texto  # span verbatim do documento (aspas curvas preservadas)
    assert "“" in trecho.texto
    assert trecho.pagina == 1


def test_citacao_com_ponto_final_inventado_e_encontrada(
    texto_real: tuple[str, list[dict[str, int]]],
) -> None:
    """Caso REAL do e2e (2026-07-12, 9 cartas): o modelo encerra a citação com
    ponto final onde o documento segue com vírgula ('...condições.' vs
    '...condições, que incluem...'). A pontuação terminal da citação é
    descartada no fallback; o span devolvido é o texto original SEM o ponto
    inventado."""
    texto, paginas = texto_real
    inicio = paginas[0]["inicio"]
    fatia = texto[inicio : inicio + 400]
    virgula = fatia.index(",", 80)
    original = fatia[:virgula].strip()  # termina em palavra, sem pontuação

    citacao_do_modelo = " ".join(original.split()) + "."
    trecho = localizar_trecho(texto, paginas, citacao_do_modelo)
    assert " ".join(trecho.texto.split()) == " ".join(original.split())
    assert not trecho.texto.endswith(".")  # o ponto inventado não entra na prova
    assert trecho.pagina == paginas[0]["pagina"]


def test_citacao_sem_espacos_espurios_do_markdown_e_encontrada() -> None:
    """Caso REAL do e2e (2026-07-12, 8 cartas persistentes): o markdown traz
    '(“ **Aquisição** ”),\\n\\npela Marfood' e o modelo cita '("Aquisição"),
    pela Marfood' — sem os espaços espúrios colados nas aspas. Whitespace não
    pode separar match de não-match; o span devolvido segue literal."""
    doc = json.loads((FIXTURES / "texto_fr_1538612.json").read_text(encoding="utf-8"))
    texto, paginas = doc["texto"], doc["paginas"]
    # a citação REAL devolvida pelo Sonnet 5 na perícia (prefixo dela)
    citacao_do_modelo = (
        'foi aprovada a aquisição ("Aquisição"), pela Marfood Comércio e Serviços '
        'de Hotelaria Ltda. ("Compradora"), controlada da Companhia'
    )
    trecho = localizar_trecho(texto, paginas, citacao_do_modelo)
    assert trecho.texto in texto  # span verbatim (com aspas curvas, negrito e espaços)
    assert "Marfood" in trecho.texto
    assert trecho.pagina == 1


def test_citacao_sem_tags_html_do_markdown_e_encontrada() -> None:
    """Caso REAL do e2e (2026-07-12): o markdown traz sublinhado como tag HTML
    ('<u>exerceu de forma irrevogável e irretratável</u><u>,...') e o modelo
    cita o texto limpo. Tags de formatação não são conteúdo."""
    doc = json.loads((FIXTURES / "texto_fr_1538732.json").read_text(encoding="utf-8"))
    texto, paginas = doc["texto"], doc["paginas"]
    assert "<u>" in texto  # o caso só interessa com a tag real no markdown
    # a citação REAL devolvida pelo Sonnet 5 na perícia (prefixo dela)
    citacao_do_modelo = (
        "A Companhia comunica que exerceu de forma irrevogável e irretratável, "
        "o direito de preferência para a aquisição da totalidade dos imóveis rurais"
    )
    trecho = localizar_trecho(texto, paginas, citacao_do_modelo)
    assert trecho.texto in texto  # span verbatim (as tags do documento ficam nele)
    sem_tags = " ".join(trecho.texto.replace("<u>", "").replace("</u>", "").split())
    assert "direito de preferência" in sem_tags
    assert trecho.pagina == 1


def test_citacao_com_ponto_dentro_das_aspas_e_encontrada() -> None:
    """Caso REAL do e2e (2026-07-12, última carta): o modelo fecha '...Grosso."'
    (ponto dentro das aspas, estilo americano) onde o documento tem
    '...Grosso".' — o rabo de pontuação+aspas da citação é descartável."""
    doc = json.loads((FIXTURES / "texto_fr_1538732.json").read_text(encoding="utf-8"))
    citacao_do_modelo = (
        "A Companhia comunica que exerceu de forma irrevogável e irretratável, "
        "o direito de preferência para a aquisição da totalidade dos imóveis "
        "rurais que compõem o portfólio denominado “Bloco Mato Grosso.”"
    )
    trecho = localizar_trecho(doc["texto"], doc["paginas"], citacao_do_modelo)
    assert trecho.texto in doc["texto"]
    assert "Bloco Mato Grosso" in trecho.texto
    assert trecho.pagina == 1


def test_citacao_com_tag_mark_do_markdown_e_encontrada() -> None:
    """Caso REAL do piloto do backfill (2026-07-12, carta 1419786): o parse
    emite '...Atlântica</mark><mark>Hospitais...' e o modelo cita o texto
    limpo. <mark> não estava no strip de tags — formatação não é conteúdo."""
    doc = json.loads((FIXTURES / "texto_fr_1419786.json").read_text(encoding="utf-8"))
    texto, paginas = doc["texto"], doc["paginas"]
    assert "<mark>" in texto  # o caso só interessa com a tag real no markdown
    trecho = localizar_trecho(texto, paginas, doc["citacao_real_do_modelo"])
    assert trecho.texto in texto  # span verbatim (as tags do documento ficam nele)
    assert "Hospitais" in trecho.texto


def test_citacao_de_texto_com_link_markdown_e_encontrada() -> None:
    """Caso REAL do piloto do backfill (2026-07-12, carta 1232833): o parse
    emite link markdown '[...ente controlador da](https://www.aen.pr.gov...)'
    e o modelo cita só o texto visível. A URL do link não é conteúdo."""
    doc = json.loads((FIXTURES / "texto_fr_1232833.json").read_text(encoding="utf-8"))
    texto, paginas = doc["texto"], doc["paginas"]
    assert "](https://" in texto  # o caso só interessa com o link real no markdown
    trecho = localizar_trecho(texto, paginas, doc["citacao_real_do_modelo"])
    assert trecho.texto in texto
    assert "controlador" in trecho.texto


def test_citacao_sem_traco_de_lista_e_encontrada() -> None:
    """Caso REAL da onda síncrona (2026-07-12, carta 1533419): o markdown traz
    itens de lista como ';\n- Uma opção...' e o modelo cita sem o traço.
    Traço SOLTO (vizinho de whitespace) é marcação, não conteúdo."""
    doc = json.loads((FIXTURES / "texto_fr_1533419.json").read_text(encoding="utf-8"))
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "Amazonas" in trecho.texto


def test_citacao_sem_glifo_de_area_privada_e_encontrada() -> None:
    """Caso REAL da onda síncrona (2026-07-12, carta 1467295): o docling emite
    bullets como U+F0B7 (área privada do Unicode, glifo de fonte) e o modelo
    os omite. Área privada nunca é conteúdo textual."""
    doc = json.loads((FIXTURES / "texto_fr_1467295.json").read_text(encoding="utf-8"))
    assert "" in doc["texto"]  # o caso só interessa com o glifo real
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "guidance" in trecho.texto


def test_citacao_sem_enumerador_parentetico_e_encontrada() -> None:
    """Caso REAL da onda síncrona (2026-07-12, carta 1489307): o documento
    enumera '(ii) Projeção de custo...' e o modelo cita sem o '(ii)'. O
    conteúdo que segue ancora o span; o marcador é navegação."""
    doc = json.loads((FIXTURES / "texto_fr_1489307.json").read_text(encoding="utf-8"))
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "45,0" in trecho.texto


def test_citacao_com_ordinal_dobrado_e_encontrada() -> None:
    """Caso REAL da onda síncrona (2026-07-12, carta 1538216): o texto tem
    'parágrafo 1o' (letra o) e o modelo cita 'parágrafo 1º' (ordinal). Os
    dois lados dobram º→o / ª→a."""
    doc = json.loads((FIXTURES / "texto_fr_1538216.json").read_text(encoding="utf-8"))
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "20-B" in trecho.texto


def test_citacao_sem_hifen_de_quebra_de_linha_e_encontrada() -> None:
    """Caso REAL da onda síncrona (2026-07-12, carta 1460586): o markdown traz
    hífen encostado em quebra de linha ('com -\\nsuporte') e o modelo cita o
    texto corrido. Mesma regra do traço solto."""
    doc = json.loads((FIXTURES / "texto_fr_1460586.json").read_text(encoding="utf-8"))
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "Pinheiro" in trecho.texto


def test_citacao_com_entidade_html_amp_e_encontrada() -> None:
    """Caso REAL da onda 1 (2026-07-12, carta 1431242): o docling escapa o
    e-comercial como '&amp;' ('grupo J&amp;F S.A.') e o modelo cita 'J&F'.
    A entidade equivale ao caractere '&'."""
    doc = json.loads((FIXTURES / "texto_fr_1431242.json").read_text(encoding="utf-8"))
    assert "&amp;" in doc["texto"]  # o caso só interessa com a entidade real
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "Santa Cruz" in " ".join(trecho.texto.split())


def test_citacao_com_hifen_de_composto_que_o_texto_perdeu() -> None:
    """Caso REAL da onda 1 (2026-07-12, carta 1426830): o modelo cita
    'econômico-financeiras' (grafia correta) mas o parse do PDF perdeu o
    hífen na quebra de linha. Hífen ENTRE LETRAS é descartado dos dois
    lados — dígitos ('4T24', '20-B', ranges) ficam intactos."""
    doc = json.loads((FIXTURES / "texto_fr_1426830.json").read_text(encoding="utf-8"))
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]


def test_citacao_com_hifen_que_o_documento_nao_tem() -> None:
    """Caso REAL da onda 1 (2026-07-12, carta 1418285): o documento define
    '"Data Limite"' e o modelo cita '"Data-Limite"'. Mesma regra do hífen
    entre letras, na direção oposta."""
    doc = json.loads((FIXTURES / "texto_fr_1418285.json").read_text(encoding="utf-8"))
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "Data" in trecho.texto


def test_citacao_sem_bullet_de_word_em_codespan_e_encontrada() -> None:
    """Caso REAL da onda 1 (2026-07-12, carta 1454311): listas do Word viram
    '`o`' (bullet dentro de code span) no markdown e o modelo cita o item
    limpo. Code span curto (≤3 chars) é marcação de lista, não conteúdo."""
    doc = json.loads((FIXTURES / "texto_fr_1454311.json").read_text(encoding="utf-8"))
    assert "`" in doc["texto"]  # o caso só interessa com o code span real
    trecho = localizar_trecho(doc["texto"], doc["paginas"], doc["citacao_real_do_modelo"])
    assert trecho.texto in doc["texto"]
    assert "bonifica" in trecho.texto


def test_trecho_nao_encontrado_carrega_citacao_completa() -> None:
    """Perícia do piloto (2026-07-12): a carta truncava a citação em 120 chars
    e cegou o diagnóstico de 6 dos 13 casos. O erro carrega a citação INTEIRA."""
    citacao = "este trecho não existe em documento nenhum da CVM e é longo o "
    citacao += "suficiente para passar dos cento e vinte caracteres que a versão "
    citacao += "antiga do erro truncava, cegando a perícia das cartas"
    assert len(citacao) > 120
    with pytest.raises(TrechoNaoEncontrado) as excinfo:
        localizar_trecho("texto qualquer", [{"pagina": 1, "inicio": 0, "fim": 14}], citacao)
    assert citacao in str(excinfo.value)


def test_trecho_inventado_falha_validacao(
    texto_real: tuple[str, list[dict[str, int]]],
) -> None:
    texto, paginas = texto_real
    with pytest.raises(TrechoNaoEncontrado):
        localizar_trecho(texto, paginas, "este trecho não existe em documento nenhum da CVM")


def test_divergencia_por_tipo_evento_ou_materialidade() -> None:
    """Critério v0: tipo_evento OU materialidade.nivel diferentes = divergência."""

    def extracao(tipo: TipoEventoFR, nivel: str, resumo: str) -> ExtracaoFatoRelevante:
        return ExtracaoFatoRelevante(
            tipo_evento=tipo,
            resumo=resumo,
            materialidade=Materialidade(nivel=nivel, justificativa="x"),
            entidades=["A"],
            trecho_chave=Trecho(texto="t", pagina=1),
        )

    base = extracao(TipoEventoFR.GUIDANCE, "alta", "resumo a")
    # resumo diferente NÃO é divergência (varia por natureza entre passadas)
    assert not divergem(base, extracao(TipoEventoFR.GUIDANCE, "alta", "resumo b"))
    assert divergem(base, extracao(TipoEventoFR.MA, "alta", "resumo a"))
    assert divergem(base, extracao(TipoEventoFR.GUIDANCE, "media", "resumo a"))


def test_falha_de_validacao_faz_retry_uma_vez_depois_propaga(
    texto_real: tuple[str, list[dict[str, int]]],
) -> None:
    """Semântica do §14: falha de validação → retry 1x → quem chama abre a carta."""
    texto, paginas = texto_real
    citacao_boa = texto[paginas[0]["inicio"] : paginas[0]["inicio"] + 80].strip()
    boa = RespostaComUso(
        resposta=_resposta(TipoEventoFR.OUTRO, "baixa", citacao_boa),
        tokens_entrada=100,
        tokens_saida=20,
    )
    ruim = RespostaComUso(
        resposta=_resposta(TipoEventoFR.OUTRO, "baixa", "citação inventada pelo modelo"),
        tokens_entrada=100,
        tokens_saida=20,
    )

    chamadas: list[int] = []

    def falha_uma_vez() -> RespostaComUso:
        chamadas.append(1)
        return ruim if len(chamadas) == 1 else boa

    resultado = extrair_fato_relevante(falha_uma_vez, texto, paginas)
    assert len(chamadas) == 2  # falhou, tentou de novo, passou
    assert resultado.extracao.trecho_chave.texto == citacao_boa
    assert resultado.extracao.trecho_chave.pagina == paginas[0]["pagina"]
    assert resultado.tokens_entrada == 200  # custo conta TODAS as tentativas
    assert resultado.tokens_saida == 40

    def falha_sempre() -> RespostaComUso:
        chamadas.append(1)
        return ruim

    chamadas.clear()
    with pytest.raises(ExtracaoInvalida):
        extrair_fato_relevante(falha_sempre, texto, paginas)
    assert len(chamadas) == 2  # exatamente 1 retry, nunca loop


def test_truncamento_conta_tokens_e_nao_pula_o_retry(
    texto_real: tuple[str, list[dict[str, int]]],
) -> None:
    """extr-fr-1: resposta truncada (o chamador levanta ExtracaoInvalida com o
    usage já gasto) NÃO pode pular o retry §14 nem perder os tokens do custo."""
    texto, paginas = texto_real
    citacao_boa = texto[paginas[0]["inicio"] : paginas[0]["inicio"] + 80].strip()
    boa = RespostaComUso(
        resposta=_resposta(TipoEventoFR.OUTRO, "baixa", citacao_boa),
        tokens_entrada=100,
        tokens_saida=20,
    )

    chamadas: list[int] = []

    def trunca_uma_vez() -> RespostaComUso:
        chamadas.append(1)
        if len(chamadas) == 1:
            raise ExtracaoInvalida("max_tokens", tokens_entrada=70, tokens_saida=8192)
        return boa

    resultado = extrair_fato_relevante(trunca_uma_vez, texto, paginas)
    assert len(chamadas) == 2  # truncou, tentou de novo, passou (retry NÃO pulado)
    assert resultado.tokens_entrada == 170  # 70 da truncada + 100 da boa: nada some
    assert resultado.tokens_saida == 8212

    def trunca_sempre() -> RespostaComUso:
        chamadas.append(1)
        raise ExtracaoInvalida("max_tokens", tokens_entrada=70, tokens_saida=8192)

    chamadas.clear()
    with pytest.raises(ExtracaoInvalida) as exc:
        extrair_fato_relevante(trunca_sempre, texto, paginas)
    assert len(chamadas) == 2  # 1 retry
    assert exc.value.tokens_entrada == 140  # as 2 tentativas contadas no custo
    assert exc.value.tokens_saida == 16384


def test_apierror_no_retry_preserva_tokens_ja_cobrados(
    texto_real: tuple[str, list[dict[str, int]]],
) -> None:
    """extr-fr-2: um anthropic.APIError na 2ª tentativa não descarta os tokens já
    cobrados na 1ª — a exceção propagada carrega o acumulado p/ o custo real."""
    import anthropic
    import httpx

    texto, paginas = texto_real
    ruim = RespostaComUso(
        resposta=_resposta(TipoEventoFR.OUTRO, "baixa", "citação inventada pelo modelo"),
        tokens_entrada=100,
        tokens_saida=20,
    )

    chamadas: list[int] = []

    def falha_depois_apierror() -> RespostaComUso:
        chamadas.append(1)
        if len(chamadas) == 1:
            return ruim  # 1ª: gasta tokens, cita errado -> TrechoNaoEncontrado -> retry
        raise anthropic.APIError(
            "500 interno", request=httpx.Request("POST", "https://api.anthropic.com"), body=None
        )

    with pytest.raises(anthropic.APIError) as exc:
        extrair_fato_relevante(falha_depois_apierror, texto, paginas)
    assert len(chamadas) == 2
    assert (
        exc.value.tokens_entrada == 100
    )  # tokens da 1ª tentativa não somem  # type: ignore[attr-defined]
    assert exc.value.tokens_saida == 20  # type: ignore[attr-defined]


@llm_local
def test_extracao_real_fr_petrobras() -> None:
    """E2e de UMA passada contra a API real, no FR real da Petrobras (fixture)."""
    import anthropic

    from core.config import Settings
    from extraction.fato_relevante import chamador_api
    from extraction.schemas import TipoEventoFR

    settings = Settings()
    assert settings.anthropic_api_key, "defina ANTHROPIC_API_KEY no .env"
    resultado_parse = parsear_pymupdf(FIXTURES / "fr_petrobras_1470713.pdf")
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    chamar = chamador_api(cliente, settings.extraction_modelo, resultado_parse.texto)

    resultado = extrair_fato_relevante(chamar, resultado_parse.texto, resultado_parse.paginas)
    extracao = resultado.extracao
    assert extracao.tipo_evento in TipoEventoFR
    assert extracao.trecho_chave.texto in resultado_parse.texto  # citação é LITERAL
    assert extracao.trecho_chave.pagina >= 1
    assert extracao.resumo
    assert resultado.tokens_entrada > 0
    print(
        f"\nextração real: tipo={extracao.tipo_evento.value} "
        f"nivel={extracao.materialidade.nivel.value} pag={extracao.trecho_chave.pagina} "
        f"tokens={resultado.tokens_entrada}+{resultado.tokens_saida}\n"
        f"trecho: {extracao.trecho_chave.texto[:160]}"
    )
