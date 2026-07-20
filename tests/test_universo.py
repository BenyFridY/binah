"""Etapa 1 — parsers e montagem do universo IBrX-100 (fixtures reais da CVM/B3, §15.1)."""

from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from ingestion.universo import (
    EmpresaB3,
    EmpresaUniverso,
    TickersNaoMapeadosError,
    mesclar_fca,
    montar_universo,
    normalizar_cnpj,
    parse_busca_b3,
    parse_cadastro,
    parse_carteira,
    parse_fca_valor_mobiliario,
)

FIXTURES = Path(__file__).parent / "fixtures"

CNPJ_PETROBRAS = "33000167000101"
CNPJ_BRADESCO = "60746948000112"
CNPJ_WEG = "84429695000111"


def _cadastro() -> bytes:
    return (FIXTURES / "cad_cia_aberta_amostra.csv").read_bytes()


def _carteira() -> bytes:
    return (FIXTURES / "carteira_ibrx.json").read_bytes()


def _fca(ano: str) -> bytes:
    return (FIXTURES / f"fca_valor_mobiliario_{ano}_amostra.csv").read_bytes()


def _busca_b3(radical: str) -> list[EmpresaB3]:
    """Fallback B3 alimentado pelas respostas reais gravadas em fixture."""
    arquivo = FIXTURES / f"b3_busca_{radical.lower()}.json"
    if not arquivo.exists():
        return []
    return parse_busca_b3(arquivo.read_bytes())


def _sem_busca(radical: str) -> list[EmpresaB3]:
    raise AssertionError(f"fallback B3 não deveria ser chamado (radical={radical})")


# --- normalização de CNPJ


def test_normalizar_cnpj_remove_pontuacao() -> None:
    assert normalizar_cnpj("33.000.167/0001-01") == CNPJ_PETROBRAS


def test_normalizar_cnpj_reinstala_zeros_a_esquerda() -> None:
    # a busca B3 devolve CNPJ numérico sem zeros à esquerda (ex.: CSN Mineração)
    assert normalizar_cnpj("8902291000115") == "08902291000115"


# --- cadastro CVM (ISO-8859-1, separador ';', duplicatas BALCÃO/BOLSA)


def test_parse_cadastro_amostra_real() -> None:
    empresas = parse_cadastro(_cadastro())
    petrobras = empresas[CNPJ_PETROBRAS]
    assert petrobras.codigo_cvm == 9512
    assert petrobras.razao_social == "PETRÓLEO BRASILEIRO  S.A.  - PETROBRAS"
    assert petrobras.setor == "Petróleo e Gás"
    assert petrobras.situacao == "ATIVO"


def test_parse_cadastro_deduplica_registro_balcao_e_bolsa() -> None:
    # a amostra tem 13 linhas para 10 empresas (Petrobras, CSN e B3 vêm em dupla BALCÃO/BOLSA)
    empresas = parse_cadastro(_cadastro())
    assert len(empresas) == 10


def test_parse_cadastro_mantem_empresa_cancelada() -> None:
    # filtrar não é papel do parser: a 3A Securitizadora (CANCELADA) permanece
    empresas = parse_cadastro(_cadastro())
    assert empresas["11396633000187"].situacao == "CANCELADA"


# --- carteira IBrX-100 (resposta real do endpoint da B3)


def test_parse_carteira_ibrx_amostra_real() -> None:
    papeis = parse_carteira(_carteira())
    assert len(papeis) == 99
    por_ticker = {p.ticker: p for p in papeis}
    assert por_ticker["PETR4"].nome_pregao == "PETROBRAS"
    assert "BBDC3" in por_ticker and "BBDC4" in por_ticker


def test_parse_carteira_recusa_resposta_paginada() -> None:
    # ingest-cvm-4: parse_carteira lia só corpo['results'] (pág. 1) e ignorava
    # corpo['page']. Se a carteira passar de 120 constituintes (ou a B3 paginar),
    # a cauda sumia do universo SEM erro. Guarda fail-loud, irmã de
    # TickersNaoMapeadosError. Fixture REAL com o page ajustado p/ >1 página.
    import json

    from ingestion.universo import CarteiraPaginadaError

    corpo = json.loads(_carteira())
    corpo["page"] = {"pageNumber": 1, "pageSize": 120, "totalRecords": 240, "totalPages": 2}
    with pytest.raises(CarteiraPaginadaError):
        parse_carteira(json.dumps(corpo).encode("utf-8"))


# --- FCA valor mobiliário (lixo real no campo Codigo_Negociacao)


def test_parse_fca_ignora_lixo_e_papeis_sem_ticker() -> None:
    papeis = parse_fca_valor_mobiliario(_fca("2026"))
    tickers = {p.ticker for p in papeis}
    # válidos, incluindo unit (SANB11) e radical com dígito (B3SA3)
    assert tickers == {"PETR3", "PETR4", "BBDC3", "BBDC4", "SANB11", "B3SA3"}
    # o lixo real ("ADR", "25585", "000000", "4030"), debênture e código vazio ficam fora


def test_parse_fca_extrai_cnpj_e_vigencia() -> None:
    papeis = parse_fca_valor_mobiliario(_fca("2026"))
    petr3 = next(p for p in papeis if p.ticker == "PETR3")
    assert petr3.cnpj == CNPJ_PETROBRAS
    assert petr3.vigente_de == date(2018, 5, 14)
    assert petr3.vigente_ate is None


def test_mesclar_fca_ano_anterior_completa_o_mais_recente() -> None:
    # WEG não está na amostra 2026: o ano anterior cobre o buraco (WEGE3)
    mapa = mesclar_fca(
        [
            parse_fca_valor_mobiliario(_fca("2026")),
            parse_fca_valor_mobiliario(_fca("2025")),
        ]
    )
    assert mapa["WEGE3"].cnpj == CNPJ_WEG
    assert mapa["PETR3"].cnpj == CNPJ_PETROBRAS


# --- busca de listadas da B3 (fallback para FCA com lixo)


def test_parse_busca_b3_cnpj_com_zfill_e_codigo_cvm() -> None:
    resultados = parse_busca_b3((FIXTURES / "b3_busca_cmin.json").read_bytes())
    assert len(resultados) == 2  # a busca por "CMIN" devolve também outra empresa
    cmin = next(r for r in resultados if r.radical == "CMIN")
    assert cmin.codigo_cvm == 25585
    assert cmin.cnpj == "08902291000115"  # a B3 devolve "8902291000115", sem o zero
    assert cmin.data_listagem == date(2021, 2, 12)


# --- montagem do universo (join carteira → FCA → cadastro, fallback B3)


def _montar(
    tickers: set[str], busca: Callable[[str], list[EmpresaB3]] = _sem_busca
) -> list[EmpresaUniverso]:
    carteira = [p for p in parse_carteira(_carteira()) if p.ticker in tickers]
    assert len(carteira) == len(tickers), "ticker do cenário ausente da carteira real"
    fca = mesclar_fca(
        [
            parse_fca_valor_mobiliario(_fca("2026")),
            parse_fca_valor_mobiliario(_fca("2025")),
        ]
    )
    cadastro = parse_cadastro(_cadastro())
    return montar_universo(carteira, fca, cadastro, busca)


def test_montar_universo_resolve_ticker_ate_codigo_cvm() -> None:
    (empresa,) = _montar({"PETR4"})
    assert empresa.codigo_cvm == 9512
    assert empresa.cnpj == CNPJ_PETROBRAS
    assert empresa.nome_pregao == "PETROBRAS"
    assert empresa.setor == "Petróleo e Gás"
    assert empresa.situacao == "ATIVO"
    # aliases: TODOS os tickers da empresa no FCA (não só o da carteira) + razão social
    tickers = {a.valor for a in empresa.aliases if a.tipo == "ticker"}
    assert tickers == {"PETR3", "PETR4"}
    razoes = [a.valor for a in empresa.aliases if a.tipo == "razao_social"]
    assert razoes == ["PETRÓLEO BRASILEIRO  S.A.  - PETROBRAS"]


def test_montar_universo_dedupe_duas_classes_da_mesma_empresa() -> None:
    (empresa,) = _montar({"BBDC3", "BBDC4"})
    assert empresa.codigo_cvm == 906
    tickers = {a.valor for a in empresa.aliases if a.tipo == "ticker"}
    assert tickers == {"BBDC3", "BBDC4"}


def test_montar_universo_fallback_b3_quando_fca_tem_lixo() -> None:
    # BTG (BPAC11) e CSN Mineração (CMIN3) preencheram o FCA com lixo; a busca B3 resolve
    empresas = _montar({"BPAC11", "CMIN3"}, busca=_busca_b3)
    por_codigo = {e.codigo_cvm: e for e in empresas}
    btg = por_codigo[22616]
    assert btg.cnpj == "30306294000145"
    assert btg.situacao == "ATIVO"  # situação/setor vêm do cadastro CVM, não da B3
    assert btg.setor == "Bancos"
    (alias_ticker,) = [a for a in btg.aliases if a.tipo == "ticker"]
    assert alias_ticker.valor == "BPAC11"
    assert alias_ticker.vigente_de == date(2011, 11, 10)  # dateListing da B3 (dd/mm/aaaa)
    assert por_codigo[25585].cnpj == "08902291000115"


def test_montar_universo_ticker_sem_mapeamento_erra_com_relatorio() -> None:
    # VALE3 é real na carteira, mas está fora das amostras e a busca não devolve nada
    with pytest.raises(TickersNaoMapeadosError) as exc:
        _montar({"PETR4", "VALE3"}, busca=lambda radical: [])
    assert exc.value.tickers == ["VALE3"]
    assert "VALE3" in str(exc.value)


def test_downloads_do_universo_passam_por_get_com_retry() -> None:
    """ingest-cvm-2: os downloads do universo passam pelo get_com_retry (§18) —
    um 429 transitório sofre backoff em vez de derrubar a carga inteira; o 404
    do FCA segue devolvendo None (guarda preservada)."""
    import httpx

    from ingestion.universo import baixar_cadastro, baixar_fca_valor_mobiliario

    n = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        return httpx.Response(200, content=b"cadastro-ok") if n >= 2 else httpx.Response(429)

    esperas: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as cliente:
        assert baixar_cadastro(cliente, espera=esperas.append) == b"cadastro-ok"
    assert esperas == [1.0]  # 1 retry após o 429 (antes: raise no primeiro 429)

    with httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(404))) as cliente:
        assert baixar_fca_valor_mobiliario(cliente, 1999, espera=lambda _f: None) is None
