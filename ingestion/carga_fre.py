"""Carga de metadados + download de pacotes do FRE — ciclo 9.2 da Etapa 9.

O dataset `fre_cia_aberta_{ano}.zip` (dados.cvm.gov.br) traz o CSV principal
com uma linha por ENTREGA (reapresentações convivem: Direcional 2023 tem
v1-v10) e o `LINK_DOC` para o pacote completo no rad. Armadilhas reais da
Fase 0 (2026-07-14): o download só responde em `https://www.rad.cvm.gov.br`
com User-Agent de navegador; o content-type MENTE (`text/html` servindo ZIP)
→ classificação por magic bytes `PK`, nunca por header (padrão da Etapa 3).

Metadados são carregados para o UNIVERSO inteiro (barato e deixa o backfill
pronto); o download dos pacotes é restrito às empresas-alvo (`--empresas`,
default: as 5 empresas-teste). Upsert idempotente por `id_doc` que NUNCA toca
status/raw_path/sha256 (progresso do pipeline é intocável — padrão Etapa 2).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import time
import zipfile
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy as sa
from pydantic import BaseModel, ValidationError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, FreDoc
from ingestion.download_pdfs import PaginaDeErroRad, classificar_conteudo, cliente_rad
from ingestion.http import get_com_retry
from ingestion.ipe import ENCODING_CVM, meia_noite_sp
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_CARGA_FRE = "carga_fre"
URL_FRE_META_ZIP = (
    "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FRE/DADOS/fre_cia_aberta_{ano}.zip"
)
ANO_INICIAL_FRE = 2021  # início do histórico do produto (§5.1: 3-4 anos)
EMPRESAS_TESTE_CVM = (4170, 5410, 8672, 21350, 25186)  # Vale, WEG, IGTI, DIRR, GMAT
PAUSA_ENTRE_DOWNLOADS_SEGUNDOS = 0.5


class LinhaFre(BaseModel):
    """Uma entrega de FRE nos metadados anuais da CVM."""

    cnpj: str
    codigo_cvm: int
    denominacao: str
    dt_refer: date
    versao: int
    id_doc: int  # NumeroSequencialDocumento — identidade única da entrega
    dt_receb: date  # precisão diária, como o IPE
    link: str


def parse_fre_meta(dados: bytes) -> tuple[list[LinhaFre], int]:
    """Parseia o CSV principal do dataset FRE (latin-1, ';' — §15.1) → (linhas, invalidas).

    Resiliência POR LINHA (como VLMO/D3): uma entrega com valor sujo (CD_CVM/
    VERSAO/ID_DOC/data inválidos) é CONTADA e pulada — uma linha não pode abortar
    a carga do universo inteiro e travar a fase de download. Coluna faltando
    (esquema errado) ainda levanta KeyError.
    """
    leitor = csv.DictReader(io.StringIO(dados.decode(ENCODING_CVM)), delimiter=";")
    linhas = []
    invalidas = 0
    for registro in leitor:
        try:
            linha = LinhaFre(
                cnpj=registro["CNPJ_CIA"],
                codigo_cvm=int(registro["CD_CVM"]),
                denominacao=registro["DENOM_CIA"],
                dt_refer=date.fromisoformat(registro["DT_REFER"]),
                versao=int(registro["VERSAO"]),
                id_doc=int(registro["ID_DOC"]),
                dt_receb=date.fromisoformat(registro["DT_RECEB"]),
                link=registro["LINK_DOC"],
            )
        except (ValueError, ValidationError):
            invalidas += 1  # valor sujo numa linha: contado, nunca mudo
            continue
        linhas.append(linha)
    return linhas, invalidas


def baixar_fre_meta(
    cliente: httpx.Client, ano: int, espera: Callable[[float], None] = time.sleep
) -> bytes | None:
    """Baixa o ZIP anual de metadados e devolve o CSV principal (404 → None)."""
    resposta = get_com_retry(cliente, URL_FRE_META_ZIP.format(ano=ano), espera)
    if resposta.status_code == 404:
        return None
    resposta.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resposta.content)) as pacote:
        return pacote.read(f"fre_cia_aberta_{ano}.csv")


def carregar_fre_docs(engine: sa.Engine, linhas: Iterable[LinhaFre]) -> tuple[int, int]:
    """Upsert por id_doc; devolve (gravados, fora_do_universo)."""
    agora = datetime.now(tz=UTC)
    gravados = fora = 0
    with Session(engine) as sessao, sessao.begin():
        empresas = {
            codigo: id_
            for codigo, id_ in sessao.execute(sa.select(Company.codigo_cvm, Company.id)).all()
        }
        for linha in linhas:
            company_id = empresas.get(linha.codigo_cvm)
            if company_id is None:
                fora += 1
                continue
            metadados_cvm = {
                "company_id": company_id,
                "dt_refer": linha.dt_refer,
                "versao": linha.versao,
                "dt_receb": meia_noite_sp(linha.dt_receb),
                "link_download": linha.link,
            }
            sessao.execute(
                insert(FreDoc)
                .values(
                    id_doc=linha.id_doc,
                    status="descoberto",
                    criado_em=agora,
                    **metadados_cvm,
                )
                .on_conflict_do_update(index_elements=[FreDoc.id_doc], set_=metadados_cvm)
            )
            gravados += 1
    return gravados, fora


def url_segura_rad(link: str) -> str:
    """O LINK_DOC do CSV vem em http:// e o rad RESETA http (Fase 0) — https."""
    return link.replace("http://www.rad.cvm.gov.br", "https://www.rad.cvm.gov.br", 1)


def chave_fre(ano: int, id_doc: int, extensao: str = "zip") -> str:
    """Chave relativa no storage bruto — mesma nos buckets do deploy."""
    return f"fre/{ano}/{id_doc}.{extensao}"


@dataclass(frozen=True)
class ResultadoDownloadFre:
    baixados: int
    falhas: int
    anomalias: int  # conteúdo que não é ZIP nem página de erro (preservado .bin)


def baixar_pacotes_fre(
    engine: sa.Engine,
    cliente: httpx.Client,
    *,
    raiz: Path,
    codigos_cvm: Collection[int] = EMPRESAS_TESTE_CVM,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
    apenas_ultimas: bool = False,
    espera: Callable[[float], None] = time.sleep,
) -> ResultadoDownloadFre:
    """Baixa os pacotes pendentes das empresas-alvo (transação por documento).

    `apenas_ultimas` restringe à ÚLTIMA versão de cada (empresa, ano) — o que
    o diff consome; as demais reapresentações ficam nos metadados e podem ser
    baixadas depois sem migração (a Vale tem 105 entregas em 6 anos).
    """
    statuses = ["descoberto", "falha"] if reprocessar_falhas else ["descoberto"]
    with Session(engine) as sessao:
        pendentes = sessao.execute(
            sa.select(
                FreDoc.id,
                FreDoc.id_doc,
                FreDoc.dt_refer,
                FreDoc.link_download,
                FreDoc.versao,
                FreDoc.company_id,
            )
            .join(Company, Company.id == FreDoc.company_id)
            .where(Company.codigo_cvm.in_(codigos_cvm), FreDoc.status.in_(statuses))
            .order_by(FreDoc.id_doc)
        ).all()
    if apenas_ultimas:
        ultimas: dict[tuple[int, int], sa.Row[Any]] = {}
        for pendente in pendentes:
            chave_ano = (pendente.company_id, pendente.dt_refer.year)
            atual = ultimas.get(chave_ano)
            if atual is None or pendente.versao > atual.versao:
                ultimas[chave_ano] = pendente
        pendentes = sorted(ultimas.values(), key=lambda p: int(p.id_doc))

    baixados = falhas = anomalias = 0
    for pendente in pendentes[:limite]:
        try:
            resposta = get_com_retry(cliente, url_segura_rad(pendente.link_download), espera)
            resposta.raise_for_status()
            conteudo = resposta.content
            if conteudo[:2] == b"PK":
                extensao = "zip"
            elif classificar_conteudo(conteudo) == "html":
                # HTTP 200 com página de erro (armadilha real da Etapa 3)
                msg = f"rad devolveu página de erro para o FRE {pendente.id_doc}"
                raise PaginaDeErroRad(msg)
            else:
                extensao = "bin"
            if extensao == "bin":
                anomalias += 1
            chave = chave_fre(pendente.dt_refer.year, pendente.id_doc, extensao)
            destino = raiz / chave
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(conteudo)
            with Session(engine) as sessao, sessao.begin():
                sessao.execute(
                    sa.update(FreDoc)
                    .where(FreDoc.id == pendente.id)
                    .values(
                        raw_path=chave,
                        sha256=hashlib.sha256(conteudo).hexdigest(),
                        status="baixado",
                    )
                )
                resolver_carta_dlq(sessao, JOB_CARGA_FRE, str(pendente.id_doc))
            baixados += 1
        except Exception as exc:  # falha isolada vira carta; o lote segue (§18)
            falhas += 1
            with Session(engine) as sessao, sessao.begin():
                sessao.execute(
                    sa.update(FreDoc).where(FreDoc.id == pendente.id).values(status="falha")
                )
                registrar_carta_dlq(sessao, JOB_CARGA_FRE, str(pendente.id_doc), repr(exc))
        espera(PAUSA_ENTRE_DOWNLOADS_SEGUNDOS)
    return ResultadoDownloadFre(baixados=baixados, falhas=falhas, anomalias=anomalias)


def executar_carga_fre(
    engine: sa.Engine,
    *,
    anos: Collection[int],
    codigos_cvm: Collection[int] = EMPRESAS_TESTE_CVM,
    so_metadados: bool = False,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
    apenas_ultimas: bool = False,
    cliente_dados: httpx.Client | None = None,
    cliente_pacotes: httpx.Client | None = None,
    espera: Callable[[float], None] = time.sleep,
) -> tuple[int, ResultadoDownloadFre]:
    """Job completo: metadados do universo + pacotes das empresas-alvo."""
    settings = Settings()
    with registrar_execucao(engine, JOB_CARGA_FRE) as execucao:
        erros: dict[str, object] = {}
        gravados_total = 0
        fora_total = 0
        anos_sem_arquivo: list[int] = []

        invalidas_total = 0
        proprio_dados = cliente_dados is None
        cliente_dados = cliente_dados or httpx.Client(timeout=120.0, follow_redirects=True)
        try:
            for ano in sorted(anos):
                dados = baixar_fre_meta(cliente_dados, ano, espera)
                if dados is None:
                    anos_sem_arquivo.append(ano)
                    continue
                linhas, invalidas = parse_fre_meta(dados)
                invalidas_total += invalidas
                gravados, fora = carregar_fre_docs(engine, linhas)
                gravados_total += gravados
                fora_total += fora
        finally:
            if proprio_dados:
                cliente_dados.close()

        resultado = ResultadoDownloadFre(baixados=0, falhas=0, anomalias=0)
        if not so_metadados:
            proprio_pacotes = cliente_pacotes is None
            cliente_pacotes = cliente_pacotes or cliente_rad()
            try:
                resultado = baixar_pacotes_fre(
                    engine,
                    cliente_pacotes,
                    raiz=settings.raw_storage_dir,
                    codigos_cvm=codigos_cvm,
                    limite=limite,
                    reprocessar_falhas=reprocessar_falhas,
                    apenas_ultimas=apenas_ultimas,
                    espera=espera,
                )
            finally:
                if proprio_pacotes:
                    cliente_pacotes.close()

        erros["fora_do_universo"] = fora_total
        if invalidas_total:
            erros["linhas_invalidas_metadados"] = invalidas_total
        if anos_sem_arquivo:
            erros["anos_sem_arquivo"] = anos_sem_arquivo
        if resultado.anomalias:
            erros["anomalias_nao_zip"] = resultado.anomalias
        execucao.docs_processados = gravados_total + resultado.baixados
        execucao.erros = erros
    return gravados_total, resultado


def main() -> int:
    ano_corrente = datetime.now(tz=UTC).year
    parser = argparse.ArgumentParser(description="Carga de metadados + pacotes do FRE")
    parser.add_argument(
        "--anos",
        type=int,
        nargs="*",
        default=list(range(ANO_INICIAL_FRE, ano_corrente + 1)),
    )
    parser.add_argument(
        "--empresas",
        type=int,
        nargs="*",
        default=list(EMPRESAS_TESTE_CVM),
        help="códigos CVM cujas entregas terão o pacote baixado",
    )
    parser.add_argument("--so-metadados", action="store_true")
    parser.add_argument("--apenas-ultimas", action="store_true")
    parser.add_argument("--limite", type=int, default=None)
    parser.add_argument("--reprocessar-falhas", action="store_true")
    args = parser.parse_args()

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    gravados, resultado = executar_carga_fre(
        engine,
        anos=args.anos,
        codigos_cvm=tuple(args.empresas),
        so_metadados=args.so_metadados,
        limite=args.limite,
        reprocessar_falhas=args.reprocessar_falhas,
        apenas_ultimas=args.apenas_ultimas,
    )
    print(
        f"fre: {gravados} entregas carregadas | pacotes: {resultado.baixados} baixados,"
        f" {resultado.falhas} falhas, {resultado.anomalias} anomalias"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
