"""Parsers de PDF da Etapa 5: pymupdf4llm clássico + Docling, com heurística de roteamento.

Realidades medidas na Fase 0 (2026-07-08, amostra estratificada de 293 docs reais
+ os 100 maiores do corpus):
- o default do pymupdf4llm 1.28 é um pipeline ML de layout (pymupdf-layout/onnx):
  ~0,6-1,3 s/página com todos os núcleos — inviável p/ 34k docs — e quebrou num
  PDF real de 282 páginas. `use_layout(False)` volta ao caminho clássico
  heurístico: 0,06 s/página (p90 0,14), zero falhas nos mesmos docs;
- o clássico preserva o conteúdo na mediana (razão md/bruto 1,01), mas em ~7% dos
  docs perde texto de tabelas (caso real: reporte SUSEP da Porto, razão 0,25 — o
  Docling recupera 13.347 chars vs 3.167);
- ~1,1% do corpus é escaneado (imagem sem texto; releases de resultados inteiros)
  → OCR via Docling (decisão do Beny em 2026-07-08: não perder info);
- mapas de votação de assembleia chegam a 19 tabelas em 4 páginas — densidade
  alta indica estrutura que o clássico achata.

O roteamento grava as métricas POR DOCUMENTO em `document_texts.metricas`: a
qualidade do corpus inteiro é auditável via SQL, não inferida da amostra.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pymupdf
import pymupdf4llm  # type: ignore[import-untyped]  # sem stubs/py.typed

pymupdf4llm.use_layout(False)  # caminho clássico: rápido, sem ML — premissa do §6.3

PARSER_PYMUPDF = "pymupdf4llm"
PARSER_DOCLING = "docling"

# Limiares calibrados na Fase 0 + auditorias do e2e (2026-07-08) — números no PROGRESS.md
RAZAO_PERDA_DOCLING = 0.8  # md/bruto abaixo disso = clássico perdeu conteúdo
RAZAO_INFLACAO_DOCLING = 3.0  # acima disso o clássico ALUCINOU estrutura (caso real
# TENDA: gráfico vetorial virou 4,7 MB de sopa de números, razão 96x; o overhead
# legítimo de formatação medido chega a 2,3x em docs curtos)
CHARS_PAGINA_SEM_TEXTO = 50  # página com menos que isso é imagem/escaneada
FRACAO_ESCANEADO = 0.5  # metade das páginas sem texto = doc escaneado (OCR)
TABELAS_POR_PAGINA_DOCLING = 2.0  # densidade que indica estrutura achatada
PAGINAS_INSPECIONADAS_TABELAS = 40  # cap do find_tables (docs de 799 págs existem)
CHARS_TEXTO_VAZIO = 100  # nenhum parser passou disso = doc sem texto útil (anomalia)
# Perda POR PÁGINA que a razão global esconde (11 de 504 docs no e2e): página com
# texto bruto real cujo slice de markdown ficou ~vazio
PAGINA_PERDIDA_CHARS_BRUTOS = 200
PAGINA_PERDIDA_CHARS_MD = 20
# Fontes sem mapeamento Unicode viram U+FFFD no markdown (degradação da ORIGEM).
# ≥1% do texto = material (caso real SABESP/EMAE: 2,16%, Docling recuperou 100%);
# abaixo é cosmético (ligadura da COPASA: 0,51%)
FRACAO_DESCONHECIDOS_DOCLING = 0.01

SEPARADOR_PAGINAS_DOCLING = "\n\n"


class ConteudoNaoParseavel(Exception):
    """O arquivo não é um PDF parseável — nunca devolver texto lixo silencioso."""


@dataclass(frozen=True)
class TextoParseado:
    parser: str
    parser_versao: str
    texto: str
    paginas: list[dict[str, int]]  # [{pagina, inicio, fim}] — citação por página (§14)
    metricas: dict[str, Any]


def versao_parser(parser: str) -> str:
    """Versão instalada da lib — chave de convivência de reprocessamentos (§18)."""
    return version(parser if parser == PARSER_DOCLING else "pymupdf4llm")


def _offsets(
    paginas_texto: list[tuple[int, str]], separador: str = ""
) -> tuple[str, list[dict[str, int]]]:
    """Concatena páginas e devolve (texto, offsets contíguos [{pagina, inicio, fim}]).

    Recebe o número REAL de cada página (1-based, validado nos dois parsers) —
    citação por página (§14) não pode depender da posição na lista.

    Remove bytes NUL aqui, ANTES dos offsets: o Postgres proíbe \\x00 em text
    (fonte quebrada real: mapa de votação enet=1362238 saiu do Docling com 32
    NULs) e limpar depois dessincronizaria offsets do texto gravado.
    """
    paginas: list[dict[str, int]] = []
    partes: list[str] = []
    cursor = 0
    for indice, (numero, parte_bruta) in enumerate(paginas_texto):
        parte = parte_bruta.replace("\x00", "")
        trecho = parte if indice == len(paginas_texto) - 1 else parte + separador
        paginas.append({"pagina": numero, "inicio": cursor, "fim": cursor + len(trecho)})
        partes.append(trecho)
        cursor += len(trecho)
    return "".join(partes), paginas


def _contar_paginas_perdidas(
    chars_por_pagina: list[int], paginas: list[dict[str, int]], texto: str
) -> int:
    """Páginas com texto bruto real cujo markdown ficou ~vazio — inclui página SEM
    chunk correspondente (nunca visto nos 700+ docs medidos, mas seria perda máxima)."""
    span_por_pagina = {span["pagina"]: span for span in paginas}
    perdidas = 0
    for numero, bruto in enumerate(chars_por_pagina, start=1):
        if bruto <= PAGINA_PERDIDA_CHARS_BRUTOS:
            continue
        span = span_por_pagina.get(numero)
        if (
            span is None
            or len(texto[span["inicio"] : span["fim"]].strip()) < PAGINA_PERDIDA_CHARS_MD
        ):
            perdidas += 1
    return perdidas


def _metricas_brutas(doc: pymupdf.Document) -> tuple[dict[str, Any], list[int]]:
    """Sinais da heurística direto do PDF (mesma medição da Fase 0) + chars por página."""
    chars_brutos = 0
    chars_por_pagina: list[int] = []  # stripped: base da checagem de perda por página
    paginas_sem_texto = 0
    n_tabelas = 0
    inspecionadas = 0
    find_tables_falhou = False
    for pagina in doc:  # type: ignore[attr-defined]  # o stub do pymupdf não declara __iter__
        texto = pagina.get_text("text")
        chars_brutos += len(texto)
        chars_por_pagina.append(len(texto.strip()))
        if len(texto.strip()) < CHARS_PAGINA_SEM_TEXTO:
            paginas_sem_texto += 1
        if pagina.number < PAGINAS_INSPECIONADAS_TABELAS:
            # find_tables é SÓ a heurística de roteamento e não pode derrubar a
            # extração de texto: no pymupdf 1.28 ele engole o erro interno e
            # devolve None numa página densa (-> `.tables` estoura). Se falhar,
            # não medimos densidade nela e forçamos o Docling — a estrutura de
            # tabela que não conseguimos medir não some calada. (gap-1-3)
            try:
                tabelas = pagina.find_tables().tables
            except Exception:
                find_tables_falhou = True
            else:
                inspecionadas += 1
                n_tabelas += len(tabelas)
    metricas = {
        "n_paginas": doc.page_count,
        "chars_brutos": chars_brutos,
        "fracao_paginas_sem_texto": paginas_sem_texto / max(doc.page_count, 1),
        "tabelas_por_pagina": n_tabelas / max(inspecionadas, 1),
        "find_tables_falhou": find_tables_falhou,
    }
    return metricas, chars_por_pagina


def parsear_pymupdf(caminho: Path) -> TextoParseado:
    """Parser padrão (97%+ do corpus): markdown clássico + offsets + métricas."""
    try:
        with pymupdf.open(caminho) as doc:  # type: ignore[no-untyped-call]
            if doc.needs_pass:
                raise ConteudoNaoParseavel(f"PDF criptografado: {caminho.name}")
            metricas, chars_por_pagina = _metricas_brutas(doc)
            try:
                chunks = pymupdf4llm.to_markdown(doc, page_chunks=True)
            except Exception:
                # o find_tables INTERNO do to_markdown também estoura em página
                # densa no pymupdf 1.28; nunca perder o texto por causa da
                # detecção de tabela — reparsear sem tabelas (table_strategy=None
                # pula o find_tables) e forçar o Docling, que recupera a estrutura.
                # Se AINDA falhar, cai no except externo (DLQ real). (gap-1-3)
                chunks = pymupdf4llm.to_markdown(doc, page_chunks=True, table_strategy=None)
                metricas["find_tables_falhou"] = True
    except ConteudoNaoParseavel:
        raise
    except Exception as excecao:  # pymupdf/pymupdf4llm têm exceções variadas demais
        raise ConteudoNaoParseavel(f"{caminho.name}: {excecao}") from excecao

    texto, paginas = _offsets([(chunk["metadata"]["page"], chunk["text"]) for chunk in chunks])
    metricas["chars_markdown"] = len(texto)
    metricas["razao_md_bruto"] = len(texto) / max(metricas["chars_brutos"], 1)
    metricas["paginas_perdidas"] = _contar_paginas_perdidas(chars_por_pagina, paginas, texto)
    metricas["fracao_chars_desconhecidos"] = texto.count("�") / max(len(texto), 1)
    return TextoParseado(
        parser=PARSER_PYMUPDF,
        parser_versao=versao_parser(PARSER_PYMUPDF),
        texto=texto,
        paginas=paginas,
        metricas=metricas,
    )


def decidir_docling(metricas: dict[str, Any]) -> bool:
    """Roteia p/ o parser pesado quando o rápido perde informação.

    Limiares calibrados com dado real (Fase 0 + auditorias do e2e). Sem cap de
    páginas: só 3 docs do corpus passam de 400 págs e um deles perde 97% do
    conteúdo no clássico — a DLQ é a rede se o Docling travar num gigante.
    """
    return bool(
        metricas["razao_md_bruto"] < RAZAO_PERDA_DOCLING
        or metricas["razao_md_bruto"] >= RAZAO_INFLACAO_DOCLING
        or metricas["fracao_paginas_sem_texto"] >= FRACAO_ESCANEADO
        or metricas["tabelas_por_pagina"] >= TABELAS_POR_PAGINA_DOCLING
        or metricas["paginas_perdidas"] >= 1
        or metricas["fracao_chars_desconhecidos"] >= FRACAO_DESCONHECIDOS_DOCLING
        or metricas.get("find_tables_falhou", False)
    )


def texto_final_vazio(textos: list[str]) -> bool:
    """Nenhum parser extraiu texto útil (caso real: escaneado onde nem o OCR acha
    nada) — o doc parseia e as linhas ficam, mas a anomalia é contada no job."""
    return all(len(texto.strip()) < CHARS_TEXTO_VAZIO for texto in textos)


_conversor_docling: Any = None  # singleton: os modelos custam ~1 min p/ carregar


def _conversor() -> Any:
    """DocumentConverter único do processo — criar por documento recarregaria os
    modelos a cada parse roteado (horas desperdiçadas no backfill)."""
    global _conversor_docling
    if _conversor_docling is None:
        from docling.document_converter import DocumentConverter

        _conversor_docling = DocumentConverter()
    return _conversor_docling


def parsear_docling(caminho: Path) -> TextoParseado:
    """Parser pesado (Docling + OCR): tabelas estruturadas e escaneados. Import tardio:
    carregar torch/modelos custa ~1 min e só os docs roteados pagam esse preço."""
    try:
        # o docling loga progresso em stderr; o job tem seu próprio registro
        with redirect_stderr(io.StringIO()):
            documento = _conversor().convert(caminho).document
        partes = [
            (numero, documento.export_to_markdown(page_no=numero))
            for numero in sorted(documento.pages)
        ]
    except Exception as excecao:
        raise ConteudoNaoParseavel(f"{caminho.name}: {excecao}") from excecao

    texto, paginas = _offsets(partes, separador=SEPARADOR_PAGINAS_DOCLING)
    return TextoParseado(
        parser=PARSER_DOCLING,
        parser_versao=versao_parser(PARSER_DOCLING),
        texto=texto,
        paginas=paginas,
        metricas={"n_paginas": len(partes), "chars_markdown": len(texto)},
    )
