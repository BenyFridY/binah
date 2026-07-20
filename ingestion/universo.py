"""Universo IBrX-100: parsers das fontes públicas e montagem determinística (Etapa 1).

Fontes, todas validadas com dado real em 2026-07-07:

1. Carteira teórica do IBrX-100 — endpoint do site da B3 (JSON). Dá ticker e nome de pregão.
2. FCA "valor mobiliário" da CVM — ponte ticker ↔ CNPJ. O campo `Codigo_Negociacao` é
   autodeclarado e vem com lixo em algumas empresas ("ADR", "000000", o próprio código
   CVM…) — daí a validação por formato e o fallback via busca de listadas da B3.
3. Cadastro de companhias abertas da CVM — CNPJ → código CVM (chave canônica, §12.1),
   razão social, setor e situação. CSV ISO-8859-1 com `;` (§15.1). Empresas registradas
   em bolsa E balcão vêm duplicadas — dedupe preferindo a linha BOLSA.
4. Busca de listadas da B3 — fallback: resolve radical do ticker → código CVM + CNPJ.
   Atenção: o CNPJ da B3 vem sem zeros à esquerda.

Nenhuma decisão aqui é de LLM: tudo é código determinístico (§14).
"""

from __future__ import annotations

import base64
import csv
import io
import json
import re
import time
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Literal

import httpx
from pydantic import BaseModel

from ingestion.http import get_com_retry

URL_CADASTRO = "https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv"
URL_FCA_ZIP = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FCA/DADOS/fca_cia_aberta_{ano}.zip"
URL_CARTEIRA_INDICE = (
    "https://sistemaswebb3-listados.b3.com.br/indexProxy/indexCall/GetPortfolioDay/{payload}"
)
URL_BUSCA_LISTADAS = (
    "https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall"
    "/GetInitialCompanies/{payload}"
)
INDICE_IBRX100 = "IBXX"
ENCODING_CVM = "iso-8859-1"  # §15.1: CSVs da CVM são latin-1, nunca UTF-8

# Ticker B3: radical de 4 caracteres (letras/dígitos, começa com letra) + sufixo numérico.
# Exclui o lixo real visto no FCA: "ADR", "000000", "4030", "N/A"…
_RE_TICKER = re.compile(r"^([A-Z][A-Z0-9]{3})(\d{1,2})$")


class EmpresaCadastro(BaseModel):
    """Linha do cadastro de companhias abertas da CVM (dedupe aplicado)."""

    cnpj: str
    codigo_cvm: int
    razao_social: str
    setor: str | None
    situacao: str


class PapelCarteira(BaseModel):
    """Papel da carteira teórica do IBrX-100 (endpoint da B3)."""

    ticker: str
    nome_pregao: str


class PapelFca(BaseModel):
    """Valor mobiliário com ticker válido no FCA da CVM."""

    cnpj: str
    ticker: str
    vigente_de: date | None
    vigente_ate: date | None


class EmpresaB3(BaseModel):
    """Resultado da busca de listadas da B3 (fallback do FCA)."""

    radical: str
    codigo_cvm: int
    cnpj: str
    data_listagem: date | None


class Alias(BaseModel):
    """Alias de empresa (§12.2 company_aliases)."""

    tipo: Literal["ticker", "razao_social", "cnpj_antigo"]
    valor: str
    vigente_de: date | None = None
    vigente_ate: date | None = None


class EmpresaUniverso(BaseModel):
    """Empresa do universo resolvida até a chave canônica (código CVM)."""

    codigo_cvm: int
    cnpj: str
    nome_pregao: str
    setor: str | None
    situacao: str
    aliases: list[Alias]


class TickersNaoMapeadosError(Exception):
    """Tickers que nenhuma fonte resolveu — a carga para e nomeia cada um (sem drop silencioso)."""

    def __init__(self, tickers: Iterable[str]) -> None:
        self.tickers = sorted(tickers)
        super().__init__(
            f"tickers da carteira sem mapeamento para código CVM: {', '.join(self.tickers)}"
        )


def normalizar_cnpj(texto: str) -> str:
    """CNPJ como 14 dígitos: remove pontuação e reinstala zeros à esquerda (B3 os omite)."""
    digitos = re.sub(r"\D", "", texto).zfill(14)
    if len(digitos) != 14:
        raise ValueError(f"CNPJ inválido: {texto!r}")
    return digitos


def _linhas_csv_cvm(dados: bytes) -> Iterable[dict[str, str]]:
    return csv.DictReader(io.StringIO(dados.decode(ENCODING_CVM)), delimiter=";")


def _data_iso(texto: str) -> date | None:
    return date.fromisoformat(texto) if texto else None


def _data_br(texto: str) -> date | None:
    try:
        return datetime.strptime(texto, "%d/%m/%Y").date()
    except ValueError:
        return None


def parse_cadastro(dados: bytes) -> dict[str, EmpresaCadastro]:
    """Cadastro CVM → {cnpj: empresa}. Duplicatas BALCÃO/BOLSA: a linha BOLSA prevalece."""
    empresas: dict[str, EmpresaCadastro] = {}
    for linha in _linhas_csv_cvm(dados):
        cnpj = normalizar_cnpj(linha["CNPJ_CIA"])
        if cnpj in empresas and linha["TP_MERC"] != "BOLSA":
            continue
        empresas[cnpj] = EmpresaCadastro(
            cnpj=cnpj,
            codigo_cvm=int(linha["CD_CVM"]),
            razao_social=linha["DENOM_SOCIAL"].strip(),
            setor=linha["SETOR_ATIV"].strip() or None,
            situacao=linha["SIT"].strip(),
        )
    return empresas


class CarteiraPaginadaError(Exception):
    """A carteira veio paginada — ler só a página 1 dropava a cauda em silêncio."""


def parse_carteira(dados: bytes) -> list[PapelCarteira]:
    """Resposta do GetPortfolioDay da B3 → papéis da carteira teórica."""
    corpo = json.loads(dados.decode("utf-8"))
    papeis = [
        PapelCarteira(ticker=item["cod"].strip().upper(), nome_pregao=item["asset"].strip())
        for item in corpo["results"]
    ]
    # ingest-cvm-4: a resposta traz `page` (totalRecords/totalPages). Ler só a
    # pág. 1 fazia a cauda além do pageSize sumir do universo sem erro — guarda
    # fail-loud (como TickersNaoMapeadosError), nunca cobertura incompleta calada.
    page = corpo.get("page") or {}
    total_paginas = page.get("totalPages")
    total_registros = page.get("totalRecords")
    if (total_paginas is not None and total_paginas > 1) or (
        total_registros is not None and len(papeis) < total_registros
    ):
        raise CarteiraPaginadaError(
            f"carteira paginada: {len(papeis)} de {total_registros} constituintes em "
            f"{total_paginas} páginas — o pageSize precisa cobrir a carteira inteira"
        )
    return papeis


def parse_fca_valor_mobiliario(dados: bytes) -> list[PapelFca]:
    """CSV valor mobiliário do FCA → papéis com ticker em formato válido.

    O campo é autodeclarado pela empresa: linhas sem código, debêntures e lixo
    ("ADR", "000000", código CVM no lugar do ticker) ficam fora pela regex.
    """
    papeis: list[PapelFca] = []
    for linha in _linhas_csv_cvm(dados):
        codigo = linha["Codigo_Negociacao"].strip().upper()
        if not _RE_TICKER.match(codigo):
            continue
        papeis.append(
            PapelFca(
                cnpj=normalizar_cnpj(linha["CNPJ_Companhia"]),
                ticker=codigo,
                vigente_de=_data_iso(linha["Data_Inicio_Negociacao"].strip()),
                vigente_ate=_data_iso(linha["Data_Fim_Negociacao"].strip()),
            )
        )
    return papeis


def mesclar_fca(anos: Sequence[Iterable[PapelFca]]) -> dict[str, PapelFca]:
    """Mescla FCAs do ano mais recente para o mais antigo → {ticker: papel}.

    O FCA é o retrato anual inteiro da empresa: se ela aparece num ano mais
    recente, os papéis dela em anos anteriores são ignorados (não somados).
    O portal publica só a última versão de cada documento (validado em
    2026-07-07 nos arquivos de 2025 e 2026), então não há seleção por Versao.
    """
    resultado: dict[str, PapelFca] = {}
    cnpjs_de_anos_mais_recentes: set[str] = set()
    for ano in anos:
        papeis = list(ano)
        for papel in papeis:
            if papel.cnpj in cnpjs_de_anos_mais_recentes:
                continue
            existente = resultado.get(papel.ticker)
            if existente is not None and existente.cnpj != papel.cnpj:
                raise ValueError(
                    f"ticker {papel.ticker} aponta para dois CNPJs no FCA: "
                    f"{existente.cnpj} e {papel.cnpj}"
                )
            resultado[papel.ticker] = papel
        cnpjs_de_anos_mais_recentes.update(p.cnpj for p in papeis)
    return resultado


def parse_busca_b3(dados: bytes) -> list[EmpresaB3]:
    """Resposta do GetInitialCompanies da B3 → empresas candidatas do radical buscado."""
    corpo = json.loads(dados.decode("utf-8"))
    return [
        EmpresaB3(
            radical=item["issuingCompany"].strip().upper(),
            codigo_cvm=int(item["codeCVM"]),
            cnpj=normalizar_cnpj(item["cnpj"]),
            data_listagem=_data_br(item.get("dateListing", "")),
        )
        for item in corpo["results"]
    ]


def _resolver_cnpj(
    ticker: str,
    fca: Mapping[str, PapelFca],
    buscar_b3: Callable[[str], list[EmpresaB3]],
) -> tuple[str, EmpresaB3 | None] | None:
    """Ticker → CNPJ: primeiro pelo FCA; senão, busca B3 pelo radical (match exato)."""
    papel_fca = fca.get(ticker)
    if papel_fca is not None:
        return papel_fca.cnpj, None
    formato = _RE_TICKER.match(ticker)
    if formato is None:
        return None
    radical = formato.group(1)
    exatas = [r for r in buscar_b3(radical) if r.radical == radical]
    if len(exatas) != 1:
        return None
    return exatas[0].cnpj, exatas[0]


def montar_universo(
    carteira: Sequence[PapelCarteira],
    fca: Mapping[str, PapelFca],
    cadastro: Mapping[str, EmpresaCadastro],
    buscar_b3: Callable[[str], list[EmpresaB3]],
) -> list[EmpresaUniverso]:
    """Junta carteira + FCA + cadastro (+ fallback B3) e resolve até o código CVM.

    Duas classes da mesma empresa na carteira (ex. BBDC3/BBDC4) viram uma única
    empresa. Qualquer ticker não resolvido derruba a montagem com a lista completa
    dos faltantes (TickersNaoMapeadosError) — nunca descarte silencioso.
    """
    papeis_por_cnpj: dict[str, list[PapelFca]] = {}
    for papel_fca in fca.values():
        papeis_por_cnpj.setdefault(papel_fca.cnpj, []).append(papel_fca)

    empresas: dict[int, EmpresaUniverso] = {}
    nao_mapeados: list[str] = []
    for papel in carteira:
        resolucao = _resolver_cnpj(papel.ticker, fca, buscar_b3)
        empresa_cadastro = cadastro.get(resolucao[0]) if resolucao else None
        if resolucao is None or empresa_cadastro is None:
            nao_mapeados.append(papel.ticker)
            continue
        if empresa_cadastro.codigo_cvm in empresas:
            continue  # segunda classe da mesma empresa

        _, empresa_b3 = resolucao
        aliases = [
            Alias(tipo="ticker", valor=p.ticker, vigente_de=p.vigente_de, vigente_ate=p.vigente_ate)
            for p in sorted(papeis_por_cnpj.get(empresa_cadastro.cnpj, []), key=lambda p: p.ticker)
        ]
        if empresa_b3 is not None and papel.ticker not in {a.valor for a in aliases}:
            aliases.append(
                Alias(tipo="ticker", valor=papel.ticker, vigente_de=empresa_b3.data_listagem)
            )
        aliases.append(Alias(tipo="razao_social", valor=empresa_cadastro.razao_social))

        empresas[empresa_cadastro.codigo_cvm] = EmpresaUniverso(
            codigo_cvm=empresa_cadastro.codigo_cvm,
            cnpj=empresa_cadastro.cnpj,
            nome_pregao=papel.nome_pregao,
            setor=empresa_cadastro.setor,
            situacao=empresa_cadastro.situacao,
            aliases=aliases,
        )

    if nao_mapeados:
        raise TickersNaoMapeadosError(nao_mapeados)
    return sorted(empresas.values(), key=lambda e: e.codigo_cvm)


# --- download das fontes (o CLI usa; testes unitários usam só os parsers acima)


def _payload_b64(parametros: Mapping[str, object]) -> str:
    return base64.b64encode(json.dumps(parametros).encode("utf-8")).decode("ascii")


def baixar_cadastro(cliente: httpx.Client, espera: Callable[[float], None] = time.sleep) -> bytes:
    resposta = get_com_retry(cliente, URL_CADASTRO, espera)
    resposta.raise_for_status()
    return resposta.content


def baixar_fca_valor_mobiliario(
    cliente: httpx.Client, ano: int, espera: Callable[[float], None] = time.sleep
) -> bytes | None:
    """CSV valor mobiliário de dentro do ZIP anual do FCA; None se o ano não existir."""
    resposta = get_com_retry(cliente, URL_FCA_ZIP.format(ano=ano), espera)
    if resposta.status_code == 404:
        return None
    resposta.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resposta.content)) as pacote:
        return pacote.read(f"fca_cia_aberta_valor_mobiliario_{ano}.csv")


def baixar_carteira_ibrx(
    cliente: httpx.Client, espera: Callable[[float], None] = time.sleep
) -> bytes:
    payload = _payload_b64(
        {
            "language": "pt-br",
            "pageNumber": 1,
            "pageSize": 120,
            "index": INDICE_IBRX100,
            "segment": "1",
        }
    )
    resposta = get_com_retry(cliente, URL_CARTEIRA_INDICE.format(payload=payload), espera)
    resposta.raise_for_status()
    return resposta.content


def buscar_listadas_b3(
    cliente: httpx.Client, radical: str, espera: Callable[[float], None] = time.sleep
) -> list[EmpresaB3]:
    payload = _payload_b64(
        {"language": "pt-br", "pageNumber": 1, "pageSize": 20, "company": radical}
    )
    resposta = get_com_retry(cliente, URL_BUSCA_LISTADAS.format(payload=payload), espera)
    resposta.raise_for_status()
    return parse_busca_b3(resposta.content)
