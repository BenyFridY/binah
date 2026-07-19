"""Etapa 4 — migração de financials e carga ITR/DFP idempotente no Postgres de teste.

ZIPs de teste são montados em memória a partir das fixtures reais (recortes dos
arquivos oficiais de 2025). O universo de teste tem Petrobras + Bradesco — a
Vivara (presente nas fixtures) fica fora do universo de propósito.
"""

import io
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

from ingestion.carga_financials import (
    JOB_CARGA_FINANCIALS,
    FonteFinancials,
    executar_carga,
)
from ingestion.financials import baixar_financials, extrair_pacote

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).parent / "fixtures"

DEMONSTRACOES_TESTE = ("BPA", "DRE", "DMPL")
RECEITA_2T_ISOLADO = Decimal("119128000000")
RECEITA_4T = Decimal("127371000000")


def _zip_bytes(arquivos: dict[str, bytes]) -> bytes:
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w") as saida:
        for nome, conteudo in arquivos.items():
            saida.writestr(nome, conteudo)
    return pacote.getvalue()


def _zip_itr(dre: bytes | None = None) -> bytes:
    return _zip_bytes(
        {
            "itr_cia_aberta_2025.csv": (FIXTURES / "itr_meta_2025_amostra.csv").read_bytes(),
            "itr_cia_aberta_DRE_con_2025.csv": dre
            if dre is not None
            else (FIXTURES / "itr_dre_con_2025_amostra.csv").read_bytes(),
            "itr_cia_aberta_BPA_con_2025.csv": (
                FIXTURES / "itr_bpa_con_2025_amostra.csv"
            ).read_bytes(),
            "itr_cia_aberta_DMPL_con_2025.csv": (
                FIXTURES / "itr_dmpl_con_2025_amostra.csv"
            ).read_bytes(),
        }
    )


def _zip_dfp() -> bytes:
    return _zip_bytes(
        {
            "dfp_cia_aberta_2025.csv": (FIXTURES / "dfp_meta_2025_amostra.csv").read_bytes(),
            "dfp_cia_aberta_DRE_con_2025.csv": (
                FIXTURES / "dfp_dre_con_2025_amostra.csv"
            ).read_bytes(),
            "dfp_cia_aberta_DRE_ind_2025.csv": (
                FIXTURES / "dfp_dre_ind_2025_amostra.csv"
            ).read_bytes(),
        }
    )


def _fontes(itr: bytes | None = None) -> list[FonteFinancials]:
    zip_itr = itr if itr is not None else _zip_itr()
    zip_dfp = _zip_dfp()
    return [
        FonteFinancials(
            "ITR", 2025, lambda: extrair_pacote(zip_itr, "ITR", 2025, DEMONSTRACOES_TESTE)
        ),
        FonteFinancials(
            "DFP", 2025, lambda: extrair_pacote(zip_dfp, "DFP", 2025, DEMONSTRACOES_TESTE)
        ),
    ]


def _financials_petro(banco: sa.Engine, **filtros: object) -> list[sa.Row[tuple]]:  # type: ignore[type-arg]
    clausulas = " AND ".join(f"f.{campo} = :{campo}" for campo in filtros)
    with banco.connect() as conn:
        return list(
            conn.execute(
                sa.text(
                    "SELECT f.* FROM financials f JOIN companies c ON c.id = f.company_id "
                    f"WHERE c.codigo_cvm = 9512 AND {clausulas}"
                ),
                filtros,
            ).all()
        )


def test_migracao_cria_financials_e_derived(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    assert {"financials", "financials_derived"} <= set(inspector.get_table_names())

    unicas = {tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("financials")}
    chave = next(cols for cols in unicas if "cd_conta" in cols)
    # `versao` na chave única garante por construção que reapresentações CONVIVEM
    # (nunca sobrescrever, §12.3); DMPL exige coluna_df; DRE exige dt_ini_exerc
    assert {"versao", "coluna_df", "dt_ini_exerc", "demonstracao", "consolidado"} <= set(chave)

    # dt_ini_exerc/coluna_df são NULL fora de fluxo/DMPL: sem NULLS NOT DISTINCT o
    # Postgres trataria cada NULL como único e a idempotência morreria silenciosamente
    with banco.connect() as conn:
        nnd = conn.execute(
            sa.text(
                "SELECT i.indnullsnotdistinct FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = 'uq_financials_company_id'"
            )
        ).scalar_one()
    assert nnd is True

    for tabela in ("financials", "financials_derived"):
        referidas = {fk["referred_table"] for fk in inspector.get_foreign_keys(tabela)}
        assert referidas == {"companies"}


def test_carga_financials_completa(banco: sa.Engine) -> None:
    resultado = executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    assert resultado.linhas > 0
    assert resultado.fontes_falhas == 0
    # ITR sem *_ind (3) + DFP sem BPA/DMPL (4): ausência contada, nunca explosão
    assert resultado.arquivos_ausentes == 7
    assert resultado.fora_do_universo > 0  # Vivara está nas fixtures e fora do universo

    # A linha do 2T isolado: só a v2 existe no arquivo de demonstração (achado real);
    # o dt_entrega tem que vir do metadado DA VERSÃO 2 (join por versão, não por data)
    linhas_2t = _financials_petro(
        banco, dt_refer=date(2025, 6, 30), cd_conta="3.01", dt_ini_exerc=date(2025, 4, 1)
    )
    assert len(linhas_2t) == 1
    linha_2t = linhas_2t[0]
    assert linha_2t.versao == 2
    assert Decimal(linha_2t.vl_conta) == RECEITA_2T_ISOLADO
    assert linha_2t.escala_aplicada is True
    assert linha_2t.dt_entrega == datetime(2025, 8, 7, 3, 0, tzinfo=UTC)  # meia-noite SP
    assert linha_2t.doc_type == "ITR"
    assert linha_2t.consolidado is True

    # Individual (§15.4: guardado, não usado nos sinais) e DMPL (coluna_df) também entram
    individuais = _financials_petro(banco, consolidado=False, cd_conta="3.01")
    assert len(individuais) == 1
    dmpl = _financials_petro(banco, demonstracao="DMPL", cd_conta="5.01")
    assert len(dmpl) >= 4
    assert all(linha.coluna_df for linha in dmpl)

    # BP é estoque: sem dt_ini_exerc
    bpa = _financials_petro(banco, demonstracao="BPA")
    assert bpa and all(linha.dt_ini_exerc is None for linha in bpa)

    with banco.connect() as conn:
        vivara = conn.execute(
            sa.text(
                "SELECT count(*) FROM financials f JOIN companies c ON c.id = f.company_id "
                "WHERE c.codigo_cvm = 24805"
            )
        ).scalar_one()
        execucao = conn.execute(
            sa.text("SELECT job, status, docs_processados FROM pipeline_runs")
        ).one()
    assert vivara == 0
    assert execucao.job == JOB_CARGA_FINANCIALS
    assert execucao.status == "sucesso"
    assert execucao.docs_processados == resultado.linhas


def test_carga_financials_idempotente(banco: sa.Engine) -> None:
    executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    with banco.connect() as conn:
        antes = conn.execute(sa.text("SELECT count(*) FROM financials")).scalar_one()
        derivadas_antes = conn.execute(
            sa.text("SELECT count(*) FROM financials_derived")
        ).scalar_one()

    executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    with banco.connect() as conn:
        depois = conn.execute(sa.text("SELECT count(*) FROM financials")).scalar_one()
        derivadas_depois = conn.execute(
            sa.text("SELECT count(*) FROM financials_derived")
        ).scalar_one()
    assert antes == depois > 0
    assert derivadas_antes == derivadas_depois > 0


def test_carga_preserva_entregas_ausentes_do_arquivo_regenerado(banco: sa.Engine) -> None:
    # Fenômeno real (visto no IPE na Etapa 2): a CVM regenera o arquivo anual e
    # entregas somem dele. O banco acumula: carga nova NUNCA apaga o que já foi visto.
    executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    antes = _financials_petro(banco, dt_refer=date(2025, 6, 30), demonstracao="DRE")
    assert antes

    dre_original = (FIXTURES / "itr_dre_con_2025_amostra.csv").read_bytes()
    sem_2t = b"\n".join(
        linha for linha in dre_original.split(b"\n") if linha.split(b";")[1:2] != [b"2025-06-30"]
    )
    executar_carga(banco, _fontes(itr=_zip_itr(dre=sem_2t)), DEMONSTRACOES_TESTE)

    depois = _financials_petro(banco, dt_refer=date(2025, 6, 30), demonstracao="DRE")
    assert len(depois) == len(antes)  # as linhas do 2T continuam intactas


def test_derivacao_4t_no_banco(banco: sa.Engine) -> None:
    executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    with banco.connect() as conn:
        receita = conn.execute(
            sa.text(
                "SELECT d.valor, d.versao_pipeline, d.metodo FROM financials_derived d "
                "JOIN companies c ON c.id = d.company_id "
                "WHERE c.codigo_cvm = 9512 AND d.periodo = '2025T4' AND d.metrica = 'receita'"
            )
        ).one()
        empresas = conn.execute(
            sa.text(
                "SELECT DISTINCT c.codigo_cvm FROM financials_derived d "
                "JOIN companies c ON c.id = d.company_id"
            )
        ).scalars()
    assert Decimal(receita.valor) == RECEITA_4T
    assert receita.metodo == "derivado_4t"
    assert receita.versao_pipeline
    assert set(empresas) == {9512, 906}  # Petrobras e Bradesco; Vivara fora do universo


def _zip_itr_2021_bradsaude() -> bytes:
    return _zip_bytes(
        {
            "itr_cia_aberta_2021.csv": (FIXTURES / "itr_meta_2021_bradsaude.csv").read_bytes(),
            "itr_cia_aberta_BPA_con_2021.csv": (
                FIXTURES / "itr_bpa_con_2021_bradsaude.csv"
            ).read_bytes(),
            "itr_cia_aberta_DRE_con_2021.csv": (
                FIXTURES / "itr_dre_con_2021_bradsaude.csv"
            ).read_bytes(),
        }
    )


def _inserir_bradsaude(banco: sa.Engine) -> None:
    """A Bradsaúde (SAUD3, IBrX) não está no universo-fixture de 2 empresas; entra
    aqui com os dados reais do cadastro para a carga aceitar as linhas dela."""
    with banco.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO companies (codigo_cvm, cnpj, nome_pregao, situacao) "
                "VALUES (20125, '58119199000151', 'BRADSAUDE', 'ATIVO')"
            )
        )


def _bradsaude_2t21(banco: sa.Engine, cd_conta: str, **filtros: object) -> sa.Row[tuple]:  # type: ignore[type-arg]
    clausulas = "".join(f" AND f.{campo} = :{campo}" for campo in filtros)
    with banco.connect() as conn:
        return conn.execute(
            sa.text(
                "SELECT f.* FROM financials f JOIN companies c ON c.id = f.company_id "
                "WHERE c.codigo_cvm = 20125 AND f.dt_refer = '2021-06-30' "
                f"AND f.cd_conta = :cd_conta{clausulas}"
            ),
            {"cd_conta": cd_conta, **filtros},
        ).one()


def test_carga_corrige_escala_unidade_mentirosa(banco: sa.Engine) -> None:
    # Caso real ÚNICO no corpus 2021-2026 (auditoria de 2026-07-08): a Bradsaúde
    # declarou ESCALA_MOEDA=UNIDADE no ITR 2T21, mas os valores estão em MILHARES
    # (ativo "R$ 2 mi" entre trimestres de R$ 2 bi). O metadado da CVM MENTE; a
    # detecção compara o ativo total com a mediana MIL da própria empresa.
    _inserir_bradsaude(banco)
    zip_2021 = _zip_itr_2021_bradsaude()
    fontes = [
        FonteFinancials("ITR", 2021, lambda: extrair_pacote(zip_2021, "ITR", 2021, ("BPA", "DRE")))
    ]
    resultado = executar_carga(banco, fontes, ("BPA", "DRE"))
    assert resultado.escalas_corrigidas == 1

    ativo = _bradsaude_2t21(banco, "1")
    assert Decimal(ativo.vl_conta) == Decimal("2020126000")  # 2.020.126 x1000
    assert ativo.escala_aplicada is True
    receita = _bradsaude_2t21(banco, "3.01", dt_ini_exerc=date(2021, 1, 1))
    assert Decimal(receita.vl_conta) == Decimal("906007000")
    # o LPA da entrega mentirosa JÁ estava em reais/ação — a correção o poupa
    lpa = _bradsaude_2t21(banco, "3.99.01.01", dt_ini_exerc=date(2021, 1, 1))
    assert Decimal(lpa.vl_conta) == Decimal("0.36897")
    assert lpa.escala_aplicada is False
    # os trimestres vizinhos (MIL verdadeiro) não são tocados
    with banco.connect() as conn:
        ativo_1t = conn.execute(
            sa.text(
                "SELECT f.vl_conta FROM financials f JOIN companies c ON c.id = f.company_id "
                "WHERE c.codigo_cvm = 20125 AND f.dt_refer = '2021-03-31' AND f.cd_conta = '1'"
            )
        ).scalar_one()
        erros = conn.execute(
            sa.text("SELECT erros FROM pipeline_runs ORDER BY id DESC LIMIT 1")
        ).scalar_one()
    assert Decimal(ativo_1t) == Decimal("2032142000")
    assert "20125" in str(erros.get("escala_unidade_corrigida"))  # anomalia visível

    # idempotência: re-run NÃO multiplica de novo (a entrega corrigida vira MIL comum)
    segunda = executar_carga(banco, fontes, ("BPA", "DRE"))
    assert segunda.escalas_corrigidas == 0
    assert Decimal(_bradsaude_2t21(banco, "1").vl_conta) == Decimal("2020126000")


def test_carga_corrige_lpa_legado(banco: sa.Engine) -> None:
    # O x1000 indevido no 3.99* viveu na carga de 2026-07-07 a 2026-07-08; linhas
    # gravadas nesse intervalo ficaram 1000x maiores. A carga corrige o legado
    # (idempotente por predicado: 3.99* nunca mais nasce com escala_aplicada).
    executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    with banco.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE financials SET vl_conta = vl_conta * 1000, escala_aplicada = true "
                "WHERE cd_conta LIKE '3.99%'"  # reproduz exatamente o estado do bug
            )
        )
    resultado = executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    assert resultado.lpa_corrigidas > 0

    lpa = _financials_petro(banco, cd_conta="3.99.01.01", doc_type="DFP", consolidado=True)
    assert len(lpa) == 1
    assert Decimal(lpa[0].vl_conta) == Decimal("8.54")  # LPA 2025 real da Petrobras
    assert lpa[0].escala_aplicada is False

    terceira = executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    assert terceira.lpa_corrigidas == 0  # nada para corrigir de novo


def test_carga_fonte_com_falha_vai_para_dlq_e_resolve(banco: sa.Engine) -> None:
    cliente_quebrado = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500)))

    def carregar_quebrado():  # type: ignore[no-untyped-def]
        return baixar_financials(
            cliente_quebrado, "ITR", 2025, DEMONSTRACOES_TESTE, espera=lambda _: None
        )

    fontes = [FonteFinancials("ITR", 2025, carregar_quebrado), _fontes()[1]]
    resultado = executar_carga(banco, fontes, DEMONSTRACOES_TESTE)
    assert resultado.fontes_falhas == 1
    assert resultado.linhas > 0  # a fonte DFP saudável carregou mesmo assim

    with banco.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT job, referencia, tentativas, resolvido_em, erro FROM dlq")
        ).one()
        erros = conn.execute(
            sa.text("SELECT erros FROM pipeline_runs ORDER BY id DESC LIMIT 1")
        ).scalar_one()
    assert carta.job == JOB_CARGA_FINANCIALS
    assert carta.referencia == "ITR:2025"
    assert carta.tentativas == 1
    assert carta.resolvido_em is None
    assert "500" in carta.erro
    assert "ITR:2025" in str(erros)

    # A mesma fonte volta saudável → a carta é resolvida (nada é deletado, §18)
    executar_carga(banco, _fontes(), DEMONSTRACOES_TESTE)
    with banco.connect() as conn:
        carta = conn.execute(sa.text("SELECT resolvido_em FROM dlq")).one()
    assert carta.resolvido_em is not None


def test_erro_de_parse_vira_carta_dlq_e_nao_derruba_o_job(banco: sa.Engine) -> None:
    # D4: erro de PARSE (coluna nova/faltando, VL_CONTA torto) não pode derrubar a
    # carga inteira — vira carta DLQ da fonte, as outras seguem. Antes, o try/except
    # só cobria o download; parse fora dele parava tudo sem carta.
    dre_ruim = b"COLUNA_INESPERADA;OUTRA\nx;y\n"
    fontes = [
        FonteFinancials(
            "ITR",
            2025,
            lambda: extrair_pacote(_zip_itr(dre=dre_ruim), "ITR", 2025, DEMONSTRACOES_TESTE),
        ),
        _fontes()[1],  # DFP saudável
    ]
    resultado = executar_carga(banco, fontes, DEMONSTRACOES_TESTE)
    assert resultado.fontes_falhas == 1
    assert resultado.linhas > 0  # a fonte DFP saudável carregou mesmo assim
    with banco.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT referencia FROM dlq WHERE job = :j AND resolvido_em IS NULL"),
            {"j": JOB_CARGA_FINANCIALS},
        ).scalar_one()
    assert carta == "ITR:2025"
