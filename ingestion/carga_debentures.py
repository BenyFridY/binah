"""Carga de taxas de debêntures no mercado secundário — ANBIMA (P5, item 2).

Fonte validada com amostra real (2026-07-17): GET público
`anbima.com.br/informacoes/merc-sec-debentures/arqs/dbAAMMDD.txt` devolve o
TXT diário (latin-1, separador `@`, cabeçalho na 3ª linha, ~1.246 papéis).
Achados que moldaram o código:

- as colunas vêm posicionais; o contrato é a linha de cabeçalho — o parser
  resolve os índices POR NOME e cabeçalho/linha desconhecidos são falha
  explícita (LayoutInesperado → DLQ), nunca leitura torta;
- "--" (sem negócio/indicação no dia) e "N/D" viram None; decimais usam
  vírgula; "Referência NTN-B" é uma DATA (dd/mm/aaaa), não taxa;
- o emissor vem por razão social, que difere da CVM em grafia ("S/A" vs
  "S.A.", espaços duplos) → casamento por razão social NORMALIZADA e EXATA;
  substring casaria "TIM" dentro de "VOTORANTIM" (armadilha real);
- histórico limitado a ~100 pregões e o arquivo antigo SOME → job diário
  constrói a série (como o aluguel B3); dia sem arquivo (404: feriado ou
  fora da janela) é contado, não é erro.

Uso: uv run python -m ingestion.carga_debentures [--de 2026-02-25] [--ate 2026-07-16]
(sem flags: do dia seguinte ao último gravado — ou ~100 pregões no primeiro
run — até ontem)
"""

from __future__ import annotations

import argparse
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import CompanyAlias, DebentureQuote
from ingestion.http import get_com_retry
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_DEBENTURES = "carga_debentures"
URL_ARQUIVO = "https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/db{aammdd}.txt"
JANELA_PRIMEIRO_RUN_DIAS = 145  # ~100 pregões — além disso a ANBIMA devolve 404
USER_AGENT = "Mozilla/5.0"  # mesmo padrão do rad e do Yahoo (PROGRESS 2026-07-07)

# Cabeçalho oficial do TXT (3ª linha) — nomes exatos, inclusive espaços duplos
# e "Minimo" sem acento. Mudou = LayoutInesperado, nunca leitura torta.
_COLUNAS = (
    "Código",
    "Nome",
    "Repac./  Venc.",
    "Índice/ Correção",
    "Taxa de Compra",
    "Taxa de Venda",
    "Taxa Indicativa",
    "Desvio Padrão",
    "Intervalo Indicativo Minimo",
    "Intervalo Indicativo Máximo",
    "PU",
    "% PU Par / % VNE",
    "Duration",
    "% Reune",
    "Referência NTN-B",
)

Baixador = Callable[[date], str | None]  # None = sem arquivo no dia (404)


class LayoutInesperado(Exception):
    """O TXT da ANBIMA mudou de shape — parar e avisar, nunca ler torto."""


@dataclass(frozen=True)
class LinhaDebenture:
    data: date
    codigo: str
    emissor: str
    vencimento: date | None
    indice: str
    taxa_compra: Decimal | None
    taxa_venda: Decimal | None
    taxa_indicativa: Decimal | None
    desvio_padrao: Decimal | None
    intervalo_minimo: Decimal | None
    intervalo_maximo: Decimal | None
    pu: Decimal | None
    percentual_pu_par: Decimal | None
    duration_dias: Decimal | None
    percentual_reune: Decimal | None
    referencia_ntnb: date | None


@dataclass(frozen=True)
class ResultadoCargaDebentures:
    dias: int  # dias úteis consultados
    gravadas: int
    ignoradas: int  # linhas de emissores fora do universo
    sem_arquivo: int  # dias sem TXT (feriado ou fora da janela ANBIMA)
    falhas: int  # dias com carta na DLQ


def normalizar_emissor(nome: str) -> str:
    """Chave de casamento razão social CVM x ANBIMA (grafias divergem).

    Remove marcadores "(*)", acentos e as variações de "S.A."/"S/A", e colapsa
    pontuação/espaços. O casamento é sempre por chave EXATA — substring casaria
    "TIM" dentro de "VOTORANTIM CIMENTOS" (armadilha vista no dado real).
    """
    nome = re.sub(r"\(\*+\)", "", nome)
    nome = unicodedata.normalize("NFKD", nome)
    nome = "".join(c for c in nome if not unicodedata.combining(c)).upper()
    nome = re.sub(r"\bS[./]?A[./]?\b", "", nome)
    nome = re.sub(r"[^A-Z0-9 ]", " ", nome)
    return re.sub(r"\s+", " ", nome).strip()


def _decimal(valor: str) -> Decimal | None:
    valor = valor.strip()
    if valor in ("", "--", "N/D"):
        return None
    return Decimal(valor.replace(",", "."))


def _data_br(valor: str) -> date | None:
    valor = valor.strip()
    casado = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", valor)
    if casado is None:
        return None
    return date(int(casado.group(3)), int(casado.group(2)), int(casado.group(1)))


def parse_arquivo(texto: str, dia: date) -> list[LinhaDebenture]:
    """Linhas do TXT diário — índices resolvidos pelo cabeçalho, por nome."""
    linhas_texto = [li for li in texto.splitlines() if li.strip()]
    cabecalho = next((li for li in linhas_texto if "@" in li), None)
    if cabecalho is None:
        raise LayoutInesperado("TXT sem linha de cabeçalho com separador @")
    posicoes = {nome: indice for indice, nome in enumerate(cabecalho.split("@"))}
    faltando = [nome for nome in _COLUNAS if nome not in posicoes]
    if faltando:
        raise LayoutInesperado(f"colunas ausentes no TXT da ANBIMA: {faltando}")
    linhas = []
    for linha in linhas_texto[linhas_texto.index(cabecalho) + 1 :]:
        campos = linha.split("@")
        if len(campos) != len(posicoes):
            raise LayoutInesperado(
                f"linha com {len(campos)} campos (esperados {len(posicoes)}): {linha[:60]!r}"
            )
        bruto = {nome: campos[posicoes[nome]] for nome in _COLUNAS}
        if not bruto["Código"].strip():
            raise LayoutInesperado(f"linha sem código de ativo: {linha[:60]!r}")
        linhas.append(
            LinhaDebenture(
                data=dia,
                codigo=bruto["Código"].strip(),
                emissor=bruto["Nome"].strip(),
                vencimento=_data_br(bruto["Repac./  Venc."]),
                indice=bruto["Índice/ Correção"].strip(),
                taxa_compra=_decimal(bruto["Taxa de Compra"]),
                taxa_venda=_decimal(bruto["Taxa de Venda"]),
                taxa_indicativa=_decimal(bruto["Taxa Indicativa"]),
                desvio_padrao=_decimal(bruto["Desvio Padrão"]),
                intervalo_minimo=_decimal(bruto["Intervalo Indicativo Minimo"]),
                intervalo_maximo=_decimal(bruto["Intervalo Indicativo Máximo"]),
                pu=_decimal(bruto["PU"]),
                percentual_pu_par=_decimal(bruto["% PU Par / % VNE"]),
                duration_dias=_decimal(bruto["Duration"]),
                percentual_reune=_decimal(bruto["% Reune"]),
                referencia_ntnb=_data_br(bruto["Referência NTN-B"]),
            )
        )
    return linhas


def _emissores_do_universo(engine: sa.Engine) -> dict[str, int]:
    with Session(engine) as sessao:
        return {
            normalizar_emissor(valor): company_id
            for valor, company_id in sessao.execute(
                sa.select(CompanyAlias.valor, CompanyAlias.company_id).where(
                    CompanyAlias.tipo == "razao_social"
                )
            ).all()
        }


def _dias_uteis(de: date, ate: date) -> list[date]:
    dias = []
    dia = de
    while dia <= ate:
        if dia.weekday() < 5:  # feriado devolve 404 e é contado como sem_arquivo
            dias.append(dia)
        dia += timedelta(days=1)
    return dias


def _intervalo_padrao(engine: sa.Engine) -> tuple[date, date]:
    """Incremental: do dia seguinte ao último gravado (ou ~100 pregões) até ontem."""
    ontem = date.today() - timedelta(days=1)
    with engine.connect() as conn:
        ultimo = conn.execute(sa.select(sa.func.max(DebentureQuote.data))).scalar()
    inicio = (
        ultimo + timedelta(days=1)
        if ultimo is not None
        else ontem - timedelta(days=JANELA_PRIMEIRO_RUN_DIAS)
    )
    return inicio, ontem


def _gravar(
    engine: sa.Engine, linhas: list[LinhaDebenture], emissores: dict[str, int]
) -> tuple[int, int]:
    """(gravadas, ignoradas). Upsert idempotente por (codigo, data)."""
    agora = datetime.now(UTC)
    do_universo = [li for li in linhas if normalizar_emissor(li.emissor) in emissores]
    if not do_universo:
        return 0, len(linhas)
    with Session(engine) as sessao, sessao.begin():
        # returning conta só o que ENTROU (multi-values devolve rowcount -1)
        inseridas = sessao.execute(
            insert(DebentureQuote)
            .values(
                [
                    {
                        "company_id": emissores[normalizar_emissor(li.emissor)],
                        "codigo": li.codigo,
                        "data": li.data,
                        "emissor": li.emissor,
                        "vencimento": li.vencimento,
                        "indice": li.indice,
                        "taxa_compra": li.taxa_compra,
                        "taxa_venda": li.taxa_venda,
                        "taxa_indicativa": li.taxa_indicativa,
                        "desvio_padrao": li.desvio_padrao,
                        "intervalo_minimo": li.intervalo_minimo,
                        "intervalo_maximo": li.intervalo_maximo,
                        "pu": li.pu,
                        "percentual_pu_par": li.percentual_pu_par,
                        "duration_dias": li.duration_dias,
                        "percentual_reune": li.percentual_reune,
                        "referencia_ntnb": li.referencia_ntnb,
                        "criado_em": agora,
                    }
                    for li in do_universo
                ]
            )
            .on_conflict_do_nothing()
            .returning(DebentureQuote.id)
        ).all()
        gravadas = len(inseridas)
    return gravadas, len(linhas) - len(do_universo)


def executar_carga(
    engine: sa.Engine,
    *,
    baixar: Baixador,
    de: date | None = None,
    ate: date | None = None,
) -> ResultadoCargaDebentures:
    """Carrega as taxas dos dias úteis do intervalo, registrando em pipeline_runs.

    `baixar(dia)` devolve o TXT decodificado do dia, ou None quando não há
    arquivo (404) — os testes injetam a fixture real; a produção usa o GET com
    retry compartilhado. Falha de um dia vira carta na DLQ com o dia como
    referência e não derruba o lote (§18).
    """
    if de is None or ate is None:
        de_padrao, ate_padrao = _intervalo_padrao(engine)
        de, ate = de or de_padrao, ate or ate_padrao
    with registrar_execucao(engine, JOB_DEBENTURES) as execucao:
        emissores = _emissores_do_universo(engine)
        gravadas = ignoradas = sem_arquivo = falhas = 0
        dias = _dias_uteis(de, ate)
        for dia in dias:
            try:
                texto = baixar(dia)
                linhas = [] if texto is None else parse_arquivo(texto, dia)
            except Exception as excecao:
                falhas += 1
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_DEBENTURES, dia.isoformat(), str(excecao))
                continue
            if texto is None:
                sem_arquivo += 1
                continue
            novas, fora = _gravar(engine, linhas, emissores)
            gravadas += novas
            ignoradas += fora
            with Session(engine) as sessao, sessao.begin():
                resolver_carta_dlq(sessao, JOB_DEBENTURES, dia.isoformat())

        execucao.docs_processados = gravadas
        anomalias = {"falhas": falhas, "sem_arquivo": sem_arquivo, "fora_do_universo": ignoradas}
        execucao.erros = {k: v for k, v in anomalias.items() if v} or None
        return ResultadoCargaDebentures(len(dias), gravadas, ignoradas, sem_arquivo, falhas)


def baixador_producao(cliente: httpx.Client) -> Baixador:
    """GET com retry compartilhado; 404 = sem arquivo (feriado/fora da janela)."""

    def baixar(dia: date) -> str | None:
        url = URL_ARQUIVO.format(aammdd=dia.strftime("%y%m%d"))
        resposta = get_com_retry(cliente, url)
        if resposta.status_code == 404:
            return None
        resposta.raise_for_status()
        return resposta.content.decode("latin-1")

    return baixar


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Carga de debêntures ANBIMA (P5)")
    parser.add_argument("--de", type=date.fromisoformat, default=None)
    parser.add_argument("--ate", type=date.fromisoformat, default=None)
    args = parser.parse_args(argv)

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    cliente = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60)
    try:
        resultado = executar_carga(
            engine, baixar=baixador_producao(cliente), de=args.de, ate=args.ate
        )
    finally:
        cliente.close()
        engine.dispose()
    print(
        f"debentures: {resultado.dias} dias úteis, {resultado.gravadas} taxas gravadas, "
        f"{resultado.ignoradas} fora do universo, {resultado.sem_arquivo} sem arquivo, "
        f"{resultado.falhas} falhas (dlq)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
