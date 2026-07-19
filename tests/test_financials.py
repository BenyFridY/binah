"""Etapa 4 — parser ITR/DFP, escala, períodos, DMPL e 4T derivado (fixtures reais).

Amostras recortadas dos ZIPs oficiais de 2025 (baixados em 2026-07-07):
Petrobras (indústria, MIL), Bradesco (banco — plano de contas nível 2 com outro
significado) e Vivara (publica em UNIDADE — ~3% das linhas reais).
"""

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from ingestion.financials import (
    LinhaFinancial,
    baixar_financials,
    derivar_4t,
    parse_demonstracao,
    parse_metadado,
)

FIXTURES = Path(__file__).parent / "fixtures"

PETROBRAS = 9512
BRADESCO = 906
VIVARA = 24805

# Números reais do 4T25 da Petrobras (escala MIL nos arquivos → normalizados x1000).
# Consistência interna conferida à mão: 1T (123.144.000) + 2T isolado (119.128.000)
# + 3T isolado (127.906.000) = acumulado 3T oficial (370.178.000), centavo a centavo.
RECEITA_ANUAL_2025 = Decimal("497549000000")
RECEITA_ACUMULADA_3T = Decimal("370178000000")
RECEITA_4T = Decimal("127371000000")  # anual - acumulado 3T
LUCRO_4T = Decimal("15653000000")  # 110.605.000 - 94.952.000 (MIL)


def _dre_itr() -> list[LinhaFinancial]:
    return parse_demonstracao(
        (FIXTURES / "itr_dre_con_2025_amostra.csv").read_bytes(),
        doc_type="ITR",
        consolidado=True,
        demonstracao="DRE",
    )


def _dre_dfp() -> list[LinhaFinancial]:
    return parse_demonstracao(
        (FIXTURES / "dfp_dre_con_2025_amostra.csv").read_bytes(),
        doc_type="DFP",
        consolidado=True,
        demonstracao="DRE",
    )


def test_parse_metadado_tem_reapresentacao_real() -> None:
    # A data de entrega (DT_RECEB) SÓ existe no CSV de metadado do ZIP; o join é por
    # (codigo_cvm, dt_refer, versao). O 2T25 da Petrobras foi reapresentado no MESMO
    # dia: v1 e v2 convivem no metadado (caso real de §12.3).
    entregas = parse_metadado((FIXTURES / "itr_meta_2025_amostra.csv").read_bytes(), doc_type="ITR")
    assert len(entregas) == 10  # Petrobras 4 (1T, 2T v1, 2T v2, 3T) + Bradesco 3 + Vivara 3
    petro_2t = [
        e for e in entregas if e.codigo_cvm == PETROBRAS and e.dt_refer == date(2025, 6, 30)
    ]
    assert {e.versao for e in petro_2t} == {1, 2}
    assert all(e.dt_receb == date(2025, 8, 7) for e in petro_2t)
    assert all(e.doc_type == "ITR" for e in entregas)


def test_parse_demonstracao_filtra_ultimo_e_normaliza_escala() -> None:
    # §15.3: cada linha vem em par ÚLTIMO/PENÚLTIMO — só ÚLTIMO entra (o comparativo
    # é derivável). §15.2: ESCALA_MOEDA=MIL normaliza x1000 com escala_aplicada=True;
    # UNIDADE (Vivara, caso real) fica intacta com escala_aplicada=False.
    linhas = _dre_dfp()
    assert len(linhas) == 123  # 246 linhas brutas, metade é PENÚLTIMO

    receita_petro = next(
        linha for linha in linhas if linha.codigo_cvm == PETROBRAS and linha.cd_conta == "3.01"
    )
    assert receita_petro.vl_conta == RECEITA_ANUAL_2025
    assert receita_petro.escala_aplicada is True
    assert receita_petro.moeda == "REAL"
    assert receita_petro.dt_refer == date(2025, 12, 31)

    receita_vivara = next(
        linha for linha in linhas if linha.codigo_cvm == VIVARA and linha.cd_conta == "3.01"
    )
    assert receita_vivara.vl_conta == Decimal("3026581564")  # já era unidade: intacto
    assert receita_vivara.escala_aplicada is False


def test_conta_por_acao_nao_sofre_escala() -> None:
    # Bug real corrigido em 2026-07-08 (auditoria): a CVM grava a família 3.99
    # (Lucro por Ação) em REAIS POR AÇÃO mesmo quando ESCALA_MOEDA=MIL — o próprio
    # ds_conta diz "(Reais / Ação)". Multiplicar por 1000 corrompia todos os LPAs
    # (Petrobras 2023 tinha "9.570" no banco; o real é R$ 9,57).
    linhas = _dre_dfp()
    lpa_on = next(
        linha
        for linha in linhas
        if linha.codigo_cvm == PETROBRAS and linha.cd_conta == "3.99.01.01"
    )
    assert lpa_on.vl_conta == Decimal("8.54")  # valor bruto real do arquivo de 2025
    assert lpa_on.escala_aplicada is False
    # as contas monetárias da MESMA entrega continuam normalizadas x1000
    receita = next(
        linha for linha in linhas if linha.codigo_cvm == PETROBRAS and linha.cd_conta == "3.01"
    )
    assert receita.escala_aplicada is True


def test_parse_demonstracao_distingue_trimestre_de_acumulado() -> None:
    # A DRE do ITR traz o trimestre isolado E o acumulado do exercício para a mesma
    # conta — distinguíveis apenas por DT_INI_EXERC. Perder essa distinção colapsaria
    # os dois períodos numa chave só.
    linhas = _dre_itr()
    receita_2t = {
        linha.dt_ini_exerc: linha
        for linha in linhas
        if linha.codigo_cvm == PETROBRAS
        and linha.dt_refer == date(2025, 6, 30)
        and linha.cd_conta == "3.01"
    }
    assert set(receita_2t) == {date(2025, 4, 1), date(2025, 1, 1)}
    assert receita_2t[date(2025, 4, 1)].vl_conta == Decimal("119128000000")  # 2T isolado
    assert receita_2t[date(2025, 1, 1)].vl_conta == Decimal("242272000000")  # acumulado
    # Achado real: o arquivo de demonstração guarda SÓ a última versão (v2) —
    # a v1 do metadado não tem linhas aqui; o banco é quem acumula versões.
    assert all(linha.versao == 2 for linha in receita_2t.values())


def test_parse_dmpl_tem_coluna_df() -> None:
    # DMPL é a única demonstração com COLUNA_DF (componente do PL): a MESMA conta
    # aparece N vezes, uma por coluna — sem coluna_df na chave, N-1 linhas somem.
    linhas = parse_demonstracao(
        (FIXTURES / "itr_dmpl_con_2025_amostra.csv").read_bytes(),
        doc_type="ITR",
        consolidado=True,
        demonstracao="DMPL",
    )
    saldos_iniciais = [linha for linha in linhas if linha.cd_conta == "5.01"]
    colunas = {linha.coluna_df for linha in saldos_iniciais}
    assert len(saldos_iniciais) == len(colunas) >= 4  # uma linha por componente do PL
    assert all(linha.coluna_df for linha in linhas)


def test_parse_bpa_sem_dt_ini() -> None:
    # Balanço é estoque: os arquivos BPA/BPP não têm DT_INI_EXERC (validado no header
    # real) — o campo fica None e não entra em derivação de fluxo.
    linhas = parse_demonstracao(
        (FIXTURES / "itr_bpa_con_2025_amostra.csv").read_bytes(),
        doc_type="ITR",
        consolidado=True,
        demonstracao="BPA",
    )
    assert linhas
    assert all(linha.dt_ini_exerc is None for linha in linhas)
    assert all(linha.dt_fim_exerc == date(2025, 3, 31) for linha in linhas)


def test_derivar_4t_por_conta_com_numeros_reais() -> None:
    # §15.5: 4T não existe como ITR → 4T = DFP (anual) - acumulado 3T, por conta.
    # Números conferidos à mão contra o release do 4T25 da Petrobras.
    resultado = derivar_4t(_dre_dfp() + _dre_itr())
    por_conta = {
        (d.codigo_cvm, d.cd_conta): d for d in resultado.derivadas if d.demonstracao == "DRE"
    }

    receita = por_conta[(PETROBRAS, "3.01")]
    assert receita.valor == RECEITA_4T
    assert receita.periodo == "2025T4"
    assert receita.metrica == "receita"  # 3.01 é estável em todos os templates
    assert receita.consolidado is True

    lucro = por_conta[(PETROBRAS, "3.11")]
    assert lucro.valor == LUCRO_4T
    assert lucro.metrica == "lucro_liquido"

    # Deriva TODAS as contas (decisão do Beny: não perder info), não só as nomeadas
    contas_petro = {c for cvm, c in por_conta if cvm == PETROBRAS}
    assert {"3.01", "3.02", "3.05", "3.11"} <= contas_petro
    assert por_conta[(PETROBRAS, "3.05")].metrica is None  # 3.05 muda de significado p/ banco

    # Banco (Bradesco) e empresa em UNIDADE (Vivara) também derivam
    assert (BRADESCO, "3.01") in por_conta
    assert (VIVARA, "3.01") in por_conta


def test_derivar_4t_sem_3t_nao_deriva() -> None:
    # Sem o acumulado do 3T não há como fechar o ano: nada é derivado (nunca chutar
    # com o acumulado errado — 2T daria um "4T" de dois trimestres) e a anomalia conta.
    sem_3t = [
        linha
        for linha in _dre_dfp() + _dre_itr()
        if linha.codigo_cvm == PETROBRAS
        and not (linha.doc_type == "ITR" and linha.dt_refer == date(2025, 9, 30))
    ]
    resultado = derivar_4t(sem_3t)
    assert resultado.derivadas == []
    assert resultado.anomalias > 0


def _fluxo(cd_conta: str, ds_conta: str, *, doc_type: str, dt_fim: date, vl: str) -> LinhaFinancial:
    return LinhaFinancial(
        codigo_cvm=PETROBRAS,
        doc_type=doc_type,
        dt_refer=dt_fim,
        versao=1,
        consolidado=True,
        demonstracao="DFC_MI",
        moeda="REAL",
        escala_aplicada=False,
        dt_ini_exerc=date(2025, 1, 1),
        dt_fim_exerc=dt_fim,
        coluna_df=None,
        cd_conta=cd_conta,
        ds_conta=ds_conta,
        vl_conta=Decimal(vl),
    )


def test_derivar_4t_recusa_casamento_com_ds_conta_divergente() -> None:
    """D1: a CVM renumera a MESMA rubrica entre ITR e DFP ('Dividendos pagos' é
    6.03.02 no ITR e 6.03.03 na DFP, achado real). Casar por cd_conta e subtrair
    cego gravaria um 4T LIXO rotulado com o nome certo. Se o cd_conta bate mas o
    ds_conta diverge, NÃO deriva (conta anomalia); ds_conta igual segue derivando."""
    dez, setembro = date(2025, 12, 31), date(2025, 9, 30)
    linhas = [
        # armadilha: mesmo cd_conta, ds_conta diferente entre DFP e ITR
        _fluxo("6.03.03", "Dividendos pagos", doc_type="DFP", dt_fim=dez, vl="-1450"),
        _fluxo(
            "6.03.03",
            "Juros sobre capital próprio pagos",
            doc_type="ITR",
            dt_fim=setembro,
            vl="-2900",
        ),
        # legítimo: cd_conta E ds_conta iguais → deriva normal (300 = 1000 - 700)
        _fluxo("6.01.01", "Recebimentos de clientes", doc_type="DFP", dt_fim=dez, vl="1000"),
        _fluxo("6.01.01", "Recebimentos de clientes", doc_type="ITR", dt_fim=setembro, vl="700"),
    ]
    resultado = derivar_4t(linhas)
    contas = {d.cd_conta for d in resultado.derivadas}
    assert "6.03.03" not in contas  # a armadilha NÃO vira número
    assert "6.01.01" in contas  # o casamento legítimo passa
    legitima = next(d for d in resultado.derivadas if d.cd_conta == "6.01.01")
    assert legitima.valor == Decimal("300")
    assert resultado.anomalias >= 1  # a armadilha é contada, nunca muda


def test_baixar_financials_retry_404_e_arquivo_ausente() -> None:
    metadado = (FIXTURES / "itr_meta_2025_amostra.csv").read_bytes()
    dre = (FIXTURES / "itr_dre_con_2025_amostra.csv").read_bytes()
    pacote_zip = io.BytesIO()
    with zipfile.ZipFile(pacote_zip, "w") as saida:
        saida.writestr("itr_cia_aberta_2025.csv", metadado)
        saida.writestr("itr_cia_aberta_DRE_con_2025.csv", dre)

    tentativas = 0

    def instavel(pedido: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        assert pedido.url.path.endswith("/DOC/ITR/DADOS/itr_cia_aberta_2025.zip")
        if tentativas < 3:
            return httpx.Response(503)
        return httpx.Response(200, content=pacote_zip.getvalue())

    esperas: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(instavel)) as cliente:
        pacote = baixar_financials(cliente, "ITR", 2025, ("DRE",), espera=esperas.append)
    assert esperas == [1.0, 2.0]  # retry com backoff compartilhado (ingestion/http.py)
    assert pacote is not None
    assert pacote.metadado == metadado
    assert pacote.demonstracoes[("DRE", True)] == dre
    # DRE_ind não está no ZIP: ausência é reportada (anomalia), nunca explosão
    assert ("DRE", False) not in pacote.demonstracoes

    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404))) as cliente:
        assert baixar_financials(cliente, "ITR", 1999, ("DRE",), espera=esperas.append) is None

    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as cliente,
        pytest.raises(httpx.HTTPStatusError),
    ):
        baixar_financials(cliente, "ITR", 2025, ("DRE",), espera=lambda _: None)
