"""Parse do FRE: pacote bruto → PDF da seção 4.1 → markdown limpo → fatores.

Duas ERAS de contêiner (achado da Fase 0 do ciclo 9.2, 2026-07-14):
- **Nova (2023+)**: ZIP com XML plano onde cada seção do Anexo 24 é um PDF
  base64 em tag nomeada — a 4.1 mora em `<DescricaoFatoresRisco>`. O XML
  MENTE o encoding (declara utf-8 com bytes latin-1) → extração por regex
  sobre BYTES (base64 e nomes de tag são ASCII).
- **Antiga (2021-22, Empresas.NET)**: ZIP com `.fre` aninhado (outro ZIP)
  onde `AnexoDocumento.xml` lista ~110 anexos identificados por número de
  quadro interno — **quadro 805 = seção 4.1** (estável entre anos; validado
  em 2021 e 2022). O conteúdo é autodescritivo e vira invariante: a primeira
  página do PDF precisa começar com "4.1" ANCORADO ("14.1" não passa — a
  sonda da Fase 0 pegou exatamente esse falso match).

Depois da extração as eras convergem: PDF → markdown (parser clássico da
Etapa 5, funções puras de parsing/pdf.py) → **limpeza de lixo de página**
(cabeçalho/rodapé "Formulário de Referência ... Versão: N" / "PÁGINA: X de Y"
entra no MEIO dos corpos e mudaria o hash de todo fator todo ano — revisão
adversarial) → segmentação por headings tipográficos (categorias do Anexo 24
como esqueleto; título-frase por heading; preâmbulo em bucket próprio) →
**invariantes com quarentena** (nunca red flag fantasma de segmentação ruim).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import re
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

import pymupdf
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import FreDoc, FreFator
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from parsing.pdf import parsear_pymupdf, versao_parser

JOB_PARSE_FRE = "parse_fre"
SECAO_41 = "4.1"
QUADRO_41_ANTIGO = 805  # número de quadro do Empresas.NET p/ a 4.1 (validado 2021-22)
VERSAO_SEGMENTADOR = "fre-seg-v1"

MINIMO_FATORES = 15
MAXIMO_FATORES = 150
TITULO_MINIMO_CHARS = 25
TITULO_MEDIANA_MAXIMA = 300
CATEGORIA_MAXIMO_CHARS = 80
CORPO_MINIMO_CHARS = 40

_MEMBRO_FRE_ANTIGO = re.compile(r"\.fre$", re.I)
_MEMBRO_XML_NOVO = re.compile(r"FRE.*\.xml$", re.I)
_BLOCO_41_NOVO = re.compile(
    rb"<DescricaoFatoresRisco>.*?<ImagemObjetoArquivoPdf>([^<]+)</ImagemObjetoArquivoPdf>",
    re.S,
)
_BLOCO_41_ANTIGO = re.compile(
    rb"<AnexoDocumento>\s*<NumeroQuadroRelacionado>805<.*?"
    rb"<ImagemObjetoArquivoPdf>([^<]+)</ImagemObjetoArquivoPdf>.*?</AnexoDocumento>",
    re.S,
)
_INICIO_41 = re.compile(r"4\.1\.?\s")
_OUTRA_SECAO = re.compile(r"^(\d{1,2})\.(\d{1,2})\.?\s")
_LINHA_NEGRITO = re.compile(r"^\s*(?:#{1,6}\s+)?\*\*")
_SO_NEGRITO = re.compile(r"\*\*.*?\*\*")
_CATEGORIA = re.compile(r"^\(?[a-z][\)\.]\s*\S", re.I)
_ENUNCIADO_SECAO = re.compile(r"^4\.\d")
_LINHA_SO_NUMERO = re.compile(r"^\d{1,3}$")
_PADROES_LIXO = (
    re.compile(r"^Formulário de Referência\b", re.I),
    re.compile(r"^vers[ãa]o\s*:?\s*\d+$", re.I),
    re.compile(r"^p[áa]gina[:\s]", re.I),
)
_TAGS_HTML = re.compile(r"<[^>]+>")
_MARCACAO_MD = re.compile(r"[#*_`]+")
_NUMEROS = re.compile(r"\d+(?:[.,]\d+)*")


class SecaoNaoEncontrada(Exception):
    """O pacote não contém a seção 4.1 extraível (falha explícita, nunca silêncio)."""


class SegmentacaoForaDosInvariantes(Exception):
    """A segmentação não passou nos invariantes — documento em quarentena."""


def extrair_pdf_secao_41(pacote: bytes) -> bytes:
    """Detecta a era do pacote e devolve os bytes do PDF da seção 4.1."""
    try:
        with zipfile.ZipFile(io.BytesIO(pacote)) as z:
            nomes = z.namelist()
            membro_fre = next((n for n in nomes if _MEMBRO_FRE_ANTIGO.search(n)), None)
            if membro_fre is not None:  # era antiga: .fre aninhado
                with zipfile.ZipFile(io.BytesIO(z.read(membro_fre))) as z_fre:
                    anexo = z_fre.read("AnexoDocumento.xml")
                bloco = _BLOCO_41_ANTIGO.search(anexo)
            else:  # era nova: XML plano (regex sobre BYTES — o encoding mente)
                membro_xml = next(
                    (
                        n
                        for n in nomes
                        if _MEMBRO_XML_NOVO.search(Path(n).name) and "Cadastral" not in n
                    ),
                    None,
                )
                if membro_xml is None:
                    msg = f"pacote sem XML de FRE (membros: {nomes[:5]})"
                    raise SecaoNaoEncontrada(msg)
                bloco = _BLOCO_41_NOVO.search(z.read(membro_xml))
    except zipfile.BadZipFile as exc:
        msg = f"pacote não é ZIP válido: {exc}"
        raise SecaoNaoEncontrada(msg) from exc
    if bloco is None:
        msg = "bloco da seção 4.1 ausente no pacote"
        raise SecaoNaoEncontrada(msg)

    pdf = base64.b64decode(bloco.group(1))
    if pdf[:5] != b"%PDF-":
        msg = "anexo da 4.1 não é PDF"
        raise SecaoNaoEncontrada(msg)
    # invariante de conteúdo autodescritivo, ANCORADO por linha ("14.1" não passa)
    doc = pymupdf.open(stream=pdf, filetype="pdf")  # type: ignore[no-untyped-call]
    primeira_pagina = doc[0].get_text()  # type: ignore[no-untyped-call]
    doc.close()  # type: ignore[no-untyped-call]
    # invariante ANTI-SEÇÃO-ERRADA: aceitamos preâmbulo sem enunciado (GMAT,
    # WEG e Vale não repetem o "4.1. Descrever..." — achado do e2e); rejeitamos
    # apenas quando o conteúdo declara OUTRO número de seção (pega o caso 14.1
    # da sonda da Fase 0 e qualquer anexo trocado).
    linhas_iniciais = [ln.strip() for ln in primeira_pagina.splitlines() if ln.strip()][:8]
    for ln in linhas_iniciais:
        m = _OUTRA_SECAO.match(ln)
        if m and (m.group(1), m.group(2)) != ("4", "1"):
            msg = f"conteúdo declara outra seção ({m.group(0)!r}): {ln[:80]!r}"
            raise SecaoNaoEncontrada(msg)
    return pdf


# ------------------------------------------------------------------ limpeza


def limpar_lixo_de_pagina(texto: str, n_paginas: int) -> str:
    """Remove cabeçalho/rodapé/nº de página ANTES da segmentação.

    Sem isso o lixo entra no meio dos corpos em posição diferente a cada
    re-render e o hash de praticamente todo fator mudaria todo ano.
    """
    linhas = texto.split("\n")
    contagem = Counter(ln.strip() for ln in linhas if ln.strip() and len(ln.strip()) < 120)
    limiar = max(3, n_paginas // 2)
    frequentes = {ln for ln, n in contagem.items() if n >= limiar and not ln.startswith("#")}
    saida = []
    for linha in linhas:
        st = linha.strip()
        if st and (
            st in frequentes
            or _LINHA_SO_NUMERO.match(st)
            or any(p.match(st) for p in _PADROES_LIXO)
        ):
            continue
        saida.append(linha)
    return "\n".join(saida)


def _normalizar(texto: str) -> str:
    sem_tags = _TAGS_HTML.sub(" ", texto)
    sem_marcacao = _MARCACAO_MD.sub("", sem_tags)
    return " ".join(sem_marcacao.casefold().split())


def hash_do_corpo(texto: str) -> str:
    return hashlib.sha256(_normalizar(texto).encode()).hexdigest()


def hash_mascarado_do_corpo(texto: str) -> str:
    """Dígitos → placeholder: atualização anual de números/datas não muda o hash."""
    mascarado = _NUMEROS.sub("9", _normalizar(texto))
    return hashlib.sha256(mascarado.encode()).hexdigest()


# -------------------------------------------------------------- segmentação


@dataclass(frozen=True)
class FatorSegmentado:
    bucket: str  # "preambulo" | "fator"
    categoria: str | None
    titulo: str | None
    corpo: str
    ordem: int
    offset_inicio: int
    offset_fim: int
    hash: str
    hash_mascarado: str


@dataclass(frozen=True)
class ResultadoParse41:
    fatores: list[FatorSegmentado]
    markdown: str  # já limpo — os offsets apontam para ele
    parser_versao: str


def _texto_do_heading(cru: str) -> str:
    return " ".join(_MARCACAO_MD.sub("", _TAGS_HTML.sub(" ", cru)).split())


def _linha_toda_negrito(linha: str) -> bool:
    """A linha inteira é heading tipográfico (negrito/heading), não prosa."""
    st = linha.strip()
    if not st or not _LINHA_NEGRITO.match(st):
        return False
    resto = _SO_NEGRITO.sub("", st)
    resto = _TAGS_HTML.sub("", resto)
    return not re.search(r"[A-Za-zÀ-ÿ0-9]", _MARCACAO_MD.sub("", resto))


def _runs_de_heading(linhas: list[str]) -> list[tuple[int, int]]:
    """Índices (início, fim exclusivo) de runs de linhas consecutivas em negrito.

    O parser da Etapa 5 (page_chunks) emite título como LINHAS EM NEGRITO —
    não headings `#` — e um título longo quebra em 2-3 linhas consecutivas
    (achado real na Direcional 2025). O run é a unidade de heading.
    """
    runs = []
    i = 0
    while i < len(linhas):
        if _linha_toda_negrito(linhas[i]):
            j = i
            while j < len(linhas):
                if _linha_toda_negrito(linhas[j]):
                    j += 1
                elif not linhas[j].strip() and (
                    j + 1 < len(linhas) and _linha_toda_negrito(linhas[j + 1])
                ):
                    j += 1  # título quebrado com linha em branco no meio (caso real)
                else:
                    break
            runs.append((i, j))
            i = j
        else:
            i += 1
    return runs


def segmentar_fatores(md_limpo: str) -> list[FatorSegmentado]:
    """Runs de heading tipográfico → (categoria, título, corpo) com offsets."""
    linhas = md_limpo.split("\n")
    offsets = []
    pos = 0
    for linha in linhas:
        offsets.append(pos)
        pos += len(linha) + 1

    unidades: list[dict[str, object]] = []
    for ini_run, fim_run in _runs_de_heading(linhas):
        inicio = ini_run
        texto_primeira = _texto_do_heading(linhas[inicio])
        eh_cat_primeira = bool(
            _CATEGORIA.match(texto_primeira) and len(texto_primeira) <= CATEGORIA_MAXIMO_CHARS
        )
        if eh_cat_primeira and fim_run - inicio > 1:
            # categoria colada no título do 1º fator: destaca a 1ª linha
            unidades.append(
                {"tipo": "categoria", "texto": texto_primeira, "ini": inicio, "fim": inicio + 1}
            )
            inicio += 1
        texto = _texto_do_heading(" ".join(linhas[k] for k in range(inicio, fim_run)))
        if not texto:
            continue
        if _CATEGORIA.match(texto) and len(texto) <= CATEGORIA_MAXIMO_CHARS:
            unidades.append({"tipo": "categoria", "texto": texto, "ini": inicio, "fim": fim_run})
        elif _ENUNCIADO_SECAO.match(texto):
            unidades.append({"tipo": "enunciado", "texto": texto, "ini": inicio, "fim": fim_run})
        elif len(texto) >= TITULO_MINIMO_CHARS:
            unidades.append({"tipo": "titulo", "texto": texto, "ini": inicio, "fim": fim_run})
        # run curto que não é categoria/título: negrito de ênfase do corpo — ignora

    # título quebrado por QUEBRA DE PÁGINA: a 1ª metade não termina em
    # pontuação final e a próxima unidade também é título, sem corpo entre elas
    # (2 casos reais na Direcional 2025) — emenda determinística.
    fundidas: list[dict[str, object]] = []
    for unidade in unidades:
        if fundidas:
            anterior = fundidas[-1]
            texto_ant = str(anterior["texto"])
            entre = md_limpo[
                offsets[int(str(anterior["fim"]))]
                if int(str(anterior["fim"])) < len(linhas)
                else len(md_limpo) : offsets[int(str(unidade["ini"]))]
            ]
            if (
                anterior["tipo"] == "titulo"
                and unidade["tipo"] == "titulo"
                and not entre.strip()
                and not texto_ant.rstrip().endswith((".", "!", "?", ":", '"'))
            ):
                anterior["texto"] = f"{texto_ant} {unidade['texto']}"
                anterior["fim"] = unidade["fim"]
                continue
        fundidas.append(dict(unidade))
    unidades = fundidas

    segmentos: list[dict[str, object]] = []
    categoria_atual: str | None = None
    atual: dict[str, object] = {
        "bucket": "preambulo",
        "categoria": None,
        "titulo": None,
        "inicio": 0,
    }
    for unidade in unidades:
        atual["fim"] = offsets[int(str(unidade["ini"]))]
        segmentos.append(atual)
        fim_run = int(str(unidade["fim"]))
        inicio_corpo = offsets[fim_run] if fim_run < len(linhas) else len(md_limpo)
        if unidade["tipo"] == "categoria":
            categoria_atual = str(unidade["texto"])
            atual = {
                "bucket": "preambulo",
                "categoria": categoria_atual,
                "titulo": None,
                "inicio": inicio_corpo,
            }
        elif unidade["tipo"] == "enunciado":
            atual = {
                "bucket": "preambulo",
                "categoria": categoria_atual,
                "titulo": None,
                "inicio": inicio_corpo,
            }
        else:
            atual = {
                "bucket": "fator",
                "categoria": categoria_atual,
                "titulo": str(unidade["texto"]),
                "inicio": inicio_corpo,
            }
    atual["fim"] = len(md_limpo)
    segmentos.append(atual)

    fatores: list[FatorSegmentado] = []
    ordem = 0
    for seg in segmentos:
        inicio = int(str(seg["inicio"]))
        fim = int(str(seg["fim"]))
        corpo = md_limpo[inicio:fim]
        if seg["bucket"] == "preambulo" and not corpo.strip():
            continue  # intervalo vazio entre categoria e primeiro fator
        fatores.append(
            FatorSegmentado(
                bucket=str(seg["bucket"]),
                categoria=seg["categoria"] if seg["categoria"] is None else str(seg["categoria"]),
                titulo=seg["titulo"] if seg["titulo"] is None else str(seg["titulo"]),
                corpo=corpo,
                ordem=ordem,
                offset_inicio=inicio,
                offset_fim=fim,
                hash=hash_do_corpo(corpo),
                hash_mascarado=hash_mascarado_do_corpo(corpo),
            )
        )
        ordem += 1
    return fatores


def _motivo_quarentena(fatores: list[FatorSegmentado]) -> str | None:
    """Invariantes da segmentação; motivo explícito quando falham."""
    reais = [f for f in fatores if f.bucket == "fator"]
    if not MINIMO_FATORES <= len(reais) <= MAXIMO_FATORES:
        return f"n_fatores={len(reais)} fora de [{MINIMO_FATORES},{MAXIMO_FATORES}]"
    categorias = {f.categoria for f in reais if f.categoria is not None}
    if any(not _CATEGORIA.match(c) for c in categorias):
        return f"categoria fora do padrão do Anexo 24: {sorted(categorias)[:4]}"
    vazios = sum(1 for f in reais if len(f.corpo.strip()) < CORPO_MINIMO_CHARS)
    if vazios:
        return f"{vazios} fatores com corpo abaixo de {CORPO_MINIMO_CHARS} chars"
    mediana_titulo = median(len(f.titulo or "") for f in reais)
    if not TITULO_MINIMO_CHARS <= mediana_titulo <= TITULO_MEDIANA_MAXIMA:
        return f"mediana de título {mediana_titulo:.0f} fora de faixa"
    return None


def parsear_secao_41(pdf: bytes) -> ResultadoParse41:
    """PDF da 4.1 → markdown limpo → fatores validados (ou quarentena)."""
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf)
        caminho = Path(tmp.name)
    try:
        parseado = parsear_pymupdf(caminho)
    finally:
        caminho.unlink(missing_ok=True)
    md_limpo = limpar_lixo_de_pagina(parseado.texto, n_paginas=len(parseado.paginas))
    fatores = segmentar_fatores(md_limpo)
    motivo = _motivo_quarentena(fatores)
    if motivo is not None:
        raise SegmentacaoForaDosInvariantes(motivo)
    return ResultadoParse41(
        fatores=fatores,
        markdown=md_limpo,
        parser_versao=f"{parseado.parser_versao}+{VERSAO_SEGMENTADOR}",
    )


# ---------------------------------------------------------------------- job


@dataclass(frozen=True)
class ResultadoJobParseFre:
    parseados: int
    falhas: int


def _pendentes(sessao: Session, parser_versao: str, reprocessar: bool) -> list[FreDoc]:
    from core.models import DeadLetter

    # Gate pela versão COMPLETA (lib+segmentador), igualdade exata: um bump de
    # VERSAO_SEGMENTADOR precisa reprocessar tanto quanto um bump da lib. Prefixo
    # LIKE só da lib deixaria o bump de segmentador virar no-op silencioso.
    tem_fatores = (
        sa.select(FreFator.id)
        .where(
            FreFator.fre_doc_id == FreDoc.id,
            FreFator.secao == SECAO_41,
            FreFator.parser_versao == parser_versao,
        )
        .exists()
    )
    consulta = (
        sa.select(FreDoc)
        .where(FreDoc.status.in_(["baixado", "parseado"]), ~tem_fatores)
        .order_by(FreDoc.id_doc)
    )
    if not reprocessar:
        carta_aberta = (
            sa.select(DeadLetter.id)
            .where(
                DeadLetter.job == JOB_PARSE_FRE,
                DeadLetter.referencia == sa.cast(FreDoc.id_doc, sa.String),
                DeadLetter.resolvido_em.is_(None),
            )
            .exists()
        )
        consulta = consulta.where(~carta_aberta)
    return list(sessao.execute(consulta).scalars())


def executar_parse_fre(
    engine: sa.Engine,
    *,
    raiz: Path | None = None,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
) -> ResultadoJobParseFre:
    """Extrai e segmenta a 4.1 de todos os pacotes baixados (transação por doc)."""
    raiz = raiz or Settings().raw_storage_dir
    parser_versao = f"{versao_parser('pymupdf4llm')}+{VERSAO_SEGMENTADOR}"
    agora = datetime.now(tz=UTC)
    parseados = falhas = 0

    with registrar_execucao(engine, JOB_PARSE_FRE) as execucao:
        with Session(engine) as sessao:
            pendentes = _pendentes(sessao, parser_versao, reprocessar_falhas)
        quarentenas: list[dict[str, object]] = []
        for doc in pendentes[:limite]:
            try:
                if doc.raw_path is None:
                    msg = "fre_doc baixado sem raw_path"
                    raise SecaoNaoEncontrada(msg)
                pacote = (raiz / doc.raw_path).read_bytes()
                resultado = parsear_secao_41(extrair_pdf_secao_41(pacote))
                with Session(engine) as sessao, sessao.begin():
                    for fator in resultado.fatores:
                        valores = {
                            "bucket": fator.bucket,
                            "categoria": fator.categoria,
                            "titulo": fator.titulo,
                            "corpo": fator.corpo,
                            "hash": fator.hash,
                            "hash_mascarado": fator.hash_mascarado,
                            "offset_inicio": fator.offset_inicio,
                            "offset_fim": fator.offset_fim,
                        }
                        sessao.execute(
                            insert(FreFator)
                            .values(
                                fre_doc_id=doc.id,
                                secao=SECAO_41,
                                parser_versao=resultado.parser_versao,
                                ordem=fator.ordem,
                                criado_em=agora,
                                **valores,
                            )
                            .on_conflict_do_update(
                                index_elements=[
                                    "fre_doc_id",
                                    "secao",
                                    "parser_versao",
                                    "ordem",
                                ],
                                set_=valores,
                            )
                        )
                    sessao.execute(
                        sa.update(FreDoc).where(FreDoc.id == doc.id).values(status="parseado")
                    )
                    resolver_carta_dlq(sessao, JOB_PARSE_FRE, str(doc.id_doc))
                parseados += 1
            except (SecaoNaoEncontrada, SegmentacaoForaDosInvariantes, Exception) as exc:
                falhas += 1
                quarentenas.append({"id_doc": doc.id_doc, "motivo": repr(exc)[:200]})
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_PARSE_FRE, str(doc.id_doc), repr(exc))
        execucao.docs_processados = parseados
        execucao.erros = {"quarentenas": quarentenas} if quarentenas else None
    return ResultadoJobParseFre(parseados=parseados, falhas=falhas)


def main() -> int:
    parser = argparse.ArgumentParser(description="Parse da seção 4.1 dos FREs baixados")
    parser.add_argument("--limite", type=int, default=None)
    parser.add_argument("--reprocessar-falhas", action="store_true")
    args = parser.parse_args()

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    resultado = executar_parse_fre(
        engine, limite=args.limite, reprocessar_falhas=args.reprocessar_falhas
    )
    print(f"parse_fre: {resultado.parseados} parseados, {resultado.falhas} falhas/quarentenas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
