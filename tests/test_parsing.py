"""Etapa 5 (unit) — parser de PDF, offsets de página e heurística de roteamento.

Fixtures 100% reais do corpus baixado do rad, escolhidas na medição da Fase 0
(2026-07-08, amostra estratificada de 293 docs):
- `fr_copasa_1453700.pdf` — FR simples, 2 págs, razão md/bruto 1,00 (não roteia);
- `comunicado_porto_1460047.pdf` — reporte SUSEP: o parser clássico perde 75% do
  texto bruto (razão 0,25 medida) → roteia p/ Docling por PERDA;
- `assembleia_suzano_1507006.pdf` — mapa de votação, 19 tabelas em 4 págs →
  roteia por DENSIDADE de tabelas;
- `aviso_sabesp_escaneado_1502544.pdf` — 12 págs, 10 são imagem sem texto →
  roteia como ESCANEADO (OCR);
- `ata_cogna_1091600.pdf` — o menor doc real do corpus (1,9 KB, 1 pág);
- `nao_pdf_1173389.bin` — o rad serviu literalmente 1 byte "0" (falha alta);
- `docling_porto_1460047.md` — markdown REAL do Docling 2.111 para o comunicado
  Porto (gerado em 2026-07-08): 13.347 chars vs 3.167 do clássico.
"""

import os
from pathlib import Path

import pytest

from parsing.pdf import (
    PARSER_DOCLING,
    PARSER_PYMUPDF,
    ConteudoNaoParseavel,
    decidir_docling,
    parsear_docling,
    parsear_pymupdf,
    texto_final_vazio,
)

FIXTURES = Path(__file__).parent / "fixtures"

FR_SIMPLES = FIXTURES / "fr_copasa_1453700.pdf"
COM_PERDA = FIXTURES / "comunicado_porto_1460047.pdf"
DENSO_TABELAS = FIXTURES / "assembleia_suzano_1507006.pdf"
ESCANEADO = FIXTURES / "aviso_sabesp_escaneado_1502544.pdf"
ATA_MINUSCULA = FIXTURES / "ata_cogna_1091600.pdf"
NAO_PDF = FIXTURES / "nao_pdf_1173389.bin"

docling_local = pytest.mark.skipif(
    os.environ.get("TESTES_DOCLING") != "1",
    reason="Docling é pesado (modelos + CPU): rodar local com TESTES_DOCLING=1",
)


def test_parsear_pdf_real_extrai_texto_e_paginas() -> None:
    resultado = parsear_pymupdf(FR_SIMPLES)
    assert resultado.parser == PARSER_PYMUPDF
    assert resultado.parser_versao  # versão da lib: reprocessamento futuro convive (§18)
    assert "COMPANHIA DE SANEAMENTO DE MINAS GERAIS" in resultado.texto
    assert [p["pagina"] for p in resultado.paginas] == [1, 2]


def test_paginas_offsets_reconstroem_texto() -> None:
    resultado = parsear_pymupdf(DENSO_TABELAS)
    assert resultado.paginas[0]["inicio"] == 0
    assert resultado.paginas[-1]["fim"] == len(resultado.texto)
    for anterior, seguinte in zip(resultado.paginas, resultado.paginas[1:], strict=False):
        assert anterior["fim"] == seguinte["inicio"]  # sem buraco nem sobreposição
    pagina_1 = resultado.texto[resultado.paginas[0]["inicio"] : resultado.paginas[0]["fim"]]
    assert "Mapa Sintético Consolidado" in pagina_1  # citação por página (§14)


def test_metricas_capturam_perda_e_escaneado() -> None:
    perda = parsear_pymupdf(COM_PERDA).metricas
    assert perda["razao_md_bruto"] < 0.3  # 0,25 medido na Fase 0: tabelas dropadas
    escaneado = parsear_pymupdf(ESCANEADO).metricas
    assert escaneado["fracao_paginas_sem_texto"] >= 0.5  # 10 das 12 págs são imagem


def test_heuristica_roteia_para_docling() -> None:
    # os três gatilhos calibrados na Fase 0: perda, escaneado, densidade de tabelas
    assert decidir_docling(parsear_pymupdf(COM_PERDA).metricas)
    assert decidir_docling(parsear_pymupdf(ESCANEADO).metricas)
    assert decidir_docling(parsear_pymupdf(DENSO_TABELAS).metricas)
    # docs simples ficam no parser rápido (97%+ do corpus, ~0,06s/página)
    assert not decidir_docling(parsear_pymupdf(FR_SIMPLES).metricas)
    assert not decidir_docling(parsear_pymupdf(ATA_MINUSCULA).metricas)


def test_conteudo_nao_pdf_falha_alto() -> None:
    with pytest.raises(ConteudoNaoParseavel):
        parsear_pymupdf(NAO_PDF)  # nunca texto lixo silencioso


def test_contagem_de_perda_cobre_pagina_sem_chunk() -> None:
    # Defesa: se o pymupdf4llm devolver MENOS chunks que páginas (nunca visto nos
    # 700+ docs medidos, mas seria perda máxima), a página sem chunk conta como
    # perdida — nada de zip truncando silencioso.
    from parsing.pdf import _contar_paginas_perdidas

    chars_por_pagina = [300, 250]  # duas páginas com texto real
    paginas = [{"pagina": 1, "inicio": 0, "fim": 300}]  # chunk da pág. 2 sumiu
    assert _contar_paginas_perdidas(chars_por_pagina, paginas, "x" * 300) == 1


def test_offsets_removem_bytes_nul() -> None:
    # Caso real do backfill em nuvem (2026-07-10): mapa de votação com fonte
    # quebrada (enet=1362238) sai do Docling com 32 bytes NUL — o Postgres
    # proíbe \x00 em text e o INSERT inteiro morre. A limpeza vive em _offsets
    # para texto e offsets nascerem consistentes por construção.
    from parsing.pdf import _offsets

    texto, paginas = _offsets([(1, "AGO\x001.Tomar"), (2, "li\x00mpo")], separador="\n\n")
    assert "\x00" not in texto
    assert texto == "AGO1.Tomar\n\nlimpo"
    assert paginas[-1]["fim"] == len(texto)
    for span in paginas:
        assert texto[span["inicio"] : span["fim"]]  # offsets seguem reconstruindo


def test_heuristica_roteia_perda_de_pagina() -> None:
    # Achado da auditoria profunda (2026-07-08): em 11 de 504 docs UMA página com
    # texto real vira vazio no markdown e a razão GLOBAL não enxerga (o resto
    # compensa). Fixture real: assembleia da SABESP, pág. 3 perde 2.427 chars.
    perdido = parsear_pymupdf(FIXTURES / "perda_pagina_1540187.pdf")
    assert perdido.metricas["paginas_perdidas"] >= 1
    assert decidir_docling(perdido.metricas)
    integro = parsear_pymupdf(FR_SIMPLES)
    assert integro.metricas["paginas_perdidas"] == 0


def test_heuristica_roteia_glifos_desconhecidos() -> None:
    # Fontes sem mapeamento Unicode viram U+FFFD no markdown (degradação da
    # ORIGEM). Caso real: protocolo de incorporação da EMAE (SABESP, 130 págs)
    # com 7.831 glifos perdidos — o Docling recuperou 100% (provado 2026-07-08).
    sabesp = {
        "n_paginas": 130,
        "chars_brutos": 360000,
        "chars_markdown": 363376,
        "razao_md_bruto": 1.01,
        "tabelas_por_pagina": 0.5,
        "fracao_paginas_sem_texto": 0.0,
        "paginas_perdidas": 0,
        "fracao_chars_desconhecidos": 7831 / 363376,  # 2,16% medido
    }
    assert decidir_docling(sabesp)
    # ligadura quebrada da COPASA (43 FFFD em 8.411 chars = 0,51%): cosmético,
    # não vale re-parse — o limiar de 1% separa os dois casos reais
    copasa = dict(sabesp, fracao_chars_desconhecidos=43 / 8411, n_paginas=3)
    assert not decidir_docling(copasa)


def test_find_tables_quebrado_nao_derruba_texto_e_forca_docling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # gap-1-3 (2026-07-20): find_tables() é só a heurística de roteamento e roda
    # no MESMO try do to_markdown, ANTES dele. Se estoura — ou devolve None e o
    # `.tables` estoura nela, o caso REAL do pymupdf 1.28 numa página densa — o
    # parse clássico inteiro virava ConteudoNaoParseavel -> DLQ com ZERO texto,
    # mesmo com o to_markdown capaz de extrair. Uma métrica opcional não pode
    # derrubar a extração; a falha força o roteamento p/ o Docling (a estrutura
    # de tabela não some calada).
    import pymupdf

    monkeypatch.setattr(pymupdf.Page, "find_tables", lambda self, *a, **k: None)
    resultado = parsear_pymupdf(FR_SIMPLES)  # PDF real com texto extraível
    assert "COMPANHIA DE SANEAMENTO DE MINAS GERAIS" in resultado.texto
    assert decidir_docling(resultado.metricas)  # find_tables falho => vai p/ Docling


def test_heuristica_roteia_inflacao_para_docling() -> None:
    # métricas REAIS do e2e de 2026-07-08: o clássico transformou um gráfico
    # vetorial da TENDA (enet=1539855) em 4,7 MB de sopa de números (96x o bruto)
    tenda = {
        "n_paginas": 24,
        "chars_brutos": 49500,
        "chars_markdown": 4757583,
        "razao_md_bruto": 96.11278787878788,
        "tabelas_por_pagina": 0.125,
        "fracao_paginas_sem_texto": 0.041666666666666664,
        "paginas_perdidas": 0,
        "fracao_chars_desconhecidos": 0.0,
    }
    assert decidir_docling(tenda)
    # overhead legítimo de formatação em doc curto (Santander enet=1540606,
    # razão 2,27 medida) NÃO dispara — o limiar de inflação é 3x
    santander = {
        "n_paginas": 2,
        "chars_brutos": 3386,
        "chars_markdown": 7671,
        "razao_md_bruto": 2.265505020673361,
        "tabelas_por_pagina": 1.0,
        "fracao_paginas_sem_texto": 0.0,
        "paginas_perdidas": 0,
        "fracao_chars_desconhecidos": 0.0,
    }
    assert not decidir_docling(santander)


def test_texto_final_vazio_detectado() -> None:
    # caso real do e2e (BB enet=1535694): 3 págs escaneadas onde nem o OCR achou
    # texto — o clássico deu '' e o docling só placeholders de imagem (94 chars)
    classico = parsear_pymupdf(FIXTURES / "reuniao_bb_escaneado_1535694.pdf")
    docling_real = (FIXTURES / "docling_bb_1535694.md").read_text(encoding="utf-8")
    assert texto_final_vazio([classico.texto, docling_real])
    # doc normal nunca é vazio, mesmo que UM dos textos seja curto
    normal = parsear_pymupdf(FR_SIMPLES)
    assert not texto_final_vazio([normal.texto])
    assert not texto_final_vazio(["", normal.texto])


@docling_local
def test_parsear_docling_pdf_real() -> None:
    resultado = parsear_docling(COM_PERDA)
    assert resultado.parser == PARSER_DOCLING
    assert resultado.parser_versao
    # a Fase 0 mediu: clássico extrai 3.167 chars; o Docling recupera as tabelas (13.347)
    assert len(resultado.texto) > 8_000
    assert "Sinistralidade" in resultado.texto  # conteúdo que o clássico perdeu
    assert resultado.paginas[-1]["fim"] == len(resultado.texto)
    assert [p["pagina"] for p in resultado.paginas] == [1, 2, 3, 4]


@docling_local
def test_parsear_docling_sem_bytes_nul_em_fonte_quebrada() -> None:
    # Fixture real do bug de 2026-07-10: assembleia (enet=1362238) cujo mapa de
    # votação tem fonte que o Docling extrai como \x00 (32 ocorrências medidas).
    resultado = parsear_docling(FIXTURES / "mapa_votacao_nul_1362238.pdf")
    assert "\x00" not in resultado.texto
    assert "Mapa sint" in resultado.texto  # conteúdo continua lá
    assert resultado.paginas[-1]["fim"] == len(resultado.texto)


@docling_local
def test_docling_ocr_recupera_escaneado_real() -> None:
    resultado = parsear_docling(ESCANEADO)
    # sem OCR o doc inteiro tem 2.786 chars (só a capa tem texto nato)
    assert len(resultado.texto) > 4_000
    # o conversor é singleton: recriá-lo por documento recarregaria os modelos
    # a cada parse roteado (horas desperdiçadas no backfill)
    import parsing.pdf as modulo

    conversor_apos_primeiro = modulo._conversor_docling
    assert conversor_apos_primeiro is not None
    parsear_docling(ESCANEADO)
    assert modulo._conversor_docling is conversor_apos_primeiro
