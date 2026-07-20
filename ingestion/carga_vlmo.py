"""Carga do VLMO — CVM 44 (art. 11): negociações de administradores (P2 pós-§17).

Um ZIP por ano em dados.cvm.gov.br com DOIS CSVs (latin1, `;`, decimal com
ponto — validado na amostra real 2026-07-16):
- `vlmo_cia_aberta_con_{ano}.csv`: movimentações por empresa/mês/cargo/
  tipo, com data DIÁRIA da movimentação, quantidade (pode ser NEGATIVA —
  posição vendida em opções), preço e volume;
- `vlmo_cia_aberta_{ano}.csv`: a ENTREGA do formulário por (CNPJ, mês,
  versão) — `Data_Entrega` = quando o mercado soube (point-in-time §15) e o
  protocolo confiável vem do numProtocolo do link (lição do IPE §15.11).

Sem chave de linha no consolidado → idempotência por CONTEÚDO (hash_linha);
reapresentação convive por `versao` (o arquivo regenerado só traz a última —
o banco é quem acumula, §12.3). Só empresas do universo entram; CNPJ fora é
CONTADO. Linha inválida não derruba o ano: contada em pipeline_runs.erros.

Uso: uv run python -m ingestion.carga_vlmo [--anos 2021,2022,...]
     (sem --anos: ano corrente + anterior, padrão IPE)
"""

import argparse
import csv
import hashlib
import io
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, InsiderMove
from ingestion.ipe import ENCODING_CVM, FUSO_SAO_PAULO
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq

JOB_VLMO = "carga_vlmo"
URL_ZIP = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/VLMO/DADOS/vlmo_cia_aberta_{ano}.zip"
_RE_PROTOCOLO_ENET = re.compile(r"numProtocolo=(\d+)")  # mesma identidade do IPE

Baixador = Callable[[int], tuple[bytes, bytes]]


@dataclass(frozen=True)
class LinhaVlmo:
    cnpj: str  # 14 dígitos
    data_referencia: date
    versao: int
    tipo_cargo: str
    tipo_movimentacao: str
    tipo_operacao: str | None
    tipo_ativo: str | None
    caracteristica: str | None
    intermediario: str | None
    data_movimentacao: date | None
    quantidade: Decimal
    preco_unitario: Decimal | None
    volume: Decimal | None
    hash_linha: str


@dataclass(frozen=True)
class EntregaVlmo:
    data_entrega: date
    protocolo_enet: int | None
    link: str


@dataclass(frozen=True)
class ResultadoVlmo:
    anos: int
    gravadas: int
    fora_do_universo: int
    invalidas: int
    falhas: int


def _cnpj14(bruto: str) -> str:
    return re.sub(r"\D", "", bruto).zfill(14)


def _decimal_ou_none(campo: str) -> Decimal | None:
    return Decimal(campo) if campo else None


def _data_ou_none(campo: str) -> date | None:
    return date.fromisoformat(campo) if campo else None


def _texto_ou_none(campo: str) -> str | None:
    return campo.strip() or None


def parse_consolidado(conteudo: bytes) -> tuple[list[LinhaVlmo], int]:
    """Movimentações do `vlmo_cia_aberta_con` → (linhas, invalidas).

    Sujeira POR LINHA (Quantidade/Data_Referencia/Versao com valor inválido) é
    CONTADA e pulada — a CVM tem lixo real e uma linha não pode derrubar o ano
    inteiro (§18). Coluna faltando (esquema errado) ainda levanta KeyError, e aí
    o chamador manda o arquivo todo para a DLQ.
    """
    leitor = csv.DictReader(io.StringIO(conteudo.decode(ENCODING_CVM)), delimiter=";")
    linhas: list[LinhaVlmo] = []
    invalidas = 0
    for bruto in leitor:
        try:
            hash_linha = hashlib.sha256(
                ";".join((bruto.get(campo) or "") for campo in leitor.fieldnames or []).encode(
                    "utf-8"
                )
            ).hexdigest()
            linha = LinhaVlmo(
                cnpj=_cnpj14(bruto["CNPJ_Companhia"]),
                data_referencia=date.fromisoformat(bruto["Data_Referencia"]),
                versao=int(bruto["Versao"]),
                tipo_cargo=bruto["Tipo_Cargo"].strip(),
                tipo_movimentacao=bruto["Tipo_Movimentacao"].strip(),
                tipo_operacao=_texto_ou_none(bruto["Tipo_Operacao"]),
                tipo_ativo=_texto_ou_none(bruto["Tipo_Ativo"]),
                caracteristica=_texto_ou_none(bruto["Caracteristica_Valor_Mobiliario"]),
                intermediario=_texto_ou_none(bruto["Intermediario"]),
                data_movimentacao=_data_ou_none(bruto["Data_Movimentacao"]),
                quantidade=Decimal(bruto["Quantidade"]),
                preco_unitario=_decimal_ou_none(bruto["Preco_Unitario"]),
                volume=_decimal_ou_none(bruto["Volume"]),
                hash_linha=hash_linha,
            )
        except (ValueError, InvalidOperation):
            invalidas += 1  # valor sujo numa linha: contado, nunca mudo
            continue
        linhas.append(linha)
    return linhas, invalidas


def parse_individual(conteudo: bytes) -> tuple[dict[tuple[str, date, int], EntregaVlmo], int]:
    """Entrega do formulário por (cnpj, mês de referência, versão) → (entregas, invalidas).

    Resiliência POR LINHA (como parse_consolidado/D3): uma entrega com valor sujo
    (data/versão inválida) é CONTADA e pulada — uma linha não derruba o ano
    inteiro para a DLQ. Coluna faltando (esquema errado) ainda levanta KeyError e
    o chamador manda o arquivo todo para a DLQ.
    """
    leitor = csv.DictReader(io.StringIO(conteudo.decode(ENCODING_CVM)), delimiter=";")
    entregas: dict[tuple[str, date, int], EntregaVlmo] = {}
    invalidas = 0
    for bruto in leitor:
        try:
            link = bruto["Link_Download"].strip()
            protocolo = _RE_PROTOCOLO_ENET.search(link)
            chave = (
                _cnpj14(bruto["CNPJ_Companhia"]),
                date.fromisoformat(bruto["Data_Referencia"]),
                int(bruto["Versao"]),
            )
            entrega = EntregaVlmo(
                data_entrega=date.fromisoformat(bruto["Data_Entrega"]),
                protocolo_enet=int(protocolo.group(1)) if protocolo else None,
                link=link,
            )
        except (ValueError, InvalidOperation):
            invalidas += 1  # valor sujo numa linha: contado, nunca mudo
            continue
        entregas[chave] = entrega
    return entregas, invalidas


def _baixar_ano(ano: int, cliente: httpx.Client) -> tuple[bytes, bytes]:
    resposta = cliente.get(URL_ZIP.format(ano=ano))
    resposta.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resposta.content)) as pacote:
        con = pacote.read(f"vlmo_cia_aberta_con_{ano}.csv")
        ind = pacote.read(f"vlmo_cia_aberta_{ano}.csv")
    return con, ind


def executar_carga_vlmo(
    engine: sa.Engine,
    *,
    anos: list[int] | None = None,
    baixar: Baixador | None = None,
) -> ResultadoVlmo:
    if anos is None:
        ano_corrente = datetime.now(tz=FUSO_SAO_PAULO).year
        anos = [ano_corrente - 1, ano_corrente]
    if baixar is None:
        cliente = httpx.Client(timeout=120)
        baixar = lambda ano: _baixar_ano(ano, cliente)  # noqa: E731

    with registrar_execucao(engine, JOB_VLMO) as execucao:
        with Session(engine) as sessao:
            company_por_cnpj = {
                cnpj: company_id
                for cnpj, company_id in sessao.execute(sa.select(Company.cnpj, Company.id)).all()
            }

        gravadas = 0
        fora = 0
        invalidas = 0
        falhas: dict[str, str] = {}
        agora = datetime.now(tz=UTC)
        for ano in anos:
            try:
                con_bytes, ind_bytes = baixar(ano)
                entregas, invalidas_ind = parse_individual(ind_bytes)
                leitor, invalidas_ano = parse_consolidado(con_bytes)
                invalidas += invalidas_ano + invalidas_ind

                with Session(engine) as sessao, sessao.begin():
                    for linha in leitor:
                        company_id = company_por_cnpj.get(linha.cnpj)
                        if company_id is None:
                            fora += 1
                            continue
                        entrega = entregas.get((linha.cnpj, linha.data_referencia, linha.versao))
                        criada = sessao.execute(
                            insert(InsiderMove)
                            .values(
                                company_id=company_id,
                                data_referencia=linha.data_referencia,
                                versao=linha.versao,
                                data_entrega=entrega.data_entrega if entrega else None,
                                protocolo_enet=entrega.protocolo_enet if entrega else None,
                                tipo_cargo=linha.tipo_cargo,
                                tipo_movimentacao=linha.tipo_movimentacao,
                                tipo_operacao=linha.tipo_operacao,
                                tipo_ativo=linha.tipo_ativo,
                                caracteristica=linha.caracteristica,
                                intermediario=linha.intermediario,
                                data_movimentacao=linha.data_movimentacao,
                                quantidade=linha.quantidade,
                                preco_unitario=linha.preco_unitario,
                                volume=linha.volume,
                                hash_linha=linha.hash_linha,
                                criado_em=agora,
                            )
                            .on_conflict_do_nothing(
                                index_elements=[
                                    "company_id",
                                    "data_referencia",
                                    "versao",
                                    "hash_linha",
                                ]
                            )
                            .returning(InsiderMove.id)  # rowcount MENTE em ON CONFLICT
                        ).scalar_one_or_none()
                        if criada is not None:
                            gravadas += 1
                    resolver_carta_dlq(sessao, JOB_VLMO, str(ano))
            except Exception as exc:  # ano isolado: DLQ, lote segue
                falhas[str(ano)] = repr(exc)
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_VLMO, str(ano), repr(exc))

        execucao.docs_processados = gravadas
        execucao.detalhe = {"anos": anos, "fora_do_universo": fora, "invalidas": invalidas}
        if falhas:
            execucao.erros = {"falhas": falhas}
    return ResultadoVlmo(
        anos=len(anos),
        gravadas=gravadas,
        fora_do_universo=fora,
        invalidas=invalidas,
        falhas=len(falhas),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Carga do VLMO/CVM 44 (P2)")
    parser.add_argument("--anos", default=None, help="lista separada por vírgula (ex.: 2021,2022)")
    args = parser.parse_args()

    engine = sa.create_engine(Settings().database_url)
    resultado = executar_carga_vlmo(
        engine,
        anos=[int(a) for a in args.anos.split(",")] if args.anos else None,
    )
    print(
        f"carga_vlmo: {resultado.anos} anos | {resultado.gravadas} movimentações gravadas | "
        f"{resultado.fora_do_universo} fora do universo | {resultado.falhas} falhas (dlq)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
