"""Carga dos financials ITR/DFP (Etapa 4): upsert nunca-sobrescreve + 4T recomputado.

Uso (o job incremental — ano corrente e anterior, os únicos que a CVM atualiza
semanalmente):

    uv run python -m ingestion.carga_financials

Backfill de histórico: `--anos 2021 2022 ... 2026`. Offline: `--zip` repetível
(o nome do arquivo identifica doc e ano). Re-rodar nunca duplica nem sobrescreve:
o conflito é pela chave única com `versao` — reapresentação convive com a versão
anterior (§12.3), e entrega que some do arquivo regenerado fica no banco. A
derivação do 4T é recomputada sobre o banco inteiro a cada carga (autocorretiva,
como o vínculo de versões do IPE). Falha de uma fonte (doc, ano) vira carta na
dlq e as demais seguem.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import batched
from pathlib import Path
from typing import Any, cast

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, Financial, FinancialDerived
from ingestion.financials import (
    DEMONSTRACOES_FLUXO,
    DocType,
    LinhaFinancial,
    PacoteFinancials,
    baixar_financials,
    derivar_4t,
    extrair_pacote,
    parse_demonstracao,
    parse_metadado,
)
from ingestion.ipe import meia_noite_sp
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_CARGA_FINANCIALS = "carga_financials"
VERSAO_PIPELINE_DERIVACAO = "4t-v1"  # audita a regra que gerou o número (§18)
_LOTE_INSERT = 1000
_RE_NOME_ZIP = re.compile(r"(itr|dfp)_cia_aberta_(\d{4})\.zip$", re.IGNORECASE)


@dataclass(frozen=True)
class FonteFinancials:
    """Um ZIP anual a ingerir; `carregar` devolve None se o ano não existir (404)."""

    doc_type: DocType
    ano: int
    carregar: Callable[[], PacoteFinancials | None]

    @property
    def referencia(self) -> str:
        return f"{self.doc_type}:{self.ano}"


@dataclass(frozen=True)
class ResultadoCargaFinancials:
    linhas: int  # linhas de conta gravadas/tentadas em financials
    derivadas: int  # linhas de 4T em financials_derived após o recômputo
    anomalias_derivacao: int  # contas anuais sem acumulado 3T casável
    fora_do_universo: int  # linhas de empresas que não cobrimos
    sem_metadado: int  # linhas sem entrega correspondente no metadado (join falhou)
    arquivos_ausentes: int  # demonstrações configuradas que faltaram nos ZIPs
    fontes_falhas: int  # (doc, ano) que falharam → carta na dlq
    lpa_corrigidas: int  # linhas 3.99* do legado divididas de volta por 1000
    escalas_corrigidas: int  # entregas UNIDADE-mentirosa multiplicadas p/ MIL real


def _mapa_universo(engine: sa.Engine) -> dict[int, int]:
    with engine.connect() as conn:
        return {
            codigo_cvm: company_id
            for codigo_cvm, company_id in conn.execute(
                sa.select(Company.codigo_cvm, Company.id)
            ).all()
        }


def _gravar_linhas(
    engine: sa.Engine,
    mapa_empresas: dict[int, int],
    linhas: Sequence[LinhaFinancial],
    dt_receb_por_entrega: dict[tuple[int, date, int], date],
) -> tuple[int, int]:
    """Insert em lotes com on_conflict_do_nothing: nunca sobrescrever (§15.7)."""
    valores: list[dict[str, object]] = []
    sem_metadado = 0
    for linha in linhas:
        dt_receb = dt_receb_por_entrega.get((linha.codigo_cvm, linha.dt_refer, linha.versao))
        if dt_receb is None:
            sem_metadado += 1  # demonstração sem entrega no metadado: dado quebrado, visível
            continue
        valores.append(
            {
                "company_id": mapa_empresas[linha.codigo_cvm],
                "doc_type": linha.doc_type,
                "dt_refer": linha.dt_refer,
                "dt_entrega": meia_noite_sp(dt_receb),
                "versao": linha.versao,
                "consolidado": linha.consolidado,
                "demonstracao": linha.demonstracao,
                "moeda": linha.moeda,
                "escala_aplicada": linha.escala_aplicada,
                "dt_ini_exerc": linha.dt_ini_exerc,
                "dt_fim_exerc": linha.dt_fim_exerc,
                "coluna_df": linha.coluna_df,
                "cd_conta": linha.cd_conta,
                "ds_conta": linha.ds_conta,
                "vl_conta": linha.vl_conta,
            }
        )
    with Session(engine) as sessao, sessao.begin():
        for lote in batched(valores, _LOTE_INSERT):
            sessao.execute(insert(Financial).values(list(lote)).on_conflict_do_nothing())
    return len(valores), sem_metadado


def recomputar_derivadas(engine: sa.Engine) -> tuple[int, int]:
    """Recomputa o 4T sobre TODOS os financials de fluxo; devolve (derivadas, anomalias).

    Recomputar do zero é o que torna a derivação autocorretiva: uma reapresentação
    do DFP (ou um ITR que chega depois) atualiza o 4T na carga seguinte. Upsert —
    linhas antigas nunca são deletadas.
    """
    consulta = (
        sa.select(Financial, Company.codigo_cvm)
        .join(Company, Company.id == Financial.company_id)
        .where(
            Financial.consolidado.is_(True),
            Financial.demonstracao.in_(DEMONSTRACOES_FLUXO),
            Financial.dt_ini_exerc.is_not(None),
        )
    )
    with Session(engine) as sessao:
        linhas = [
            LinhaFinancial(
                codigo_cvm=codigo_cvm,
                doc_type=fin.doc_type,
                dt_refer=fin.dt_refer,
                versao=fin.versao,
                consolidado=fin.consolidado,
                demonstracao=fin.demonstracao,
                moeda=fin.moeda,
                escala_aplicada=fin.escala_aplicada,
                dt_ini_exerc=fin.dt_ini_exerc,
                dt_fim_exerc=fin.dt_fim_exerc,
                coluna_df=fin.coluna_df,
                cd_conta=fin.cd_conta,
                ds_conta=fin.ds_conta,
                vl_conta=fin.vl_conta,
            )
            for fin, codigo_cvm in sessao.execute(consulta).all()
        ]
    resultado = derivar_4t(linhas)

    mapa_empresas = _mapa_universo(engine)
    valores = [
        {
            "company_id": mapa_empresas[derivada.codigo_cvm],
            "periodo": derivada.periodo,
            "metrica": derivada.metrica,
            "demonstracao": derivada.demonstracao,
            "cd_conta": derivada.cd_conta,
            "ds_conta": derivada.ds_conta,
            "consolidado": derivada.consolidado,
            "valor": derivada.valor,
            "metodo": "derivado_4t",
            "versao_pipeline": VERSAO_PIPELINE_DERIVACAO,
        }
        for derivada in resultado.derivadas
    ]
    with Session(engine) as sessao, sessao.begin():
        for lote in batched(valores, _LOTE_INSERT):
            comando = insert(FinancialDerived).values(list(lote))
            sessao.execute(
                comando.on_conflict_do_update(
                    index_elements=[
                        FinancialDerived.company_id,
                        FinancialDerived.periodo,
                        FinancialDerived.demonstracao,
                        FinancialDerived.cd_conta,
                        FinancialDerived.consolidado,
                        FinancialDerived.metodo,
                    ],
                    set_={
                        "metrica": comando.excluded.metrica,
                        "ds_conta": comando.excluded.ds_conta,
                        "valor": comando.excluded.valor,
                        "versao_pipeline": comando.excluded.versao_pipeline,
                    },
                )
            )
    return len(valores), resultado.anomalias


def corrigir_lpa_legado(engine: sa.Engine) -> int:
    """Divide por 1000 as linhas 3.99* que a carga escalou indevidamente.

    A CVM grava LPA em reais/ação SEM aplicar ESCALA_MOEDA; o x1000 indevido
    viveu na carga de 2026-07-07 a 2026-07-08 (achado da auditoria). Idempotente
    por predicado: com o parser corrigido, 3.99* nunca mais nasce com
    escala_aplicada — depois da primeira correção o UPDATE não acha nada.
    """
    with Session(engine) as sessao, sessao.begin():
        resultado = cast(
            "sa.CursorResult[Any]",
            sessao.execute(
                sa.update(Financial)
                .where(Financial.cd_conta.like("3.99%"), Financial.escala_aplicada)
                .values(vl_conta=Financial.vl_conta / 1000, escala_aplicada=False)
            ),
        )
        return resultado.rowcount


# Entrega em UNIDADE cujo ativo total é <1% da mediana MIL da própria empresa:
# a escala declarada mente (caso real: Bradsaúde ITR 2T21). LPA (3.99*) fica de
# fora da multiplicação — já está em reais/ação mesmo nessas entregas.
_RAZAO_ESCALA_MENTIROSA = 0.01


def corrigir_escalas_mentirosas(engine: sa.Engine) -> list[str]:
    """Detecta e corrige entregas cujo ESCALA_MOEDA=UNIDADE é MIL na verdade.

    Comparação sempre contra a mediana das entregas MIL da MESMA empresa (empresa
    100% UNIDADE, como a Vivara, não tem referência e nunca é tocada). Corrigir
    vira MIL comum (escala_aplicada=True) — o re-run não multiplica de novo.
    Devolve as referências corrigidas p/ registro visível em pipeline_runs.
    """
    detectar = sa.text(
        "WITH ativos AS ("
        "  SELECT company_id, doc_type, dt_refer, versao, escala_aplicada, vl_conta "
        "  FROM financials WHERE demonstracao = 'BPA' AND cd_conta = '1' AND consolidado), "
        "referencia AS ("
        "  SELECT company_id, "
        "    percentile_cont(0.5) WITHIN GROUP (ORDER BY vl_conta) AS mediana "
        "  FROM ativos WHERE escala_aplicada GROUP BY company_id) "
        "SELECT a.company_id, a.doc_type, a.dt_refer, a.versao, c.codigo_cvm "
        "FROM ativos a JOIN referencia r USING (company_id) "
        "JOIN companies c ON c.id = a.company_id "
        "WHERE NOT a.escala_aplicada AND a.vl_conta < r.mediana * :razao"
    )
    corrigir = sa.text(
        "UPDATE financials SET vl_conta = vl_conta * 1000, escala_aplicada = true "
        "WHERE company_id = :company_id AND doc_type = :doc_type "
        "  AND dt_refer = :dt_refer AND versao = :versao "
        "  AND NOT escala_aplicada AND cd_conta NOT LIKE '3.99%'"
    )
    with Session(engine) as sessao, sessao.begin():
        entregas = sessao.execute(detectar, {"razao": _RAZAO_ESCALA_MENTIROSA}).all()
        for entrega in entregas:
            sessao.execute(
                corrigir,
                {
                    "company_id": entrega.company_id,
                    "doc_type": entrega.doc_type,
                    "dt_refer": entrega.dt_refer,
                    "versao": entrega.versao,
                },
            )
    return [
        f"{entrega.codigo_cvm}:{entrega.doc_type}:{entrega.dt_refer}:v{entrega.versao}"
        for entrega in entregas
    ]


def executar_carga(
    engine: sa.Engine, fontes: Sequence[FonteFinancials], demonstracoes: Sequence[str]
) -> ResultadoCargaFinancials:
    """Ingere as fontes, recomputa o 4T e registra em pipeline_runs."""
    with registrar_execucao(engine, JOB_CARGA_FINANCIALS) as execucao:
        mapa_empresas = _mapa_universo(engine)
        total = fora = sem_metadado = ausentes = 0
        falhas: list[str] = []
        for fonte in fontes:
            # o try cobre download E parse/gravação: um CSV malformado (coluna nova,
            # VL_CONTA torto) vira carta DLQ da fonte, nunca derruba o job (§18). As
            # fontes já gravadas ficam; a atual e as seguintes seguem a própria sorte.
            try:
                pacote = fonte.carregar()
                if pacote is None:
                    continue  # ano que ainda não existe no portal
                entregas = {
                    (entrega.codigo_cvm, entrega.dt_refer, entrega.versao): entrega.dt_receb
                    for entrega in parse_metadado(pacote.metadado, fonte.doc_type)
                }
                ausentes += len(demonstracoes) * 2 - len(pacote.demonstracoes)
                for (demonstracao, consolidado), dados in pacote.demonstracoes.items():
                    linhas = parse_demonstracao(dados, fonte.doc_type, consolidado, demonstracao)
                    no_universo = [linha for linha in linhas if linha.codigo_cvm in mapa_empresas]
                    fora += len(linhas) - len(no_universo)
                    gravadas, faltando = _gravar_linhas(
                        engine, mapa_empresas, no_universo, entregas
                    )
                    total += gravadas
                    sem_metadado += faltando
            except Exception as excecao:
                falhas.append(fonte.referencia)
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(
                        sessao, JOB_CARGA_FINANCIALS, fonte.referencia, str(excecao)
                    )
                continue
            with Session(engine) as sessao, sessao.begin():
                resolver_carta_dlq(sessao, JOB_CARGA_FINANCIALS, fonte.referencia)

        # correções autocorretivas ANTES do 4T: a derivação usa os valores certos
        lpa_corrigidas = corrigir_lpa_legado(engine)
        escalas_corrigidas = corrigir_escalas_mentirosas(engine)
        derivadas, anomalias = recomputar_derivadas(engine)

        execucao.docs_processados = total
        contadores = {
            "fontes_falhas": falhas or None,
            "arquivos_ausentes": ausentes or None,
            "sem_metadado": sem_metadado or None,
            "derivacao_sem_3t": anomalias or None,
            "lpa_legado_corrigido": lpa_corrigidas or None,
            "escala_unidade_corrigida": escalas_corrigidas or None,
        }
        execucao.erros = {k: v for k, v in contadores.items() if v} or None

        return ResultadoCargaFinancials(
            linhas=total,
            derivadas=derivadas,
            anomalias_derivacao=anomalias,
            fora_do_universo=fora,
            sem_metadado=sem_metadado,
            arquivos_ausentes=ausentes,
            fontes_falhas=len(falhas),
            lpa_corrigidas=lpa_corrigidas,
            escalas_corrigidas=len(escalas_corrigidas),
        )


def fontes_do_portal(
    cliente: httpx.Client, anos: Sequence[int], demonstracoes: Sequence[str]
) -> list[FonteFinancials]:
    doc_types: tuple[DocType, ...] = ("ITR", "DFP")
    return [
        FonteFinancials(
            doc_type,
            ano,
            lambda doc_type=doc_type, ano=ano: baixar_financials(  # type: ignore[misc]
                cliente, doc_type, ano, demonstracoes
            ),
        )
        for ano in anos
        for doc_type in doc_types
    ]


def fontes_de_zips(caminhos: Sequence[Path], demonstracoes: Sequence[str]) -> list[FonteFinancials]:
    fontes: list[FonteFinancials] = []
    for caminho in caminhos:
        casamento = _RE_NOME_ZIP.search(caminho.name)
        if casamento is None:
            raise ValueError(f"nome de ZIP não reconhecido: {caminho.name!r}")
        doc_type: DocType = "ITR" if casamento.group(1).lower() == "itr" else "DFP"
        ano = int(casamento.group(2))
        fontes.append(
            FonteFinancials(
                doc_type,
                ano,
                lambda caminho=caminho, doc_type=doc_type, ano=ano: extrair_pacote(  # type: ignore[misc]
                    caminho.read_bytes(), doc_type, ano, demonstracoes
                ),
            )
        )
    return fontes


def main(argv: Sequence[str] | None = None) -> int:
    ano_corrente = datetime.now(tz=UTC).year
    parser = argparse.ArgumentParser(description="Carga dos financials ITR/DFP (Etapa 4)")
    parser.add_argument(
        "--anos",
        type=int,
        nargs="+",
        default=[ano_corrente, ano_corrente - 1],
        help="anos dos ZIPs a ingerir (padrão: corrente e anterior — o job incremental)",
    )
    parser.add_argument(
        "--zip",
        type=Path,
        action="append",
        default=[],
        dest="zips",
        help="ZIP local de ITR/DFP (repetível); quando presente, nada é baixado",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    demonstracoes = settings.financials_demonstracoes
    try:
        if args.zips:
            fontes = fontes_de_zips(args.zips, demonstracoes)
            resultado = executar_carga(engine, fontes, demonstracoes)
        else:
            with httpx.Client(timeout=300.0, follow_redirects=True) as cliente:
                resultado = executar_carga(
                    engine, fontes_do_portal(cliente, args.anos, demonstracoes), demonstracoes
                )
    finally:
        engine.dispose()
    print(
        f"financials: {resultado.linhas} linhas, {resultado.derivadas} derivadas 4T "
        f"({resultado.anomalias_derivacao} sem 3T) | ignoradas: {resultado.fora_do_universo} "
        f"fora do universo, {resultado.sem_metadado} sem metadado | "
        f"{resultado.arquivos_ausentes} arquivos ausentes, "
        f"{resultado.fontes_falhas} fontes com falha",
        file=sys.stdout,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
