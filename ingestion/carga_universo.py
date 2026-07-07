"""Carga do universo IBrX-100: upsert idempotente + registro em pipeline_runs (§18).

Uso (baixa as fontes públicas por padrão):

    uv run python -m ingestion.carga_universo

Para rodar offline, aponte os arquivos locais com `--carteira`, `--fca` (repetível,
do ano mais recente para o mais antigo) e `--cadastro`. Re-rodar nunca duplica
(§15.11): empresas conflitam por codigo_cvm, aliases por (company_id, tipo, valor).
As colunas de curadoria (ri_url, ri_platform, youtube_channel) nunca são tocadas
pela carga.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.models import Company, CompanyAlias, PipelineRun
from ingestion.universo import (
    EmpresaUniverso,
    TickersNaoMapeadosError,
    baixar_cadastro,
    baixar_carteira_ibrx,
    baixar_fca_valor_mobiliario,
    buscar_listadas_b3,
    mesclar_fca,
    montar_universo,
    parse_cadastro,
    parse_carteira,
    parse_fca_valor_mobiliario,
)

JOB_CARGA_UNIVERSO = "carga_universo"


def carregar_universo(engine: sa.Engine, universo: Sequence[EmpresaUniverso]) -> tuple[int, int]:
    """Grava o universo (upsert). Devolve (empresas, aliases) processadas."""
    total_aliases = 0
    with Session(engine) as sessao, sessao.begin():
        for empresa in universo:
            dados_cvm = {
                "cnpj": empresa.cnpj,
                "nome_pregao": empresa.nome_pregao,
                "setor": empresa.setor,
                "situacao": empresa.situacao,
            }
            company_id = sessao.execute(
                insert(Company)
                .values(codigo_cvm=empresa.codigo_cvm, **dados_cvm)
                .on_conflict_do_update(index_elements=[Company.codigo_cvm], set_=dados_cvm)
                .returning(Company.id)
            ).scalar_one()
            for alias in empresa.aliases:
                vigencia = {"vigente_de": alias.vigente_de, "vigente_ate": alias.vigente_ate}
                sessao.execute(
                    insert(CompanyAlias)
                    .values(company_id=company_id, tipo=alias.tipo, valor=alias.valor, **vigencia)
                    .on_conflict_do_update(
                        index_elements=[
                            CompanyAlias.company_id,
                            CompanyAlias.tipo,
                            CompanyAlias.valor,
                        ],
                        set_=vigencia,
                    )
                )
                total_aliases += 1
    return len(universo), total_aliases


def executar_carga(
    engine: sa.Engine, montar: Callable[[], list[EmpresaUniverso]]
) -> tuple[int, int]:
    """Executa a montagem + carga com registro em pipeline_runs; falha registra e propaga."""
    with Session(engine) as sessao, sessao.begin():
        execucao = PipelineRun(
            job=JOB_CARGA_UNIVERSO,
            iniciado=datetime.now(tz=UTC),
            status="executando",
            docs_processados=0,
        )
        sessao.add(execucao)
        sessao.flush()
        execucao_id = execucao.id

    def _finalizar(**valores: object) -> None:
        with Session(engine) as sessao, sessao.begin():
            sessao.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == execucao_id)
                .values(terminado=datetime.now(tz=UTC), **valores)
            )

    try:
        contagem = carregar_universo(engine, montar())
    except Exception as exc:
        _finalizar(status="falha", erros={"erro": str(exc)})
        raise
    _finalizar(status="sucesso", docs_processados=contagem[0])
    return contagem


def montar_universo_das_fontes(
    carteira_arquivo: Path | None,
    fca_arquivos: Sequence[Path],
    cadastro_arquivo: Path | None,
    ano: int,
) -> list[EmpresaUniverso]:
    """Monta o universo das fontes públicas (ou de arquivos locais, quando informados)."""
    with httpx.Client(timeout=60.0, follow_redirects=True) as cliente:
        carteira = parse_carteira(
            carteira_arquivo.read_bytes() if carteira_arquivo else baixar_carteira_ibrx(cliente)
        )
        if fca_arquivos:
            fcas = [parse_fca_valor_mobiliario(arq.read_bytes()) for arq in fca_arquivos]
        else:
            anuais = (baixar_fca_valor_mobiliario(cliente, a) for a in (ano, ano - 1))
            fcas = [parse_fca_valor_mobiliario(dados) for dados in anuais if dados is not None]
        cadastro = parse_cadastro(
            cadastro_arquivo.read_bytes() if cadastro_arquivo else baixar_cadastro(cliente)
        )
        return montar_universo(
            carteira,
            mesclar_fca(fcas),
            cadastro,
            lambda radical: buscar_listadas_b3(cliente, radical),
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Carga do universo IBrX-100 (Etapa 1)")
    parser.add_argument("--carteira", type=Path, help="JSON local da carteira (senão baixa da B3)")
    parser.add_argument(
        "--fca",
        type=Path,
        action="append",
        default=[],
        help="CSV local do FCA valor mobiliário; repetível, do ano mais recente ao mais antigo",
    )
    parser.add_argument("--cadastro", type=Path, help="CSV local do cadastro (senão baixa da CVM)")
    parser.add_argument(
        "--ano", type=int, default=datetime.now(tz=UTC).year, help="ano do FCA (padrão: corrente)"
    )
    args = parser.parse_args(argv)

    from core.config import Settings

    engine = sa.create_engine(Settings().database_url)
    try:
        empresas, aliases = executar_carga(
            engine,
            lambda: montar_universo_das_fontes(args.carteira, args.fca, args.cadastro, args.ano),
        )
    except TickersNaoMapeadosError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print(f"universo carregado: {empresas} empresas, {aliases} aliases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
