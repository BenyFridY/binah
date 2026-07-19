"""Financials estruturados ITR/DFP da CVM (Etapa 4): parse, escala e 4T derivado.

Tudo aqui é determinístico (§14: LLM nunca faz trabalho que código faz melhor).
Realidades do dado validadas em 2026-07-07 contra os ZIPs oficiais (ITR/DFP 2025):

- latin-1, separador `;` (§15.1); ESCALA_MOEDA tem MIL e UNIDADE de verdade
  (~3% UNIDADE; caso real: Vivara) → vl_conta é normalizado p/ unidade (§15.2);
- a data de entrega (DT_RECEB) SÓ existe no CSV de metadado do ZIP; o join com
  as demonstrações é por (codigo_cvm, dt_refer, versao);
- os arquivos de demonstração guardam SÓ a última versão de cada entrega (o
  metadado guarda todas) — o banco é quem acumula reapresentações (§12.3);
- a DRE do ITR traz trimestre isolado E acumulado, distinguíveis por
  DT_INI_EXERC; DFC/DVA/DRA vêm só acumulados → 4T = DFP - acumulado 3T (§15.5),
  casando DT_INI_EXERC (nunca assumir ano-calendário, §15.12);
- DMPL tem COLUNA_DF (componente do PL): a mesma conta aparece N vezes;
- BP (BPA/BPP) é estoque: sem DT_INI_EXERC e sem 4T a derivar.
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from decimal import Decimal
from typing import Literal, NamedTuple

import httpx
from pydantic import BaseModel

from ingestion.http import get_com_retry
from ingestion.ipe import ENCODING_CVM

URL_FINANCIALS_ZIP = (
    "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/{doc}/DADOS/{doc_minusculo}_cia_aberta_{ano}.zip"
)
MIL = Decimal(1000)
# Família de contas em reais/ação (LPA): a CVM NÃO aplica ESCALA_MOEDA nelas
PREFIXO_CONTA_POR_ACAO = "3.99"

# Demonstrações de fluxo: têm DT_INI_EXERC e 4T derivável. BP é estoque (a DFP
# anual JÁ é a posição de fim de ano) e a DMPL não subtrai (saldos por coluna).
DEMONSTRACOES_FLUXO = frozenset({"DRE", "DFC_MD", "DFC_MI", "DRA", "DVA"})

# Rótulo semântico SÓ onde o significado é estável entre templates: no plano de
# contas de banco o nível 2 diverge do de indústria (3.05 do Bradesco ≠ EBIT),
# mas 3.01 e 3.11 significam o mesmo em ambos (validado com dado real).
METRICAS_SEMANTICAS: dict[tuple[str, str], str] = {
    ("DRE", "3.01"): "receita",
    ("DRE", "3.11"): "lucro_liquido",
}

# 4T = anual - acumulado 3T exige que o acumulado termine ~3 meses antes do fim
# do exercício; acumulado de 2T daria um "4T" de dois trimestres (nunca chutar).
_JANELA_3T_DIAS = range(80, 101)

DocType = Literal["ITR", "DFP"]


class EntregaFinancial(BaseModel):
    """Uma entrega no CSV de metadado do ZIP — a fonte do point-in-time (DT_RECEB)."""

    codigo_cvm: int
    doc_type: DocType
    dt_refer: date
    versao: int
    dt_receb: date  # precisão diária, como no IPE
    id_doc: int
    link_doc: str


class LinhaFinancial(BaseModel):
    """Uma conta de demonstração (só ÚLTIMO; vl_conta já normalizado p/ unidade)."""

    codigo_cvm: int
    doc_type: DocType
    dt_refer: date
    versao: int
    consolidado: bool
    demonstracao: str
    moeda: str
    escala_aplicada: bool  # True = veio em MIL e foi multiplicado por 1000 (§15.2)
    dt_ini_exerc: date | None  # None em BP (estoque não tem início de período)
    dt_fim_exerc: date
    coluna_df: str | None  # componente do PL — só na DMPL
    cd_conta: str
    ds_conta: str
    vl_conta: Decimal


class PacoteFinancials(NamedTuple):
    """Conteúdo útil de um ZIP anual: metadado + demonstrações presentes."""

    metadado: bytes
    demonstracoes: dict[tuple[str, bool], bytes]  # (demonstracao, consolidado) → CSV


class Derivada4T(NamedTuple):
    codigo_cvm: int
    periodo: str  # "2025T4" (ano fiscal = ano do fim do exercício)
    demonstracao: str
    cd_conta: str
    ds_conta: str
    consolidado: bool
    metrica: str | None
    valor: Decimal


class Resultado4T(NamedTuple):
    derivadas: list[Derivada4T]
    anomalias: int  # contas anuais sem acumulado 3T casável — nada derivado


def parse_metadado(dados: bytes, doc_type: DocType) -> list[EntregaFinancial]:
    """Lê o CSV de metadado do ZIP; falha alto se o tipo do documento divergir."""
    leitor = csv.DictReader(io.StringIO(dados.decode(ENCODING_CVM)), delimiter=";")
    entregas: list[EntregaFinancial] = []
    for linha in leitor:
        if linha["CATEG_DOC"] != doc_type:
            raise ValueError(f"metadado traz {linha['CATEG_DOC']!r}, esperado {doc_type!r}")
        entregas.append(
            EntregaFinancial(
                codigo_cvm=int(linha["CD_CVM"]),
                doc_type=doc_type,
                dt_refer=date.fromisoformat(linha["DT_REFER"]),
                versao=int(linha["VERSAO"]),
                dt_receb=date.fromisoformat(linha["DT_RECEB"]),
                id_doc=int(linha["ID_DOC"]),
                link_doc=linha["LINK_DOC"],
            )
        )
    return entregas


def parse_demonstracao(
    dados: bytes, doc_type: DocType, consolidado: bool, demonstracao: str
) -> list[LinhaFinancial]:
    """Lê um CSV de demonstração: filtra ÚLTIMO (§15.3) e normaliza a escala (§15.2)."""
    leitor = csv.DictReader(io.StringIO(dados.decode(ENCODING_CVM)), delimiter=";")
    linhas: list[LinhaFinancial] = []
    for linha in leitor:
        if linha["ORDEM_EXERC"] != "ÚLTIMO":
            continue  # PENÚLTIMO é o comparativo — derivável, nunca armazenado
        escala = linha["ESCALA_MOEDA"]
        if escala not in ("MIL", "UNIDADE"):  # §15.2: escala nova = falha alto, nunca chute
            raise ValueError(f"ESCALA_MOEDA desconhecida: {escala!r}")
        valor = Decimal(linha["VL_CONTA"])
        dt_ini = linha.get("DT_INI_EXERC")
        # 3.99* (Lucro por Ação) vem em REAIS/AÇÃO mesmo com ESCALA_MOEDA=MIL — o
        # próprio ds_conta diz "(Reais / Ação)"; escalar corromperia todo LPA
        # (bug real corrigido em 2026-07-08, achado da auditoria)
        escalar = escala == "MIL" and not linha["CD_CONTA"].startswith(PREFIXO_CONTA_POR_ACAO)
        linhas.append(
            LinhaFinancial(
                codigo_cvm=int(linha["CD_CVM"]),
                doc_type=doc_type,
                dt_refer=date.fromisoformat(linha["DT_REFER"]),
                versao=int(linha["VERSAO"]),
                consolidado=consolidado,
                demonstracao=demonstracao,
                moeda=linha["MOEDA"],
                escala_aplicada=escalar,
                dt_ini_exerc=date.fromisoformat(dt_ini) if dt_ini else None,
                dt_fim_exerc=date.fromisoformat(linha["DT_FIM_EXERC"]),
                coluna_df=linha.get("COLUNA_DF") or None,
                cd_conta=linha["CD_CONTA"],
                ds_conta=linha["DS_CONTA"],
                vl_conta=valor * MIL if escalar else valor,
            )
        )
    return linhas


def extrair_pacote(
    zip_bytes: bytes, doc_type: DocType, ano: int, demonstracoes: Sequence[str]
) -> PacoteFinancials:
    """Metadado + demonstrações configuradas (con e ind); arquivo ausente só não entra."""
    prefixo = doc_type.lower()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as pacote:
        nomes = set(pacote.namelist())
        metadado = pacote.read(f"{prefixo}_cia_aberta_{ano}.csv")
        arquivos: dict[tuple[str, bool], bytes] = {}
        for demonstracao in demonstracoes:
            for consolidado, sufixo in ((True, "con"), (False, "ind")):
                nome = f"{prefixo}_cia_aberta_{demonstracao}_{sufixo}_{ano}.csv"
                if nome in nomes:
                    arquivos[(demonstracao, consolidado)] = pacote.read(nome)
    return PacoteFinancials(metadado, arquivos)


def baixar_financials(
    cliente: httpx.Client,
    doc_type: DocType,
    ano: int,
    demonstracoes: Sequence[str],
    espera: Callable[[float], None] = time.sleep,
) -> PacoteFinancials | None:
    """ZIP anual do portal com retry/backoff; None se o ano não existir (404)."""
    url = URL_FINANCIALS_ZIP.format(doc=doc_type, doc_minusculo=doc_type.lower(), ano=ano)
    resposta = get_com_retry(cliente, url, espera)
    if resposta.status_code == 404:
        return None
    resposta.raise_for_status()
    return extrair_pacote(resposta.content, doc_type, ano, demonstracoes)


def _vigentes(linhas: Iterable[LinhaFinancial]) -> list[LinhaFinancial]:
    """Só a MAIOR versão de cada entrega — a derivação usa o último conhecimento."""
    versao_max: dict[tuple[int, str, date], int] = {}
    fluxo = [
        linha
        for linha in linhas
        if linha.consolidado
        and linha.demonstracao in DEMONSTRACOES_FLUXO
        and linha.dt_ini_exerc is not None
    ]
    for linha in fluxo:
        chave = (linha.codigo_cvm, linha.doc_type, linha.dt_refer)
        versao_max[chave] = max(versao_max.get(chave, 0), linha.versao)
    return [
        linha
        for linha in fluxo
        if linha.versao == versao_max[(linha.codigo_cvm, linha.doc_type, linha.dt_refer)]
    ]


def _norm_conta(ds_conta: str) -> str:
    """Descrição da conta normalizada p/ comparar ITR vs DFP (espaços/caixa)."""
    return " ".join(ds_conta.split()).casefold()


def derivar_4t(linhas: Iterable[LinhaFinancial]) -> Resultado4T:
    """4T por conta consolidada de fluxo: DFP (anual) - acumulado 3T do ITR (§15.5).

    O casamento é por DT_INI_EXERC igual (mesmo exercício fiscal — nunca assumir
    ano-calendário) + acumulado terminando ~3 meses antes do fim do exercício.
    Sem acumulado 3T não há derivação: conta a anomalia e segue (um "4T" feito
    com acumulado de 2T seria número errado publicado como certo).
    """
    vigentes = _vigentes(linhas)
    acumulados: dict[tuple[int, str, str, date], list[LinhaFinancial]] = defaultdict(list)
    for linha in vigentes:
        if linha.doc_type == "ITR":
            assert linha.dt_ini_exerc is not None  # garantido por _vigentes
            chave = (linha.codigo_cvm, linha.demonstracao, linha.cd_conta, linha.dt_ini_exerc)
            acumulados[chave].append(linha)

    derivadas: list[Derivada4T] = []
    anomalias = 0
    for anual in vigentes:
        if anual.doc_type != "DFP":
            continue
        assert anual.dt_ini_exerc is not None
        candidatos = [
            itr
            for itr in acumulados[
                (anual.codigo_cvm, anual.demonstracao, anual.cd_conta, anual.dt_ini_exerc)
            ]
            if itr.dt_fim_exerc < anual.dt_fim_exerc
        ]
        terceiro_tri = max(candidatos, key=lambda itr: itr.dt_fim_exerc, default=None)
        # cd_conta igual NÃO garante mesma rubrica: a CVM renumera subitens de
        # DFC/DVA entre ITR e DFP (§15.5). Sem ds_conta concordante, subtrair
        # gravaria 4T lixo rotulado certo — melhor não derivar e contar a anomalia.
        if (
            terceiro_tri is None
            or (anual.dt_fim_exerc - terceiro_tri.dt_fim_exerc).days not in _JANELA_3T_DIAS
            or _norm_conta(terceiro_tri.ds_conta) != _norm_conta(anual.ds_conta)
        ):
            anomalias += 1
            continue
        derivadas.append(
            Derivada4T(
                codigo_cvm=anual.codigo_cvm,
                periodo=f"{anual.dt_fim_exerc.year}T4",
                demonstracao=anual.demonstracao,
                cd_conta=anual.cd_conta,
                ds_conta=anual.ds_conta,
                consolidado=True,
                metrica=METRICAS_SEMANTICAS.get((anual.demonstracao, anual.cd_conta)),
                valor=anual.vl_conta - terceiro_tri.vl_conta,
            )
        )
    return Resultado4T(derivadas, anomalias)
