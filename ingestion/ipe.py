"""Metadados IPE da CVM (Etapa 2): parse, filtro, vínculo de versões e download.

Tudo aqui é determinístico (§14: LLM nunca faz trabalho que código faz melhor).
Realidades do dado validadas em 2026-07-07 contra os ZIPs oficiais de 2025 e 2026:

- latin-1, separador `;` (§15.1); `Data_Entrega` traz SÓ a data, sem hora (§15.8
  não vale para o IPE) — armazenamento à meia-noite America/Sao_Paulo;
- `Protocolo_Entrega` é único por versão (chave de idempotência, §15.11), mas o
  arquivo tem linhas byte a byte duplicadas e linhas sem protocolo ("Relatório
  Proventos") — deduplicadas/puladas com contagem;
- não existe chave de identidade de documento: o vínculo de reapresentações
  (§12.3) usa a chave lógica (empresa, categoria, tipo, espécie, data_referência,
  assunto) e SÓ liga cadeias inequívocas — grupo com duas entregas na mesma
  versão fica sem vínculo (vincular errado esconderia documento real).
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable
from datetime import date, datetime
from itertools import pairwise
from typing import NamedTuple
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel

URL_IPE_ZIP = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_{ano}.zip"
ENCODING_CVM = "iso-8859-1"  # §15.1: CSVs da CVM são latin-1, nunca UTF-8
FUSO_SAO_PAULO = ZoneInfo("America/Sao_Paulo")

_TENTATIVAS_DOWNLOAD = 3
_BACKOFF_INICIAL_SEGUNDOS = 1.0


class LinhaIpe(BaseModel):
    """Uma versão de documento nos metadados do IPE (campos vazios viram None)."""

    codigo_cvm: int
    categoria: str
    tipo: str | None
    especie: str | None
    assunto: str | None
    data_referencia: date | None
    data_entrega: date  # precisão diária: o CSV do IPE não tem hora
    protocolo: str
    versao: int
    link_download: str


class ResultadoParseIpe(NamedTuple):
    linhas: list[LinhaIpe]
    sem_protocolo: int  # linhas reais sem Protocolo_Entrega (puladas: sem chave de idempotência)


class DocumentoVersao(NamedTuple):
    """Projeção mínima para o vínculo de versões (serve a LinhaIpe e a linhas do banco)."""

    grupo: tuple[object, ...]
    versao: int
    protocolo: str


class VinculosVersoes(NamedTuple):
    alvos: dict[str, str | None]  # protocolo -> protocolo da versão substituta (None = vigente)
    grupos_ambiguos: int


def _opcional(texto: str) -> str | None:
    return texto or None


def _data_opcional(texto: str) -> date | None:
    return date.fromisoformat(texto) if texto else None


def parse_ipe(dados: bytes) -> ResultadoParseIpe:
    """Lê o CSV anual do IPE; deduplica linhas idênticas e pula linhas sem protocolo."""
    leitor = csv.DictReader(io.StringIO(dados.decode(ENCODING_CVM)), delimiter=";")
    linhas: list[LinhaIpe] = []
    protocolos_vistos: set[str] = set()
    sem_protocolo = 0
    for linha in leitor:
        protocolo = linha["Protocolo_Entrega"]
        if not protocolo:
            sem_protocolo += 1
            continue
        if protocolo in protocolos_vistos:
            continue  # pares byte a byte idênticos existem no arquivo oficial
        protocolos_vistos.add(protocolo)
        linhas.append(
            LinhaIpe(
                codigo_cvm=int(linha["Codigo_CVM"]),
                categoria=linha["Categoria"],
                tipo=_opcional(linha["Tipo"]),
                especie=_opcional(linha["Especie"]),
                assunto=_opcional(linha["Assunto"]),
                data_referencia=_data_opcional(linha["Data_Referencia"]),
                data_entrega=date.fromisoformat(linha["Data_Entrega"]),
                protocolo=protocolo,
                versao=int(linha["Versao"]),
                link_download=linha["Link_Download"],
            )
        )
    return ResultadoParseIpe(linhas, sem_protocolo)


def filtrar_ipe(
    linhas: Iterable[LinhaIpe], categorias: Collection[str], codigos_cvm: Collection[int]
) -> list[LinhaIpe]:
    """Mantém só as categorias relevantes (§15.9) das empresas do universo."""
    return [
        linha
        for linha in linhas
        if linha.categoria in categorias and linha.codigo_cvm in codigos_cvm
    ]


def grupo_logico(linha: LinhaIpe) -> tuple[object, ...]:
    """Chave que aproxima "mesmo documento" — a melhor identidade que o IPE oferece."""
    return (
        linha.codigo_cvm,
        linha.categoria,
        linha.tipo,
        linha.especie,
        linha.data_referencia,
        linha.assunto,
    )


def vincular_versoes(docs: Iterable[DocumentoVersao]) -> VinculosVersoes:
    """Liga cada versão à seguinte quando a cadeia do grupo é inequívoca (§12.3).

    Grupo com mais de uma entrega na mesma versão é ambíguo: todos ficam sem
    vínculo — nunca ligar errado. Cadeias com lacuna (v1→v3→v4) são reais e válidas.
    """
    grupos: dict[tuple[object, ...], list[DocumentoVersao]] = defaultdict(list)
    for doc in docs:
        grupos[doc.grupo].append(doc)

    alvos: dict[str, str | None] = {}
    grupos_ambiguos = 0
    for membros in grupos.values():
        versoes = [doc.versao for doc in membros]
        if len(set(versoes)) != len(versoes):
            grupos_ambiguos += 1
            for doc in membros:
                alvos[doc.protocolo] = None
            continue
        ordenados = sorted(membros, key=lambda doc: doc.versao)
        for anterior, seguinte in pairwise(ordenados):
            alvos[anterior.protocolo] = seguinte.protocolo
        alvos[ordenados[-1].protocolo] = None
    return VinculosVersoes(alvos, grupos_ambiguos)


def meia_noite_sp(dia: date) -> datetime:
    """TIMESTAMPTZ do dia da entrega à meia-noite de São Paulo (precisão diária)."""
    return datetime(dia.year, dia.month, dia.day, tzinfo=FUSO_SAO_PAULO)


def baixar_ipe(
    cliente: httpx.Client, ano: int, espera: Callable[[float], None] = time.sleep
) -> bytes | None:
    """CSV de dentro do ZIP anual do IPE, com retry e backoff; None se o ano não existir."""
    resposta = _get_com_retry(cliente, URL_IPE_ZIP.format(ano=ano), espera)
    if resposta.status_code == 404:
        return None
    resposta.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resposta.content)) as pacote:
        return pacote.read(f"ipe_cia_aberta_{ano}.csv")


def _get_com_retry(
    cliente: httpx.Client, url: str, espera: Callable[[float], None]
) -> httpx.Response:
    """GET com até 3 tentativas para erro 5xx ou falha de transporte (backoff 1s, 2s)."""
    backoff = _BACKOFF_INICIAL_SEGUNDOS
    for tentativa in range(1, _TENTATIVAS_DOWNLOAD + 1):
        try:
            resposta = cliente.get(url)
            if resposta.status_code < 500:
                return resposta
            if tentativa == _TENTATIVAS_DOWNLOAD:
                resposta.raise_for_status()
        except httpx.TransportError:
            if tentativa == _TENTATIVAS_DOWNLOAD:
                raise
        espera(backoff)
        backoff *= 2
    raise AssertionError("inalcançável: a última tentativa retorna ou levanta")
