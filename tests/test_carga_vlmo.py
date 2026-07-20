"""P2.1 pós-§17 — carga do VLMO (CVM 44): negociações de administradores.

Fixtures REAIS (recorte latin1 dos 2 CSVs de 2026: Petrobras + Banco Bradesco
no universo; Bradesco Leasing e Eletrobras FORA — a exclusão contada usa CNPJ
real). Armadilhas do dado validadas na amostra: tipo "Venda" além de "Venda à
vista", saldo NEGATIVO (-3000 em opção), linhas de saldo sem data/preço,
protocolo confiável só no numProtocolo do link (lição do IPE §15.11).
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import InsiderMove

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).parent / "fixtures"
CON = (FIXTURES / "vlmo_cia_aberta_con_2026_amostra.csv").read_bytes()
IND = (FIXTURES / "vlmo_cia_aberta_2026_amostra.csv").read_bytes()
CNPJ_PETROBRAS = "33000167000101"


def test_parse_consolidado_real_latin1_decimais_e_vazios() -> None:
    from ingestion.carga_vlmo import parse_consolidado

    linhas, invalidas = parse_consolidado(CON)
    assert len(linhas) == 132
    assert invalidas == 0  # a amostra real está limpa

    venda = next(
        linha
        for linha in linhas
        if linha.cnpj == CNPJ_PETROBRAS
        and linha.tipo_movimentacao == "Venda"
        and linha.caracteristica == "PETRN303"
    )
    assert venda.data_referencia == date(2026, 1, 1) and venda.versao == 1
    assert venda.tipo_cargo == "Conselho de Administração ou Vinculado"  # latin1 ok
    assert venda.tipo_ativo == "Opção de Venda"
    assert venda.intermediario == "Itaú"
    assert venda.data_movimentacao == date(2026, 1, 5)
    assert venda.quantidade == Decimal("1000")
    assert venda.preco_unitario == Decimal("0.26398")
    assert venda.volume == Decimal("263.98")

    saldo = next(
        linha
        for linha in linhas
        if linha.cnpj == CNPJ_PETROBRAS and linha.tipo_movimentacao == "Saldo Inicial"
    )
    assert saldo.data_movimentacao is None
    assert saldo.preco_unitario is None and saldo.volume is None

    # posição vendida em opção: quantidade NEGATIVA existe no dado real
    assert any(linha.quantidade < 0 for linha in linhas)


def test_parse_consolidado_conta_linha_invalida_sem_abortar_o_ano() -> None:
    # D3: a CVM tem sujeira real por linha. Uma Quantidade não-numérica é CONTADA
    # e pulada — as boas seguem, o ano não morre por causa de uma linha.
    from ingestion.carga_vlmo import parse_consolidado
    from ingestion.ipe import ENCODING_CVM

    texto = CON.decode(ENCODING_CVM).splitlines()
    idx_qtd = texto[0].split(";").index("Quantidade")
    campos = texto[1].split(";")
    campos[idx_qtd] = "NAO_E_NUMERO"  # corrompe só a Quantidade de uma cópia
    con_sujo = ("\n".join([*texto, ";".join(campos)]) + "\n").encode(ENCODING_CVM)

    linhas, invalidas = parse_consolidado(con_sujo)
    assert invalidas == 1
    assert len(linhas) == 132  # as 132 boas entram; a corrompida é só contada


def test_parse_individual_real_junta_entrega_e_protocolo_do_link() -> None:
    from ingestion.carga_vlmo import parse_individual

    entregas, invalidas = parse_individual(IND)
    assert invalidas == 0  # a amostra real está limpa
    entrega = entregas[(CNPJ_PETROBRAS, date(2026, 1, 1), 1)]
    assert entrega.data_entrega == date(2026, 2, 10)
    assert entrega.protocolo_enet == 1476150  # numProtocolo do link, nunca Protocolo_Entrega


def test_parse_individual_conta_linha_invalida_sem_abortar_o_ano() -> None:
    # ingest-mkt-3: espelha o consolidado (D3). Uma Data_Entrega não-parseável é
    # CONTADA e pulada — as boas seguem, o ano não morre por uma linha suja.
    from ingestion.carga_vlmo import parse_individual
    from ingestion.ipe import ENCODING_CVM

    texto = IND.decode(ENCODING_CVM).splitlines()
    idx_de = texto[0].split(";").index("Data_Entrega")
    campos = texto[1].split(";")
    campos[idx_de] = "NAO_E_DATA"  # corrompe só a Data_Entrega de uma cópia
    ind_sujo = ("\n".join([*texto, ";".join(campos)]) + "\n").encode(ENCODING_CVM)

    entregas, invalidas = parse_individual(ind_sujo)
    assert invalidas == 1
    # a linha original limpa continua presente (a corrompida foi só contada)
    assert (CNPJ_PETROBRAS, date(2026, 1, 1), 1) in entregas


def test_carga_grava_universo_conta_fora_e_e_idempotente(banco: sa.Engine) -> None:
    from ingestion.carga_vlmo import executar_carga_vlmo

    def baixar(ano: int) -> tuple[bytes, bytes]:
        assert ano == 2026
        return CON, IND

    resultado = executar_carga_vlmo(banco, anos=[2026], baixar=baixar)
    # universo de teste = Petrobras + Bradesco (banco); Leasing/Eletrobras ficam fora.
    # 119, não 120: o arquivo REAL da CVM traz 1 par de linhas byte a byte
    # idênticas (venda Bradesco 11/02 via Ágora) — mesmo fenômeno do IPE;
    # sem chave de linha, linha idêntica = mesma linha (dedupe por conteúdo).
    assert resultado.gravadas == 119
    assert resultado.fora_do_universo == 12  # 8 Leasing + 4 Eletrobras

    with Session(banco) as sessao:
        total = sessao.execute(sa.select(sa.func.count()).select_from(InsiderMove)).scalar_one()
        assert total == 119
        venda = sessao.execute(
            sa.select(InsiderMove).where(
                InsiderMove.tipo_movimentacao == "Venda",
                InsiderMove.caracteristica == "PETRN303",
            )
        ).scalar_one()
        assert venda.company_id is not None
        assert venda.data_entrega == date(2026, 2, 10)  # juntada do arquivo individual
        assert venda.protocolo_enet == 1476150

    de_novo = executar_carga_vlmo(banco, anos=[2026], baixar=baixar)
    assert de_novo.gravadas == 0  # nada novo — idempotente por conteúdo
    with Session(banco) as sessao:
        assert (
            sessao.execute(sa.select(sa.func.count()).select_from(InsiderMove)).scalar_one() == 119
        )


def test_reapresentacao_convive_versoes_no_banco(banco: sa.Engine) -> None:
    """Como financials (§12.3): a CVM regenera o arquivo só com a última versão;
    o BANCO acumula — v1 carregada ontem convive com v2 carregada hoje."""
    from datetime import UTC, datetime

    from core.models import Company

    with Session(banco) as sessao, sessao.begin():
        company = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
        assert company is not None
        for versao in (1, 2):
            sessao.add(
                InsiderMove(
                    company_id=company.id,
                    data_referencia=date(2026, 3, 1),
                    versao=versao,
                    tipo_cargo="Diretor ou Vinculado",
                    tipo_movimentacao="Venda à vista",
                    tipo_operacao="Débito",
                    tipo_ativo="Ações",
                    caracteristica="ON",
                    quantidade=Decimal(1000 * versao),
                    hash_linha=f"hash-v{versao}",
                    criado_em=datetime.now(tz=UTC),
                )
            )
    with Session(banco) as sessao:
        versoes = (
            sessao.execute(
                sa.select(InsiderMove.versao).where(InsiderMove.data_referencia == date(2026, 3, 1))
            )
            .scalars()
            .all()
        )
        assert sorted(versoes) == [1, 2]  # nada é deletado; a LEITURA escolhe a última
