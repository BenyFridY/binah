"""Etapa 2 — parser IPE, filtro, vínculo de versões e download com retry (fixtures reais)."""

import io
import zipfile
from datetime import UTC, date
from pathlib import Path

import httpx
import pytest

from core.config import CATEGORIAS_IPE_PADRAO
from ingestion.ipe import (
    DocumentoVersao,
    LinhaIpe,
    baixar_ipe,
    filtrar_ipe,
    grupo_logico,
    meia_noite_sp,
    parse_ipe,
    vincular_versoes,
)

FIXTURES = Path(__file__).parent / "fixtures"
AMOSTRA_2026 = FIXTURES / "ipe_cia_aberta_2026_amostra.csv"

# Protocolos reais da amostra (recorte do ZIP oficial de 2026, baixado em 2026-07-07)
FR_PETROBRAS = "009512IPE280120260137027168-94"
BOLETIM_V1 = "009512IPE160420260119639368-65"
BOLETIM_V3 = "009512IPE160420260381550020-83"
BOLETIM_V4 = "009512IPE160420260458055485-70"
PROPOSTA_V1 = "000906IPE100320260139254898-21"
PROPOSTA_V2 = "000906IPE100320260296142167-67"
PROPOSTA_V3 = "000906IPE100320260308519182-58"
LINHA_DUPLICADA = "080152IPE260620260166648690-43"
REFERENCIA_LIXO = "017884IPE300430260135920718-39"


def _linhas_2026() -> list[LinhaIpe]:
    return parse_ipe(AMOSTRA_2026.read_bytes()).linhas


def _docs(linhas: list[LinhaIpe]) -> list[DocumentoVersao]:
    return [DocumentoVersao(grupo_logico(linha), linha.versao, linha.protocolo) for linha in linhas]


def test_parse_ipe_amostra_real() -> None:
    resultado = parse_ipe(AMOSTRA_2026.read_bytes())
    # 19 linhas reais - 1 sem protocolo - 1 duplicata exata = 17
    assert len(resultado.linhas) == 17
    fato = next(linha for linha in resultado.linhas if linha.protocolo == FR_PETROBRAS)
    assert fato.codigo_cvm == 9512
    assert fato.categoria == "Fato Relevante"
    assert fato.tipo is None
    assert fato.especie is None
    assert fato.assunto == "Petrobras aumenta Reservas Provadas em 2025"
    assert fato.data_referencia == date(2026, 1, 28)
    assert fato.data_entrega == date(2026, 1, 28)
    assert fato.versao == 1
    assert fato.link_download.startswith("https://www.rad.cvm.gov.br/ENET/")


def test_parse_ipe_dedupe_linhas_identicas() -> None:
    # O arquivo real de 2026 traz pares de linhas byte a byte idênticas (86 casos)
    repetidas = [linha for linha in _linhas_2026() if linha.protocolo == LINHA_DUPLICADA]
    assert len(repetidas) == 1


def test_parse_ipe_pula_linha_sem_protocolo() -> None:
    # 392 linhas reais de 2026 vêm sem Protocolo_Entrega (todas "Relatório Proventos")
    resultado = parse_ipe(AMOSTRA_2026.read_bytes())
    assert resultado.sem_protocolo == 1
    assert all(linha.protocolo for linha in resultado.linhas)
    assert not any(linha.categoria == "Relatório Proventos" for linha in resultado.linhas)


def test_parse_ipe_data_referencia_com_ano_lixo() -> None:
    # Empresas digitam errado: ano 3026 existe no arquivo real e não pode quebrar o parse
    linha = next(linha for linha in _linhas_2026() if linha.protocolo == REFERENCIA_LIXO)
    assert linha.data_referencia == date(3026, 4, 30)


def test_filtrar_ipe_por_categoria_e_universo() -> None:
    filtradas = filtrar_ipe(_linhas_2026(), CATEGORIAS_IPE_PADRAO, {9512, 906})
    assert len(filtradas) == 9  # Petrobras: FR + 3 boletins + comunicado; Bradesco: 3 + DF
    assert {linha.codigo_cvm for linha in filtradas} == {9512, 906}
    assert all(linha.categoria in CATEGORIAS_IPE_PADRAO for linha in filtradas)


def test_vincular_versoes_cadeia_simples() -> None:
    proposta = [linha for linha in _linhas_2026() if linha.especie == "Proposta da Administração"]
    assert sorted(linha.versao for linha in proposta) == [1, 2, 3]
    vinculos = vincular_versoes(_docs(proposta))
    assert vinculos.grupos_ambiguos == 0
    assert vinculos.alvos == {PROPOSTA_V1: PROPOSTA_V2, PROPOSTA_V2: PROPOSTA_V3, PROPOSTA_V3: None}


def test_vincular_versoes_cadeia_com_lacuna() -> None:
    # Caso real da Petrobras: v2 sumiu do arquivo oficial; a cadeia liga v1→v3→v4
    boletins = [linha for linha in _linhas_2026() if linha.especie == "Boletim de voto a distância"]
    assert sorted(linha.versao for linha in boletins) == [1, 3, 4]
    vinculos = vincular_versoes(_docs(boletins))
    assert vinculos.grupos_ambiguos == 0
    assert vinculos.alvos == {BOLETIM_V1: BOLETIM_V3, BOLETIM_V3: BOLETIM_V4, BOLETIM_V4: None}


def test_vincular_versoes_grupo_ambiguo_sem_vinculo() -> None:
    # Caso real 16101: dois avisos distintos, cada um com v1 e v2, mesma chave lógica —
    # impossível saber qual v2 substitui qual v1; vincular errado esconderia documento
    avisos = [linha for linha in _linhas_2026() if linha.categoria == "Aviso aos Acionistas"]
    assert sorted(linha.versao for linha in avisos) == [1, 1, 2, 2]
    vinculos = vincular_versoes(_docs(avisos))
    assert vinculos.grupos_ambiguos == 1
    assert set(vinculos.alvos) == {linha.protocolo for linha in avisos}
    assert all(alvo is None for alvo in vinculos.alvos.values())


def test_baixar_ipe_retry_backoff_e_404() -> None:
    csv_real = AMOSTRA_2026.read_bytes()
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w") as zip_saida:
        zip_saida.writestr("ipe_cia_aberta_2026.csv", csv_real)

    tentativas = 0

    def instavel(pedido: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        if tentativas < 3:
            return httpx.Response(503)
        return httpx.Response(200, content=pacote.getvalue())

    esperas: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(instavel)) as cliente:
        assert baixar_ipe(cliente, 2026, espera=esperas.append) == csv_real
    assert tentativas == 3
    assert esperas == [1.0, 2.0]  # backoff exponencial entre tentativas

    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404))) as cliente:
        assert baixar_ipe(cliente, 1999, espera=esperas.append) is None
    assert esperas == [1.0, 2.0]  # 404 é resposta definitiva, não gera retry

    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as cliente,
        pytest.raises(httpx.HTTPStatusError),  # 3 falhas seguidas propagam
    ):
        baixar_ipe(cliente, 2026, espera=lambda _: None)


def test_obter_linhas_dedupe_protocolo_entre_arquivos() -> None:
    # Real: 3 protocolos de 2023 reaparecem no arquivo de 2024 (documento re-listado).
    # O mesmo arquivo duas vezes prova a regra: cada protocolo entra uma única vez.
    from ingestion.carga_ipe import obter_linhas_das_fontes

    resultado = obter_linhas_das_fontes([AMOSTRA_2026, AMOSTRA_2026], anos=[])
    assert len(resultado.linhas) == 17  # idêntico a parsear o arquivo uma vez
    assert len({linha.protocolo for linha in resultado.linhas}) == 17
    assert resultado.sem_protocolo == 2  # contagem de linhas do CSV, por arquivo lido


def test_meia_noite_sp() -> None:
    # Decisão 2026-07-07: IPE só tem a data da entrega (§15.8 não vale aqui);
    # armazenamos TIMESTAMPTZ à meia-noite de São Paulo, precisão diária
    momento = meia_noite_sp(date(2026, 5, 13))
    assert momento.isoformat() == "2026-05-13T00:00:00-03:00"
    assert momento.astimezone(UTC).isoformat() == "2026-05-13T03:00:00+00:00"
