"""Carga dos metadados IPE em documents: upsert idempotente + vínculo de versões (§12.3).

Uso (o job incremental — baixa os ZIPs do ano corrente e do anterior, os únicos
que a CVM atualiza semanalmente):

    uv run python -m ingestion.carga_ipe

Backfill de histórico: `--anos 2023 2024 2025 2026`. Offline: `--arquivo` repetível
com CSVs locais. Re-rodar nunca duplica (§15.11): documentos conflitam por
protocolo_cvm. A carga NUNCA toca `status`, `raw_path`, `sha256` nem desfaz
progresso do pipeline — só metadados da CVM são atualizados. O vínculo de
substituição é recomputado sobre o banco inteiro a cada carga (autocorretivo).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, Document
from ingestion.ipe import (
    DocumentoVersao,
    LinhaIpe,
    ResultadoParseIpe,
    baixar_ipe,
    filtrar_ipe,
    meia_noite_sp,
    parse_ipe,
    vincular_versoes,
)
from ingestion.pipeline import registrar_execucao

JOB_CARGA_IPE = "carga_ipe"


@dataclass(frozen=True)
class ResultadoCargaIpe:
    documentos: int  # linhas upserted em documents
    vinculos: int  # documentos com substituido_por_id preenchido após o revínculo
    grupos_ambiguos: int  # grupos de versão sem vínculo por ambiguidade
    sem_protocolo: int  # linhas do CSV puladas por não terem chave de idempotência
    categoria_ignorada: int  # linhas fora das categorias relevantes (§15.9)
    fora_do_universo: int  # linhas de empresas que não cobrimos


def carregar_documentos(engine: sa.Engine, linhas: Sequence[LinhaIpe]) -> int:
    """Grava os metadados (upsert por protocolo_cvm). Linhas devem estar no universo."""
    with Session(engine) as sessao, sessao.begin():
        mapa_empresas: dict[int, int] = {
            codigo: company_id
            for codigo, company_id in sessao.execute(
                sa.select(Company.codigo_cvm, Company.id)
            ).all()
        }
        for linha in linhas:
            metadados_cvm = {
                "categoria": linha.categoria,
                "tipo": linha.tipo,
                "especie": linha.especie,
                "assunto": linha.assunto,
                "data_referencia": linha.data_referencia,
                "data_entrega": meia_noite_sp(linha.data_entrega),
                "versao": linha.versao,
                "link_download": linha.link_download,
            }
            sessao.execute(
                insert(Document)
                .values(
                    company_id=mapa_empresas[linha.codigo_cvm],
                    protocolo_cvm=linha.protocolo,
                    status="descoberto",
                    **metadados_cvm,
                )
                .on_conflict_do_update(index_elements=[Document.protocolo_cvm], set_=metadados_cvm)
            )
    return len(linhas)


def revincular_versoes(engine: sa.Engine) -> tuple[int, int]:
    """Recomputa substituido_por_id sobre TODOS os documents; devolve (vínculos, ambíguos).

    Recomputar do zero é o que torna o vínculo autocorretivo: cadeias que cruzam
    anos se fecham e grupos que ficaram ambíguos com dado novo são desligados.
    """
    with Session(engine) as sessao, sessao.begin():
        docs = sessao.execute(
            sa.select(
                Document.id,
                Document.protocolo_cvm,
                Document.substituido_por_id,
                Document.company_id,
                Document.categoria,
                Document.tipo,
                Document.especie,
                Document.data_referencia,
                Document.assunto,
                Document.versao,
            )
        ).all()
        vinculos = vincular_versoes(
            DocumentoVersao(
                grupo=(
                    doc.company_id,
                    doc.categoria,
                    doc.tipo,
                    doc.especie,
                    doc.data_referencia,
                    doc.assunto,
                ),
                versao=doc.versao,
                protocolo=doc.protocolo_cvm,
            )
            for doc in docs
        )
        ids = {doc.protocolo_cvm: doc.id for doc in docs}
        ativos = 0
        for doc in docs:
            alvo = vinculos.alvos[doc.protocolo_cvm]
            alvo_id = ids[alvo] if alvo is not None else None
            if alvo_id is not None:
                ativos += 1
            if alvo_id != doc.substituido_por_id:
                sessao.execute(
                    sa.update(Document)
                    .where(Document.id == doc.id)
                    .values(substituido_por_id=alvo_id)
                )
    return ativos, vinculos.grupos_ambiguos


def executar_carga(
    engine: sa.Engine,
    obter_linhas: Callable[[], ResultadoParseIpe],
    categorias: Sequence[str],
) -> ResultadoCargaIpe:
    """Filtra ao universo, faz o upsert e revincula versões, registrando em pipeline_runs."""
    with registrar_execucao(engine, JOB_CARGA_IPE) as execucao:
        parse = obter_linhas()
        with engine.connect() as conn:
            codigos = set(conn.execute(sa.select(Company.codigo_cvm)).scalars().all())
        relevantes = [linha for linha in parse.linhas if linha.categoria in categorias]
        no_universo = filtrar_ipe(parse.linhas, categorias, codigos)

        documentos = carregar_documentos(engine, no_universo)
        ativos, ambiguos = revincular_versoes(engine)

        execucao.docs_processados = documentos
        anomalias: dict[str, int] = {}
        if parse.sem_protocolo:
            anomalias["linhas_sem_protocolo"] = parse.sem_protocolo
        if ambiguos:
            anomalias["grupos_versao_ambiguos"] = ambiguos
        execucao.erros = anomalias or None

        return ResultadoCargaIpe(
            documentos=documentos,
            vinculos=ativos,
            grupos_ambiguos=ambiguos,
            sem_protocolo=parse.sem_protocolo,
            categoria_ignorada=len(parse.linhas) - len(relevantes),
            fora_do_universo=len(relevantes) - len(no_universo),
        )


def obter_linhas_das_fontes(arquivos: Sequence[Path], anos: Sequence[int]) -> ResultadoParseIpe:
    """Parseia CSVs locais ou baixa os ZIPs anuais da CVM (ano inexistente é pulado)."""
    fontes: list[bytes] = []
    if arquivos:
        fontes = [arquivo.read_bytes() for arquivo in arquivos]
    else:
        with httpx.Client(timeout=60.0, follow_redirects=True) as cliente:
            for ano in anos:
                dados = baixar_ipe(cliente, ano)
                if dados is None:
                    print(f"aviso: IPE de {ano} não existe no portal, pulando", file=sys.stderr)
                    continue
                fontes.append(dados)
    linhas: list[LinhaIpe] = []
    vistos: set[str] = set()
    sem_protocolo = 0
    for dados in fontes:
        resultado = parse_ipe(dados)
        sem_protocolo += resultado.sem_protocolo
        for linha in resultado.linhas:
            if linha.protocolo in vistos:
                continue  # real: o mesmo protocolo aparece em arquivos de anos diferentes
            vistos.add(linha.protocolo)
            linhas.append(linha)
    return ResultadoParseIpe(linhas, sem_protocolo)


def main(argv: Sequence[str] | None = None) -> int:
    ano_corrente = datetime.now(tz=UTC).year
    parser = argparse.ArgumentParser(description="Carga dos metadados IPE (Etapa 2)")
    parser.add_argument(
        "--anos",
        type=int,
        nargs="+",
        default=[ano_corrente, ano_corrente - 1],
        help="anos dos ZIPs a ingerir (padrão: corrente e anterior — o job incremental)",
    )
    parser.add_argument(
        "--arquivo",
        type=Path,
        action="append",
        default=[],
        help="CSV local do IPE (repetível); quando presente, nada é baixado",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    try:
        resultado = executar_carga(
            engine,
            lambda: obter_linhas_das_fontes(args.arquivo, args.anos),
            settings.ipe_categorias_relevantes,
        )
    finally:
        engine.dispose()
    print(
        f"documents: {resultado.documentos} upserted, {resultado.vinculos} vínculos de versão, "
        f"{resultado.grupos_ambiguos} grupos ambíguos | ignoradas: "
        f"{resultado.categoria_ignorada} por categoria, {resultado.fora_do_universo} fora do "
        f"universo, {resultado.sem_protocolo} sem protocolo"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
