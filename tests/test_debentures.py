"""P5 — crédito/Anbima: debêntures no mercado secundário (roadmap item 2).

Fixture REAL capturada em 2026-07-17 do TXT público diário da ANBIMA
(tests/fixtures/anbima_merc_sec_debentures_2026-07-16.txt): 10 linhas reais do
arquivo de 2026-07-16, cabeçalho intacto. Casos cobertos pelo dado real:

- as 6 debêntures da Petrobras (IPCA +, com Referência NTN-B preenchida — é
  uma DATA, não taxa);
- AERI11: papel sem taxa indicativa no dia ("--") mas com PU a 13% do par;
- AGPI11: PU/duration "N/D";
- VEBMA6 (VOTORANTIM CIMENTOS): a armadilha de substring — "TIM" não pode
  casar dentro de "VOTORANTIM";
- ENERB6: família PREFIXADO.

O nome do emissor no arquivo ("PETRÓLEO BRASILEIRO S/A - PETROBRAS") difere do
cadastro CVM ("PETRÓLEO BRASILEIRO  S.A.  - PETROBRAS") — o casamento é por
razão social NORMALIZADA e EXATA, nunca por substring.
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.models import Company, DebentureQuote
from ingestion.carga_debentures import (
    JOB_DEBENTURES,
    LayoutInesperado,
    executar_carga,
    normalizar_emissor,
    parse_arquivo,
)
from signals.debentures import familia_do_indice, variacao_bps

FIXTURES = Path(__file__).parent / "fixtures"
TEXTO = (FIXTURES / "anbima_merc_sec_debentures_2026-07-16.txt").read_text(encoding="utf-8")
DIA = date(2026, 7, 16)


# ---------------------------------------------------------------------------
# parser (puro, sobre o arquivo real)
# ---------------------------------------------------------------------------


def test_parser_resolve_colunas_por_nome_com_dado_real() -> None:
    linhas = parse_arquivo(TEXTO, DIA)
    assert len(linhas) == 10
    petr26 = next(li for li in linhas if li.codigo == "PETR26")
    assert petr26.data == DIA
    assert petr26.emissor == "PETRÓLEO BRASILEIRO S/A - PETROBRAS (*) (**)"
    assert petr26.vencimento == date(2029, 1, 15)
    assert petr26.indice == "IPCA + 4,2186%"
    assert petr26.taxa_indicativa == Decimal("7.1779")
    assert petr26.pu == Decimal("1400.213138")
    assert petr26.percentual_pu_par == Decimal("93.5648")
    assert petr26.referencia_ntnb == date(2029, 5, 15)
    # papel sem taxa no dia ("--") mas com PU — inadimplente negociando a 13% do par
    aeri = next(li for li in linhas if li.codigo == "AERI11")
    assert aeri.taxa_indicativa is None
    assert aeri.pu == Decimal("120.98373")
    assert aeri.percentual_pu_par == Decimal("13.375")
    assert aeri.duration_dias is None  # "N/D"
    agpi = next(li for li in linhas if li.codigo == "AGPI11")
    assert agpi.pu is None  # "N/D"


def test_parser_recusa_cabecalho_desconhecido() -> None:
    quebrado = TEXTO.replace("Taxa Indicativa", "Taxa Nova")
    with pytest.raises(LayoutInesperado, match="Taxa Indicativa"):
        parse_arquivo(quebrado, DIA)


def test_parser_recusa_linha_com_campos_a_menos() -> None:
    linhas = TEXTO.splitlines()
    linhas.append("XXXX11@SO TRES@CAMPOS")
    with pytest.raises(LayoutInesperado, match="XXXX11"):
        parse_arquivo("\n".join(linhas), DIA)


def test_normalizacao_casa_cvm_com_anbima_sem_armadilha_de_substring() -> None:
    # a mesma empresa escrita dos dois jeitos reais → mesma chave
    assert normalizar_emissor("PETRÓLEO BRASILEIRO S/A - PETROBRAS (*) (**)") == (
        normalizar_emissor("PETRÓLEO BRASILEIRO  S.A.  - PETROBRAS")
    )
    # armadilha real: "TIM" aparece dentro de "VOTORANTIM" — exato não casa
    assert normalizar_emissor("VOTORANTIM CIMENTOS S/A (*)") != normalizar_emissor("TIM S.A.")


def test_familia_do_indice_com_valores_reais() -> None:
    assert familia_do_indice("DI + 1,6%") == "DI+"
    assert familia_do_indice("IPCA + 4,2186%") == "IPCA+"
    assert familia_do_indice("PREFIXADO 13,7%") == "PREFIXADO"
    assert familia_do_indice("112% do DI") == "%DI"
    assert familia_do_indice("IGP-M + 8%") == "OUTRO"


# ---------------------------------------------------------------------------
# carga (integração): universo filtrado, idempotência, dia sem arquivo, DLQ
# ---------------------------------------------------------------------------


def _baixar_fixture(dia: date) -> str | None:
    """Dublê: só o dia real da fixture tem arquivo; os demais, 404 (None)."""
    return TEXTO if dia == DIA else None


@pytest.mark.integration
def test_carga_grava_universo_e_ignora_fora(banco: sa.Engine) -> None:
    resultado = executar_carga(banco, baixar=_baixar_fixture, de=DIA, ate=DIA)
    # universo de teste = Petrobras + Bradesco → só as 6 PETR entram
    assert resultado.gravadas == 6
    assert resultado.ignoradas == 4
    with Session(banco) as sessao:
        linhas = sessao.execute(sa.select(DebentureQuote)).scalars().all()
        assert {li.codigo for li in linhas} == {
            "PETR17",
            "PETR18",
            "PETR26",
            "PETR27",
            "PETR28",
            "PETR38",
        }
        petrobras = sessao.get(Company, linhas[0].company_id)
        assert petrobras is not None and "PETROBRAS" in petrobras.nome_pregao.upper()

    # idempotente: rodar de novo não duplica nem falha
    de_novo = executar_carga(banco, baixar=_baixar_fixture, de=DIA, ate=DIA)
    assert de_novo.gravadas == 0
    with Session(banco) as sessao:
        assert sessao.execute(sa.select(sa.func.count(DebentureQuote.id))).scalar_one() == 6


@pytest.mark.integration
def test_dia_sem_arquivo_conta_e_nao_vira_falha(banco: sa.Engine) -> None:
    sabado = date(2026, 7, 11)
    segunda_sem_arquivo = date(2026, 7, 13)
    resultado = executar_carga(banco, baixar=_baixar_fixture, de=sabado, ate=segunda_sem_arquivo)
    assert resultado.gravadas == 0
    assert resultado.falhas == 0
    assert resultado.sem_arquivo == 1  # só a segunda; fim de semana nem é consultado


@pytest.mark.integration
def test_falha_de_um_dia_vira_carta_dlq_e_nao_derruba_o_lote(banco: sa.Engine) -> None:
    def baixar_quebrando(dia: date) -> str | None:
        if dia == date(2026, 7, 15):
            raise RuntimeError("HTTP 500 da ANBIMA")
        return _baixar_fixture(dia)

    resultado = executar_carga(banco, baixar=baixar_quebrando, de=date(2026, 7, 15), ate=DIA)
    assert resultado.falhas == 1
    assert resultado.gravadas == 6  # o dia bom entrou mesmo com o dia ruim quebrado
    with Session(banco) as sessao:
        carta = sessao.execute(
            sa.text("SELECT referencia FROM dlq WHERE job = :j AND resolvido_em IS NULL"),
            {"j": JOB_DEBENTURES},
        ).scalar_one()
        assert carta == "2026-07-15"


# ---------------------------------------------------------------------------
# leitura (funções puras + endpoint)
# ---------------------------------------------------------------------------


def test_variacao_bps_ultimo_menos_primeiro() -> None:
    # spread DI+ indo de 1,60% para 1,75% = abertura de 15 bps
    assert variacao_bps([Decimal("1.60"), Decimal("1.68"), Decimal("1.75")]) == Decimal("15")
    assert variacao_bps([Decimal("7.0"), Decimal("7.1667")]) == Decimal("17")  # arredonda
    assert variacao_bps([Decimal("1.60")]) is None  # um ponto só não é variação


@pytest.mark.integration
def test_endpoint_debentures_series_e_derivadas(banco: sa.Engine) -> None:
    from api.app import criar_app
    from core.config import Settings

    agora = datetime(2026, 7, 17, 12, 0, tzinfo=UTC)
    with Session(banco) as sessao, sessao.begin():
        empresa = (
            sessao.execute(sa.select(Company).where(Company.nome_pregao.ilike("%PETRO%")))
            .scalars()
            .first()
        )
        assert empresa is not None
        codigo = empresa.codigo_cvm
        for dia, taxa, pu_par in (
            (date(2026, 7, 15), "7.0000", "94.1"),
            (DIA, "7.1779", "93.5648"),
        ):
            sessao.add(
                DebentureQuote(
                    company_id=empresa.id,
                    codigo="PETR26",
                    data=dia,
                    emissor="PETRÓLEO BRASILEIRO S/A - PETROBRAS (*) (**)",
                    vencimento=date(2029, 1, 15),
                    indice="IPCA + 4,2186%",
                    taxa_indicativa=Decimal(taxa),
                    pu=Decimal("1400.213138"),
                    percentual_pu_par=Decimal(pu_par),
                    criado_em=agora,
                )
            )
        # papel com taxa só num dia (sem variação) não contamina a ordenação
        sessao.add(
            DebentureQuote(
                company_id=empresa.id,
                codigo="PETR17",
                data=DIA,
                emissor="PETRÓLEO BRASILEIRO S/A - PETROBRAS",
                vencimento=date(2029, 9, 15),
                indice="IPCA + 3,6%",
                taxa_indicativa=Decimal("7.1667"),
                pu=Decimal("1339.780166"),
                percentual_pu_par=Decimal("90.4544"),
                criado_em=agora,
            )
        )

    cliente = TestClient(criar_app(banco, settings=Settings()))
    corpo = cliente.get(f"/api/empresas/{codigo}/debentures").json()
    assert len(corpo["series"]) == 2
    primeira = corpo["series"][0]  # maior variação absoluta vem primeiro
    assert primeira["codigo"] == "PETR26"
    assert primeira["familia"] == "IPCA+"
    assert primeira["vencimento"] == "2029-01-15"
    assert [p["taxa"] for p in primeira["pontos"]] == [7.0, 7.1779]
    assert primeira["taxa_atual"] == 7.1779
    assert primeira["variacao_bps"] == 18  # 7,1779 - 7,0000 = 17,79 bps
    assert primeira["percentual_pu_par"] == 93.5648
    segunda = corpo["series"][1]
    assert segunda["codigo"] == "PETR17"
    assert segunda["variacao_bps"] is None
    assert corpo["nota"]
