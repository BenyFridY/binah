"""Ciclo 9.2 — diff FRE: migração, carga, extração, segmentação, casamento.

Fixtures 100% reais da Fase 0 (2026-07-14): PDFs 4.1 da Direcional 2021-2025
decodificados dos pacotes oficiais, amostra do CSV de metadados (latin-1) e
recortes de bytes reais dos DOIS contêineres (novo: XML plano com PDF base64;
antigo: .fre aninhado com AnexoDocumento, quadro 805 = seção 4.1).
"""

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from signals.diff_fre import FatorEntrada

FIXTURES = Path(__file__).parent / "fixtures"

# ---------------------------------------------------------------- migração


def _fre_doc(
    sessao: Session, id_doc: int, ano: int = 2025, versao: int = 3, company_id: int = 1
) -> int:
    from core.models import FreDoc

    doc = FreDoc(
        company_id=company_id,
        dt_refer=date(ano, 12, 31),
        versao=versao,
        id_doc=id_doc,
        dt_receb=datetime(ano, 6, 1, 3, 0, tzinfo=UTC),
        link_download=f"https://www.rad.cvm.gov.br/ENETCONSULTA/frmDownloadDocumento.aspx"
        f"?CodigoInstituicao=1&NumeroSequencialDocumento={id_doc}",
        status="descoberto",
        criado_em=datetime.now(tz=UTC),
    )
    sessao.add(doc)
    sessao.flush()
    return doc.id


@pytest.mark.integration
def test_migracao_cria_tabelas_fre(banco: sa.Engine) -> None:
    """As 4 tabelas do diff FRE: fre_docs (contêiner próprio — o ID_DOC do FRE
    é outro contador ENET e não pode contaminar documents.protocolo_enet),
    fre_fatores (fatores de TODAS as versões persistem), fre_par_diff (o
    casamento é entidade persistida) e fre_fator_casamentos."""
    inspector = sa.inspect(banco)
    colunas = {
        t: {c["name"] for c in inspector.get_columns(t)} for t in inspector.get_table_names()
    }

    assert {
        "company_id",
        "dt_refer",
        "versao",
        "id_doc",
        "dt_receb",
        "link_download",
        "raw_path",
        "sha256",
        "status",
        "criado_em",
    } <= colunas["fre_docs"]

    assert {
        "fre_doc_id",
        "secao",
        "bucket",
        "categoria",
        "titulo",
        "corpo",
        "hash",
        "hash_mascarado",
        "ordem",
        "offset_inicio",
        "offset_fim",
        "parser_versao",
        "criado_em",
    } <= colunas["fre_fatores"]

    assert {
        "company_id",
        "ano_a",
        "ano_b",
        "fre_doc_a_id",
        "fre_doc_b_id",
        "versao_a",
        "versao_b",
        "parser_versao",
        "matcher_versao",
        "status",
        "motivo_quarentena",
        "contadores",
        "vigente",
        "superseded_em",
        "versao_pipeline",
        "criado_em",
    } <= colunas["fre_par_diff"]

    assert {
        "par_id",
        "fator_a_id",
        "fator_b_id",
        "status",
        "metodo",
        "score",
        "delta_ordem",
        "mudanca_categoria",
        "classificacao",
        "justificativa",
        "hunks",
        "llm_prompt_versao",
        "vigente",
        "superseded_em",
        "criado_em",
    } <= colunas["fre_fator_casamentos"]

    uniques = {
        t: [tuple(u["column_names"]) for u in inspector.get_unique_constraints(t)]
        for t in ("fre_docs", "fre_fatores", "fre_par_diff")
    }
    assert ("id_doc",) in uniques["fre_docs"]
    assert ("fre_doc_id", "secao", "parser_versao", "ordem") in uniques["fre_fatores"]
    assert ("company_id", "ano_a", "ano_b", "versao_pipeline") in uniques["fre_par_diff"]


@pytest.mark.integration
def test_red_flag_aceita_origem_fre_e_exige_exatamente_uma(banco: sa.Engine) -> None:
    """red_flags ganha a TERCEIRA origem (fre_doc_origem_id); o CHECK vira
    exatamente-uma-de-três — zero origem e duas origens são barradas."""
    from core.models import RedFlag

    def _flag(**kwargs: object) -> RedFlag:
        base: dict[str, object] = {
            "company_id": 1,
            "tipo": "mudanca_fator_risco",
            "severidade": "media",
            "trecho": "fator novo sobre riscos cibernéticos",
            "referencia": "2024->2025:abcd1234",
            "ativa": True,
            "periodo_abertura": "2025",
            "vigente": True,
            "versao_pipeline": "fre-diff-v1/claude-sonnet-5",
            "criado_em": datetime.now(tz=UTC),
        }
        base.update(kwargs)
        return RedFlag(**base)

    with Session(banco) as sessao, sessao.begin():
        fre_id = _fre_doc(sessao, id_doc=151529)
        sessao.add(_flag(fre_doc_origem_id=fre_id))

    # zero origens -> barrado
    with (
        pytest.raises(sa.exc.IntegrityError, match="uma_origem"),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        sessao.add(_flag(referencia="outra"))

    # DUAS origens -> barrado
    with (
        pytest.raises(sa.exc.IntegrityError, match="uma_origem"),
        Session(banco) as sessao,
        sessao.begin(),
    ):
        fre_id = _fre_doc(sessao, id_doc=150095)
        sessao.add(_flag(fre_doc_origem_id=fre_id, transcript_origem_id=1, referencia="dupla"))


@pytest.mark.integration
def test_casamento_enum_fechado_e_uma_ponta(banco: sa.Engine) -> None:
    """Status do casamento é enum fechado (7 valores) nas DUAS camadas e o
    CHECK exige ao menos uma ponta (fator_a OU fator_b)."""
    from core.models import FreFator, FreFatorCasamento, FreParDiff

    with Session(banco) as sessao, sessao.begin():
        doc_a = _fre_doc(sessao, id_doc=146908, ano=2024, versao=6)
        doc_b = _fre_doc(sessao, id_doc=151529, ano=2025, versao=3)
        fator = FreFator(
            fre_doc_id=doc_b,
            secao="4.1",
            bucket="fator",
            categoria="a) Emissor",
            titulo="Risco novo de teste",
            corpo="Corpo do risco novo.",
            hash="h1",
            hash_mascarado="hm1",
            ordem=1,
            offset_inicio=0,
            offset_fim=20,
            parser_versao="pymupdf4llm/1.28",
            criado_em=datetime.now(tz=UTC),
        )
        sessao.add(fator)
        sessao.flush()
        par = FreParDiff(
            company_id=1,
            ano_a=2024,
            ano_b=2025,
            fre_doc_a_id=doc_a,
            fre_doc_b_id=doc_b,
            versao_a=6,
            versao_b=3,
            parser_versao="pymupdf4llm/1.28",
            matcher_versao="fre-match-v1",
            status="ok",
            vigente=True,
            versao_pipeline="fre-diff-v1/claude-sonnet-5",
            criado_em=datetime.now(tz=UTC),
        )
        sessao.add(par)
        sessao.flush()
        par_id, fator_id = par.id, fator.id
        sessao.add(
            FreFatorCasamento(
                par_id=par_id,
                fator_a_id=None,
                fator_b_id=fator_id,
                status="novo",
                mudanca_categoria=False,
                vigente=True,
                criado_em=datetime.now(tz=UTC),
            )
        )

    # status fora do vocabulário -> barrado no banco (SQL cru pula o ORM)
    with pytest.raises(sa.exc.IntegrityError), banco.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO fre_fator_casamentos (par_id, fator_b_id, status,"
                " mudanca_categoria, vigente, criado_em) VALUES"
                " (:par, :fator, 'status_inventado', false, true, now())"
            ),
            {"par": par_id, "fator": fator_id},
        )

    # nenhuma ponta -> barrado
    with pytest.raises(sa.exc.IntegrityError, match="uma_ponta"), banco.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO fre_fator_casamentos (par_id, status,"
                " mudanca_categoria, vigente, criado_em) VALUES"
                " (:par, 'novo', false, true, now())"
            ),
            {"par": par_id},
        )


# ------------------------------------------------------- carga e download


def test_parse_csv_fre_real() -> None:
    """CSV oficial (latin-1, ';'): colunas point-in-time + ID_DOC coerente com
    o link; as 3 versões reais da Direcional 2025 aparecem."""
    from datetime import date as date_

    from ingestion.carga_fre import parse_fre_meta

    linhas, invalidas = parse_fre_meta((FIXTURES / "fre_cia_aberta_2025_amostra.csv").read_bytes())
    assert len(linhas) == 73
    assert invalidas == 0  # a amostra real está limpa

    dire = sorted((x for x in linhas if x.codigo_cvm == 21350), key=lambda x: x.versao)
    # 6 reapresentações REAIS do FRE 2025 da Direcional — a última versão é a v6
    assert len(dire) == 6
    assert [(x.versao, x.id_doc) for x in dire[:3]] == [
        (1, 149125),
        (2, 150095),
        (3, 151529),
    ]
    assert dire[0].denominacao == "DIRECIONAL ENGENHARIA S.A."
    assert dire[0].dt_refer == date_(2025, 12, 31)
    assert all(str(x.id_doc) in x.link for x in linhas)


def test_parse_fre_meta_conta_linha_invalida_sem_abortar_o_universo() -> None:
    # ingest-fre-2: espelha o VLMO/D3. Uma VERSAO não-numérica é CONTADA e pulada
    # — uma linha suja não pode abortar a carga do universo inteiro nem travar a
    # fase de download.
    from ingestion.carga_fre import parse_fre_meta
    from ingestion.ipe import ENCODING_CVM

    bruto = (FIXTURES / "fre_cia_aberta_2025_amostra.csv").read_bytes()
    texto = bruto.decode(ENCODING_CVM).splitlines()
    idx_versao = texto[0].split(";").index("VERSAO")
    campos = texto[1].split(";")
    campos[idx_versao] = "NAO_E_NUMERO"  # corrompe só a VERSAO de uma cópia
    sujo = ("\n".join([*texto, ";".join(campos)]) + "\n").encode(ENCODING_CVM)

    linhas, invalidas = parse_fre_meta(sujo)
    assert invalidas == 1
    assert len(linhas) == 73  # as 73 boas entram; a corrompida é só contada


@pytest.mark.integration
def test_carga_fre_upsert_idempotente_e_preserva_progresso(banco: sa.Engine) -> None:
    """Re-carga não duplica (chave id_doc) e NUNCA desfaz progresso do
    pipeline (status/raw_path intocados no upsert) — padrão da Etapa 2."""
    from core.models import Company, FreDoc
    from ingestion.carga_fre import carregar_fre_docs, parse_fre_meta

    with Session(banco) as sessao, sessao.begin():
        sessao.add(
            Company(codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO")
        )

    linhas, _invalidas = parse_fre_meta((FIXTURES / "fre_cia_aberta_2025_amostra.csv").read_bytes())
    novos, fora = carregar_fre_docs(banco, linhas)
    assert novos == 6  # só a Direcional está no universo do banco de teste
    assert fora == 67

    with Session(banco) as sessao, sessao.begin():
        doc = sessao.query(FreDoc).filter_by(id_doc=151529).one()
        doc.status = "baixado"
        doc.raw_path = "fre/2025/151529.zip"

    carregar_fre_docs(banco, linhas)  # re-carga
    with Session(banco) as sessao:
        assert sessao.query(FreDoc).count() == 6
        doc = sessao.query(FreDoc).filter_by(id_doc=151529).one()
        assert doc.status == "baixado"
        assert doc.raw_path == "fre/2025/151529.zip"


@pytest.mark.integration
def test_download_fre_por_magic_bytes_e_dlq(banco: sa.Engine, tmp_path: Path) -> None:
    """content-type MENTE: ZIP identificado por bytes PK; página de erro HTTP
    200 do rad vira falha + carta; re-run só pega pendentes."""
    import httpx

    from core.models import Company, DeadLetter, FreDoc
    from ingestion.carga_fre import JOB_CARGA_FRE, baixar_pacotes_fre, chave_fre
    from ingestion.download_pdfs import cliente_rad

    assert chave_fre(2025, 151529) == "fre/2025/151529.zip"

    from ingestion.carga_fre import url_segura_rad

    assert url_segura_rad(
        "http://www.rad.cvm.gov.br/ENETCONSULTA/frmDownloadDocumento.aspx?x=1"
    ).startswith("https://www.rad.cvm.gov.br/")

    zip_real = (FIXTURES / "fre_pacote_antigo_recorte_real_021350_2021.zip").read_bytes()
    erro_real = (FIXTURES / "rad_erro_protocolo_inexistente.html").read_bytes()

    with Session(banco) as sessao, sessao.begin():
        direcional = Company(
            codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO"
        )
        sessao.add(direcional)
        sessao.flush()
        _fre_doc(sessao, id_doc=151529, ano=2025, versao=3, company_id=direcional.id)
        _fre_doc(sessao, id_doc=140000, ano=2024, versao=1, company_id=direcional.id)

    def servidor(req: httpx.Request) -> httpx.Response:
        if "151529" in str(req.url):
            return httpx.Response(200, content=zip_real, headers={"content-type": "text/html"})
        return httpx.Response(200, content=erro_real)

    with cliente_rad(transport=httpx.MockTransport(servidor)) as cliente:
        resultado = baixar_pacotes_fre(
            banco, cliente, raiz=tmp_path, codigos_cvm=(21350,), espera=lambda _s: None
        )
    assert resultado.baixados == 1
    assert resultado.falhas == 1

    with Session(banco) as sessao:
        ok = sessao.query(FreDoc).filter_by(id_doc=151529).one()
        assert ok.status == "baixado"
        assert ok.raw_path == "fre/2025/151529.zip"
        assert ok.sha256 is not None
        assert (tmp_path / "fre/2025/151529.zip").read_bytes() == zip_real
        falho = sessao.query(FreDoc).filter_by(id_doc=140000).one()
        assert falho.status == "falha"
        carta = sessao.query(DeadLetter).filter_by(job=JOB_CARGA_FRE, referencia="140000").one()
        assert carta.resolvido_em is None

    # re-run: nada pendente (o falho tem carta aberta e fica p/ --reprocessar)
    with cliente_rad(transport=httpx.MockTransport(servidor)) as cliente:
        resultado = baixar_pacotes_fre(
            banco, cliente, raiz=tmp_path, codigos_cvm=(21350,), espera=lambda _s: None
        )
    assert resultado.baixados == 0
    assert resultado.falhas == 0


# ------------------------------------------ extração, limpeza e segmentação


def _pacote_novo_em_memoria() -> bytes:
    """Empacota o recorte REAL do XML novo num ZIP (conteúdo real, zip nosso)."""
    import io
    import zipfile

    xml = (FIXTURES / "fre_xml_novo_recorte_real_021350_2025v3.xml").read_bytes()
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("021350FRE31-12-2025v3.xml", xml)
    return pacote.getvalue()


def test_extrai_pdf_da_secao_41_dos_dois_conteineres() -> None:
    """Era NOVA (2023+: XML plano, tag DescricaoFatoresRisco) e era ANTIGA
    (2021-22: .fre aninhado, quadro 805): as duas devolvem o PDF da 4.1, com
    o invariante de conteúdo ancorado (^4.1 — '14.1' não passa)."""
    from parsing.parse_fre import SecaoNaoEncontrada, extrair_pdf_secao_41

    pdf_novo = extrair_pdf_secao_41(_pacote_novo_em_memoria())
    assert pdf_novo[:5] == b"%PDF-"
    assert pdf_novo == (FIXTURES / "fre_41_direcional_2025v3.pdf").read_bytes()

    pdf_antigo = extrair_pdf_secao_41(
        (FIXTURES / "fre_pacote_antigo_recorte_real_021350_2021.zip").read_bytes()
    )
    assert pdf_antigo[:5] == b"%PDF-"
    assert pdf_antigo == (FIXTURES / "fre_41_direcional_2021.pdf").read_bytes()

    # pacote sem a seção -> falha explícita, nunca silêncio
    import io
    import zipfile

    vazio = io.BytesIO()
    with zipfile.ZipFile(vazio, "w") as z:
        z.writestr("021350FRE31-12-2025v9.xml", b"<XmlFormularioReferencia/>")
    with pytest.raises(SecaoNaoEncontrada):
        extrair_pdf_secao_41(vazio.getvalue())


def test_segmenta_fatores_do_pdf_real() -> None:
    """O 4.1 real da Direcional 2025: preâmbulo em bucket próprio, categorias
    do Anexo 24, dezenas de fatores com título-frase e corpo; offsets apontam
    para o markdown limpo; duas passadas = mesmo resultado (determinístico)."""
    from parsing.parse_fre import parsear_secao_41

    pdf = (FIXTURES / "fre_41_direcional_2025v3.pdf").read_bytes()
    resultado = parsear_secao_41(pdf)
    fatores = [f for f in resultado.fatores if f.bucket == "fator"]
    preambulo = [f for f in resultado.fatores if f.bucket == "preambulo"]

    assert len(preambulo) >= 1
    assert 40 <= len(fatores) <= 90
    categorias = {f.categoria for f in fatores}
    assert all(c and c[0].isalpha() and c[1] == ")" for c in categorias)
    assert any(c is not None and c.startswith("a)") for c in categorias)
    assert all(f.titulo and len(f.titulo) >= 25 for f in fatores)
    assert all(len(f.corpo) >= 40 for f in fatores)
    # offsets apontam p/ o markdown limpo
    f0 = fatores[0]
    assert resultado.markdown[f0.offset_inicio : f0.offset_fim] == f0.corpo
    # determinismo
    de_novo = parsear_secao_41(pdf)
    assert [f.hash for f in de_novo.fatores] == [f.hash for f in resultado.fatores]

    # PDF que NÃO é uma seção 4.1 (FR real da Petrobras) -> quarentena explícita
    from parsing.parse_fre import SegmentacaoForaDosInvariantes

    fr = (FIXTURES / "fr_petrobras_1470713.pdf").read_bytes()
    with pytest.raises(SegmentacaoForaDosInvariantes):
        parsear_secao_41(fr)


def test_limpeza_remove_lixo_de_pagina_hash_estavel_entre_anos() -> None:
    """Teste de aceitação da revisão adversarial, com a régua do dado real:
    entre 2024→2025 a paginação/rodapés mudam inteiros — sem a limpeza o hash
    de TODO fator mudaria; com ela, a maioria dos fatores não-alterados casa
    por hash EXATO (medido: 48/64). Bônus registrado: 2023 v1 x v10 (mesmo ano)
    tem REESCRITA REAL da 4.1 — reapresentação intra-ano é sinal futuro."""
    from parsing.parse_fre import parsear_secao_41

    a = parsear_secao_41((FIXTURES / "fre_41_direcional_2024.pdf").read_bytes())
    b = parsear_secao_41((FIXTURES / "fre_41_direcional_2025v3.pdf").read_bytes())
    fatores_a = {f.hash for f in a.fatores if f.bucket == "fator"}
    fatores_b = [f for f in b.fatores if f.bucket == "fator"]
    iguais = sum(1 for f in fatores_b if f.hash in fatores_a)
    assert iguais / len(fatores_b) >= 0.6, (
        f"só {iguais}/{len(fatores_b)} fatores com hash igual entre 2024 e 2025 - "
        "a limpeza de lixo de página está incompleta"
    )

    # formas de RODAPÉ (a prosa legítima cita "neste Formulário de Referência")
    lixo = ("PÁGINA:", "Versão : ", "Formulário de Referência - 20")
    for resultado in (a, b):
        for f in resultado.fatores:
            assert not any(padrao in f.corpo for padrao in lixo), f.corpo[:200]

    # mesmo ano, v1 x v10: títulos casam em massa, mas o CONTEÚDO foi revisto
    # de verdade (frases novas) — fato real registrado, não defeito de limpeza
    v1 = parsear_secao_41((FIXTURES / "fre_41_direcional_2023v1.pdf").read_bytes())
    v10 = parsear_secao_41((FIXTURES / "fre_41_direcional_2023.pdf").read_bytes())

    def chave(f: object) -> str:
        return " ".join((getattr(f, "titulo", None) or "").casefold().split())

    titulos_v1 = {chave(f) for f in v1.fatores if f.bucket == "fator"}
    casados = sum(1 for f in v10.fatores if f.bucket == "fator" and chave(f) in titulos_v1)
    assert casados >= 40


@pytest.mark.integration
def test_job_parse_fre_idempotente_e_quarentena(banco: sa.Engine, tmp_path: Path) -> None:
    """Job: fre_doc baixado -> fatores gravados + status parseado; re-run não
    duplica; pacote sem seção 4.1 vira carta na DLQ (quarentena explícita)."""
    import shutil

    from core.models import Company, DeadLetter, FreDoc, FreFator
    from parsing.parse_fre import JOB_PARSE_FRE, executar_parse_fre

    (tmp_path / "fre/2021").mkdir(parents=True)
    shutil.copy(
        FIXTURES / "fre_pacote_antigo_recorte_real_021350_2021.zip",
        tmp_path / "fre/2021/114519.zip",
    )
    (tmp_path / "fre/2025").mkdir(parents=True)
    (tmp_path / "fre/2025/159999.zip").write_bytes(b"PKlixo")

    with Session(banco) as sessao, sessao.begin():
        direcional = Company(
            codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO"
        )
        sessao.add(direcional)
        sessao.flush()
        bom = _fre_doc(sessao, id_doc=114519, ano=2021, versao=6, company_id=direcional.id)
        ruim = _fre_doc(sessao, id_doc=159999, ano=2025, versao=1, company_id=direcional.id)
        sessao.execute(
            sa.update(FreDoc)
            .where(FreDoc.id == bom)
            .values(status="baixado", raw_path="fre/2021/114519.zip")
        )
        sessao.execute(
            sa.update(FreDoc)
            .where(FreDoc.id == ruim)
            .values(status="baixado", raw_path="fre/2025/159999.zip")
        )

    resultado = executar_parse_fre(banco, raiz=tmp_path)
    assert resultado.parseados == 1
    assert resultado.falhas == 1

    with Session(banco) as sessao:
        assert sessao.query(FreDoc).filter_by(id_doc=114519).one().status == "parseado"
        n_fatores = sessao.query(FreFator).count()
        assert n_fatores >= 40
        carta = sessao.query(DeadLetter).filter_by(job=JOB_PARSE_FRE, referencia="159999").one()
        assert carta.resolvido_em is None

    # idempotente: re-run não re-parseia nem duplica (o falho tem carta aberta)
    resultado = executar_parse_fre(banco, raiz=tmp_path)
    assert resultado.parseados == 0
    with Session(banco) as sessao:
        assert sessao.query(FreFator).count() == n_fatores


@pytest.mark.integration
def test_bump_de_segmentador_reprocessa_o_doc(
    banco: sa.Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ALTA-1 (ingest-fre-1): o gate de reprocesso tem de reagir a um bump de
    VERSAO_SEGMENTADOR, não só ao bump da lib. Um doc já parseado na segmentação
    antiga volta a pendente quando a versão do segmentador sobe — e as duas
    versões de fatores convivem no banco (nada é deletado, §18). Hoje o gate usa
    só o prefixo da lib (LIKE) e o bump vira no-op silencioso (parseados=0)."""
    import shutil

    from core.models import Company, FreDoc, FreFator
    from parsing.parse_fre import executar_parse_fre
    from parsing.pdf import versao_parser

    (tmp_path / "fre/2021").mkdir(parents=True)
    shutil.copy(
        FIXTURES / "fre_pacote_antigo_recorte_real_021350_2021.zip",
        tmp_path / "fre/2021/114519.zip",
    )
    with Session(banco) as sessao, sessao.begin():
        direcional = Company(
            codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO"
        )
        sessao.add(direcional)
        sessao.flush()
        doc = _fre_doc(sessao, id_doc=114519, ano=2021, versao=6, company_id=direcional.id)
        sessao.execute(
            sa.update(FreDoc)
            .where(FreDoc.id == doc)
            .values(status="baixado", raw_path="fre/2021/114519.zip")
        )

    versao_v1 = f"{versao_parser('pymupdf4llm')}+fre-seg-v1"
    versao_v2 = f"{versao_parser('pymupdf4llm')}+fre-seg-v2"

    # 1ª passada: parseia na segmentação corrente (v1)
    assert executar_parse_fre(banco, raiz=tmp_path).parseados == 1
    with Session(banco) as sessao:
        n_v1 = sessao.query(FreFator).filter_by(parser_versao=versao_v1).count()
        assert n_v1 >= 40

    # bump do segmentador: o MESMO doc precisa voltar a pendente e ser reparseado
    monkeypatch.setattr("parsing.parse_fre.VERSAO_SEGMENTADOR", "fre-seg-v2")
    assert executar_parse_fre(banco, raiz=tmp_path).parseados == 1

    with Session(banco) as sessao:
        n_v2 = sessao.query(FreFator).filter_by(parser_versao=versao_v2).count()
        assert n_v2 >= 40  # nova segmentação gravada
        # nada deletado: a v1 continua no banco (convivência de versões, §18)
        assert sessao.query(FreFator).filter_by(parser_versao=versao_v1).count() == n_v1

    # re-run na v2 é idempotente
    assert executar_parse_fre(banco, raiz=tmp_path).parseados == 0


# ------------------------------------------------------ casamento (matcher)


def _fator_entrada(
    titulo: str,
    corpo: str,
    ordem: int,
    categoria: str = "a) Emissor",
    id_: int | None = None,
) -> FatorEntrada:
    from parsing.parse_fre import hash_do_corpo, hash_mascarado_do_corpo

    return FatorEntrada(
        id=id_,
        categoria=categoria,
        titulo=titulo,
        corpo=corpo,
        hash=hash_do_corpo(corpo),
        hash_mascarado=hash_mascarado_do_corpo(corpo),
        ordem=ordem,
    )


def test_casamento_por_titulo_e_corpo_com_margem() -> None:
    """Camadas do matcher: título idêntico decide por hash; título reescrito
    casa pelo CORPO (identidade do fator) com atribuição global e margem."""
    from signals.diff_fre import casar_fatores

    corpo_a = (
        "A Companhia depende da disponibilidade de financiamento bancário para "
        "capital de giro e aquisição de terrenos. A escassez de crédito pode "
        "elevar custos e reduzir lançamentos futuros da Companhia."
    )
    lado_a = [
        _fator_entrada("Dependemos de financiamento para nossas operações.", corpo_a, 0),
        _fator_entrada(
            "O custo dos terrenos interfere na sustentabilidade dos resultados.",
            "Um aumento no custo dos terrenos poderá afetar negativamente a nossa "
            "capacidade de manter o ciclo operacional e as margens da Companhia.",
            1,
        ),
    ]
    lado_b = [
        # título REESCRITO, corpo quase igual (uma vírgula) -> casa pelo corpo
        _fator_entrada(
            "A disponibilidade de financiamento é essencial às nossas operações.",
            corpo_a.replace("elevar custos e", "elevar custos, e"),
            0,
        ),
        # título idêntico, corpo idêntico -> inalterado
        _fator_entrada(
            "O custo dos terrenos interfere na sustentabilidade dos resultados.",
            "Um aumento no custo dos terrenos poderá afetar negativamente a nossa "
            "capacidade de manter o ciclo operacional e as margens da Companhia.",
            1,
        ),
    ]
    casamentos = casar_fatores(lado_a, lado_b)
    por_status = {c.status: c for c in casamentos}
    assert set(por_status) == {"inalterado", "alterado"}
    assert por_status["alterado"].metodo == "corpo"
    assert por_status["alterado"].score is not None
    assert por_status["inalterado"].metodo == "titulo"


def test_degrau_numerico_e_diff_de_sentencas() -> None:
    """Troca de número/data = alterado_numerico (nunca vai ao LLM); sentença
    ADICIONADA = alterado com hunks dos DOIS lados."""
    from signals.diff_fre import casar_fatores

    titulo = "Estamos expostos a riscos de crédito no repasse bancário."
    corpo_2024 = (
        "Em 31 de dezembro de 2024, a exposição era de R$ 1,2 bilhão. "
        "A inadimplência histórica é de 2,5% da carteira."
    )
    corpo_2025_numerico = (
        "Em 31 de dezembro de 2025, a exposição era de R$ 1,4 bilhão. "
        "A inadimplência histórica é de 2,8% da carteira."
    )
    casamentos = casar_fatores(
        [_fator_entrada(titulo, corpo_2024, 0)],
        [_fator_entrada(titulo, corpo_2025_numerico, 0)],
    )
    (unico,) = casamentos
    assert unico.status == "alterado_numerico"

    corpo_2025_textual = (
        corpo_2025_numerico + " Fomos citados em investigação sobre práticas de repasse."
    )
    casamentos = casar_fatores(
        [_fator_entrada(titulo, corpo_2024, 0)],
        [_fator_entrada(titulo, corpo_2025_textual, 0)],
    )
    (unico,) = casamentos
    assert unico.status == "alterado"
    assert unico.hunks is not None
    assert any("investigação" in s for s in unico.hunks["adicionadas"])


def test_fusao_divisao_por_contencao() -> None:
    """Fusão 2→1 e divisão 1→2 NÃO viram novo/removido (red flag falsa)."""
    from signals.diff_fre import casar_fatores

    parte_1 = (
        "Nossas apólices de seguro podem ser insuficientes para cobrir perdas "
        "substanciais decorrentes de sinistros em nossos empreendimentos."
    )
    parte_2 = (
        "A contratação de resseguro pode se tornar mais cara em cenários de "
        "catástrofes climáticas, elevando os custos operacionais da Companhia."
    )
    fundido = parte_1 + " " + parte_2

    # 2 fatores de 2024 viram 1 em 2025 (fusão)
    casamentos = casar_fatores(
        [
            _fator_entrada("Seguros podem ser insuficientes.", parte_1, 0),
            _fator_entrada("Resseguro pode encarecer com o clima.", parte_2, 1),
        ],
        [_fator_entrada("Seguros e resseguros podem nos custar caro.", fundido, 0)],
    )
    statuses = sorted(c.status for c in casamentos)
    assert "removido" not in statuses
    assert statuses.count("fundido") >= 1

    # 1 fator de 2024 vira 2 em 2025 (divisão)
    casamentos = casar_fatores(
        [_fator_entrada("Seguros e resseguros podem nos custar caro.", fundido, 0)],
        [
            _fator_entrada("Seguros podem ser insuficientes.", parte_1, 0),
            _fator_entrada("Resseguro pode encarecer com o clima.", parte_2, 1),
        ],
    )
    statuses = sorted(c.status for c in casamentos)
    assert "novo" not in statuses
    assert statuses.count("dividido") >= 1


def test_casamento_do_par_real_2024_2025() -> None:
    """O par real da Direcional: a maioria casa como inalterado/numérico, sem
    explosão de novo/removido (o que sobra é mudança de verdade p/ o LLM)."""
    from parsing.parse_fre import parsear_secao_41
    from signals.diff_fre import casar_fatores, fatores_de_parse

    a = parsear_secao_41((FIXTURES / "fre_41_direcional_2024.pdf").read_bytes())
    b = parsear_secao_41((FIXTURES / "fre_41_direcional_2025v3.pdf").read_bytes())
    casamentos = casar_fatores(fatores_de_parse(a), fatores_de_parse(b))

    contagem: dict[str, int] = {}
    for c in casamentos:
        contagem[c.status] = contagem.get(c.status, 0) + 1
    assert contagem.get("inalterado", 0) >= 45
    assert contagem.get("novo", 0) + contagem.get("removido", 0) <= 10
    total_b = sum(1 for c in casamentos if c.fator_b is not None and c.status != "fundido")
    assert total_b == 64  # todo fator de 2025 aparece exatamente uma vez


# corpos reais-realistas p/ a camada 3 (contenção): 'juros' é curto e seus
# trigramas de português comum ficam 0,81 contidos no omnibus 'macro' (probado);
# 'fornecedores' é o controle (0,42, nunca absorvido).
_CORPO_MACRO = (
    "A Companhia esta sujeita a condicoes macroeconomicas adversas no Brasil e no "
    "mundo, incluindo inflacao, variacao das taxas de juros, cambio, desemprego, "
    "retracao do consumo, instabilidade politica e alteracoes na politica fiscal e "
    "monetaria que podem afetar de forma relevante os resultados operacionais."
)
_CORPO_JUROS = (
    "Variacoes nas taxas de juros podem elevar o custo da divida e afetar os "
    "resultados financeiros da Companhia no Brasil."
)
_CORPO_FORNECEDORES = (
    "A Companhia depende de um numero limitado de fornecedores de materiais de "
    "construcao e a interrupcao desse fornecimento pode atrasar obras."
)


def test_contencao_nao_engole_remocao_real_contra_fator_inalterado() -> None:
    """ALTA-2 (sig-fre-1): um fator REMOVIDO cujos trigramas estão contidos num
    omnibus que NÃO mudou (casou 'inalterado') não pode virar 'fundido' — isso
    engoliria a red flag de fator removido (§13.1: fator removido = red flag)."""
    from signals.diff_fre import casar_fatores

    lado_a = [
        _fator_entrada("Risco macroeconomico do Brasil e do mundo.", _CORPO_MACRO, 0),
        _fator_entrada("Risco de variacao das taxas de juros.", _CORPO_JUROS, 1),
        _fator_entrada("Risco de dependencia de fornecedores.", _CORPO_FORNECEDORES, 2),
    ]
    lado_b = [  # 'juros' foi REMOVIDO; macro e fornecedores byte-idênticos
        _fator_entrada("Risco macroeconomico do Brasil e do mundo.", _CORPO_MACRO, 0),
        _fator_entrada("Risco de dependencia de fornecedores.", _CORPO_FORNECEDORES, 1),
    ]
    casamentos = casar_fatores(lado_a, lado_b)
    juros = next(c for c in casamentos if c.fator_a is not None and "juros" in c.fator_a.titulo)
    assert juros.status == "removido"  # hoje: "fundido" -> macro
    assert not any(c.status == "fundido" for c in casamentos)


def test_contencao_nao_engole_introducao_real_contra_fator_inalterado() -> None:
    """ALTA-2 (sig-fre-1), simétrico: um fator NOVO curto contido num omnibus
    inalterado não pode virar 'dividido' — engoliria a red flag de fator novo."""
    from signals.diff_fre import casar_fatores

    lado_a = [
        _fator_entrada("Risco macroeconomico do Brasil e do mundo.", _CORPO_MACRO, 0),
        _fator_entrada("Risco de dependencia de fornecedores.", _CORPO_FORNECEDORES, 1),
    ]
    lado_b = [  # 'juros' é NOVO; macro e fornecedores byte-idênticos
        _fator_entrada("Risco macroeconomico do Brasil e do mundo.", _CORPO_MACRO, 0),
        _fator_entrada("Risco de dependencia de fornecedores.", _CORPO_FORNECEDORES, 1),
        _fator_entrada("Risco de variacao das taxas de juros.", _CORPO_JUROS, 2),
    ]
    casamentos = casar_fatores(lado_a, lado_b)
    juros = next(c for c in casamentos if c.fator_b is not None and "juros" in c.fator_b.titulo)
    assert juros.status == "novo"  # hoje: "dividido" <- macro
    assert not any(c.status == "dividido" for c in casamentos)


def test_empate_exato_de_corpo_abstem_em_vez_de_casar_arbitrario() -> None:
    """sig-fre-2: quando um fator empata o MESMO score de corpo com dois
    candidatos (a margem não distingue), a camada 2 ABSTÉM — casar um lado
    arbitrário é pior que não casar (a guarda tinha ramo de empate morto que
    descartava as ocorrências iguais e nunca abstinha)."""
    from signals.diff_fre import casar_fatores

    corpo = (
        "A Companhia enfrenta risco de credito relevante em sua carteira de "
        "recebiveis que pode elevar a inadimplencia e reduzir o resultado financeiro."
    )
    a1 = _fator_entrada("Risco de credito da carteira A", corpo, 0)
    b1 = _fator_entrada("Risco financeiro do balanco B", corpo, 0)
    b2 = _fator_entrada("Risco operacional das obras C", corpo, 1)
    casamentos = casar_fatores([a1], [b1, b2])
    assert not any(c.metodo == "corpo" for c in casamentos)  # empate → abstém na camada 2


# ------------------------------------ job do diff + classificação + flags


def _gravar_fatores(
    sessao: Session, fre_doc_id: int, fatores: list[FatorEntrada], parser_versao: str
) -> None:
    from core.models import FreFator

    for f in fatores:
        sessao.add(
            FreFator(
                fre_doc_id=fre_doc_id,
                secao="4.1",
                bucket="fator",
                categoria=f.categoria,
                titulo=f.titulo,
                corpo=f.corpo,
                hash=f.hash,
                hash_mascarado=f.hash_mascarado,
                ordem=f.ordem,
                offset_inicio=0,
                offset_fim=len(f.corpo),
                parser_versao=parser_versao,
                criado_em=datetime.now(tz=UTC),
            )
        )


@pytest.mark.integration
def test_job_diff_fre_classifica_e_abre_flags_por_regra(banco: sa.Engine) -> None:
    """O job casa o par, chama o LLM SÓ no alterado-textual (com cache por
    hashes — recompute não re-paga), abre red flag POR REGRA para novo e
    removido e por materialidade para alterado; tudo idempotente."""
    from decimal import Decimal

    from core.models import (
        Company,
        FreDoc,
        FreFator,
        FreFatorCasamento,
        FreParDiff,
        PipelineRun,
        RedFlag,
    )
    from extraction.schemas import ClassificacaoMudancaFator
    from parsing.parse_fre import VERSAO_SEGMENTADOR
    from parsing.pdf import versao_parser
    from signals.computar_diff_fre import executar_diff_fre, versao_pipeline_diff

    parser_versao = f"{versao_parser('pymupdf4llm')}+{VERSAO_SEGMENTADOR}"
    corpo_igual = (
        "A Companhia está sujeita a riscos regulatórios do setor de construção "
        "civil que podem alterar as condições dos programas habitacionais."
    )
    corpo_num_a = "Em 2024, a carteira era de R$ 1,2 bilhão com inadimplência de 2,5%."
    corpo_num_b = "Em 2025, a carteira era de R$ 1,4 bilhão com inadimplência de 2,8%."
    corpo_alt_a = (
        "Nossos sistemas de tecnologia podem sofrer indisponibilidade. "
        "Mantemos planos de contingência para os sistemas críticos."
    )
    corpo_alt_b = (
        "Nossos sistemas de tecnologia podem sofrer indisponibilidade. "
        "Mantemos planos de contingência para os sistemas críticos. "
        "Fomos alvo de ataque cibernético que comprometeu dados de clientes."
    )
    corpo_removido = (
        "A saída do Reino Unido da União Europeia pode afetar nossas captações "
        "externas e o custo de instrumentos de dívida no mercado internacional."
    )
    corpo_novo = (
        "Mudanças climáticas podem elevar o custo de seguros e atrasar obras "
        "em regiões litorâneas onde a Companhia mantém empreendimentos."
    )

    lado_a = [
        _fator_entrada("Risco regulatório do setor.", corpo_igual, 0),
        _fator_entrada("Risco de crédito da carteira.", corpo_num_a, 1),
        _fator_entrada("Risco de tecnologia e sistemas.", corpo_alt_a, 2),
        _fator_entrada("Risco de Brexit nas captações.", corpo_removido, 3),
    ]
    lado_b = [
        _fator_entrada("Risco regulatório do setor.", corpo_igual, 0),
        _fator_entrada("Risco de crédito da carteira.", corpo_num_b, 1),
        _fator_entrada("Risco de tecnologia e sistemas.", corpo_alt_b, 2),
        _fator_entrada("Risco climático nas obras.", corpo_novo, 3),
    ]

    with Session(banco) as sessao, sessao.begin():
        direcional = Company(
            codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO"
        )
        sessao.add(direcional)
        sessao.flush()
        doc_a = _fre_doc(sessao, id_doc=146908, ano=2024, versao=6, company_id=direcional.id)
        doc_b = _fre_doc(sessao, id_doc=151529, ano=2025, versao=3, company_id=direcional.id)
        sessao.execute(
            sa.update(FreDoc).where(FreDoc.id.in_([doc_a, doc_b])).values(status="parseado")
        )
        _gravar_fatores(sessao, doc_a, lado_a, parser_versao)
        _gravar_fatores(sessao, doc_b, lado_b, parser_versao)

    chamadas: list[str] = []

    from signals.computar_diff_fre import RespostaClassificacaoComUso

    def fabrica(chave: str, prompt: str) -> Callable[[], RespostaClassificacaoComUso]:
        def chamada() -> RespostaClassificacaoComUso:
            chamadas.append(chave)
            return RespostaClassificacaoComUso(
                resposta=ClassificacaoMudancaFator(
                    classificacao="material",
                    justificativa=(
                        "Ataque cibernético com dados de clientes é evento novo relevante."
                    ),
                ),
                tokens_entrada=800,
                tokens_saida=90,
            )

        return chamada

    resultado = executar_diff_fre(banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica)
    assert resultado.pares == 1
    assert resultado.casamentos == 5
    assert resultado.chamadas_llm == 1
    assert len(chamadas) == 1  # SÓ o alterado-textual vai ao LLM

    versao = versao_pipeline_diff("claude-sonnet-5")
    with Session(banco) as sessao:
        par = sessao.query(FreParDiff).one()
        assert (par.ano_a, par.ano_b, par.status, par.vigente) == (2024, 2025, "ok", True)
        assert par.versao_pipeline == versao
        por_status: dict[str, int] = {}
        for c in sessao.query(FreFatorCasamento).all():
            por_status[c.status] = por_status.get(c.status, 0) + 1
        assert por_status == {
            "inalterado": 1,
            "alterado_numerico": 1,
            "alterado": 1,
            "novo": 1,
            "removido": 1,
        }
        alterado = sessao.query(FreFatorCasamento).filter_by(status="alterado").one()
        assert alterado.classificacao == "material"
        assert alterado.llm_prompt_versao is not None
        assert alterado.hunks is not None

        flags = sessao.query(RedFlag).filter_by(tipo="mudanca_fator_risco").all()
        assert len(flags) == 3  # novo + removido (por REGRA) + alterado material
        assert all(f.fre_doc_origem_id is not None for f in flags)
        assert all(f.trecho for f in flags)
        assert all(f.referencia.startswith("2024->2025:") for f in flags)

        run = (
            sessao.query(PipelineRun)
            .filter_by(job="diff_fre", status="sucesso")
            .order_by(PipelineRun.id.desc())
            .first()
        )
        assert run is not None
        assert run.custo_llm is not None
        assert run.custo_llm > Decimal(0)

    # re-run: par vigente com as MESMAS versões -> nada a fazer, LLM não re-paga
    resultado = executar_diff_fre(banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica)
    assert resultado.pares == 0
    assert len(chamadas) == 1

    # chega a v7 de 2025 (mesmos fatores): o par re-executa pela chave de
    # versões, e o CACHE por (hash_a, hash_b, prompt) evita nova chamada LLM
    with Session(banco) as sessao, sessao.begin():
        company_id = sessao.query(Company).filter_by(codigo_cvm=21350).one().id
        doc_b7 = _fre_doc(sessao, id_doc=158000, ano=2025, versao=7, company_id=company_id)
        sessao.execute(sa.update(FreDoc).where(FreDoc.id == doc_b7).values(status="parseado"))
        _gravar_fatores(sessao, doc_b7, lado_b, parser_versao)
    resultado = executar_diff_fre(banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica)
    assert resultado.pares == 1
    assert len(chamadas) == 1  # cache: a mesma mudança não é re-classificada
    with Session(banco) as sessao:
        par = sessao.query(FreParDiff).filter_by(vigente=True).one()
        assert par.versao_b == 7
        assert sessao.query(FreFator).count() == 12  # nada foi deletado


@pytest.mark.integration
def test_job_diff_fre_quarentena_sem_flags(banco: sa.Engine) -> None:
    """Par com um lado sem fatores (quarentena de segmentação a montante) NÃO
    gera casamentos nem flags — nunca red flag fantasma."""
    from core.models import Company, FreDoc, RedFlag
    from parsing.parse_fre import VERSAO_SEGMENTADOR
    from parsing.pdf import versao_parser
    from signals.computar_diff_fre import executar_diff_fre

    parser_versao = f"{versao_parser('pymupdf4llm')}+{VERSAO_SEGMENTADOR}"
    with Session(banco) as sessao, sessao.begin():
        direcional = Company(
            codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO"
        )
        sessao.add(direcional)
        sessao.flush()
        doc_a = _fre_doc(sessao, id_doc=200001, ano=2024, versao=1, company_id=direcional.id)
        doc_b = _fre_doc(sessao, id_doc=200002, ano=2025, versao=1, company_id=direcional.id)
        sessao.execute(
            sa.update(FreDoc).where(FreDoc.id.in_([doc_a, doc_b])).values(status="parseado")
        )
        _gravar_fatores(
            sessao,
            doc_a,
            [
                _fator_entrada(
                    f"Título de fator de risco número {i} bem longo.", f"Corpo {i} " * 20, i
                )
                for i in range(10)
            ],
            parser_versao,
        )
        # doc_b com 3 fatores: desbalanceio de 70% -> quarentena do par
        # (sub-segmentação de um lado geraria dezenas de 'removidos' falsos —
        # caso real GMAT 2025: 31 fatores vs 65 em 2024)
        _gravar_fatores(
            sessao,
            doc_b,
            [
                _fator_entrada(
                    f"Título de fator de risco número {i} bem longo.", f"Corpo {i} " * 20, i
                )
                for i in range(3)
            ],
            parser_versao,
        )

    from signals.computar_diff_fre import RespostaClassificacaoComUso

    def fabrica(chave: str, prompt: str) -> Callable[[], RespostaClassificacaoComUso]:
        raise AssertionError("LLM não deve ser chamado em quarentena")

    resultado = executar_diff_fre(banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica)
    assert resultado.pares == 1
    assert resultado.quarentenas == 1
    with Session(banco) as sessao:
        assert sessao.query(RedFlag).count() == 0


@pytest.mark.integration
def test_diff_ignora_fatores_de_segmentador_antigo(banco: sa.Engine) -> None:
    """ALTA-1 (ingest-fre-1, a jusante): o seletor de fatores do diff tem de ler
    SÓ a versão corrente (lib+segmentador), não o prefixo da lib. Fatores de uma
    segmentação aposentada não podem alimentar o diff — senão o job compara
    contra a segmentação buggada que o operador acabou de trocar. Hoje o LIKE de
    prefixo lê a versão antiga e classifica o par como 'ok'."""
    from core.models import Company, FreDoc, RedFlag
    from parsing.pdf import versao_parser
    from signals.computar_diff_fre import RespostaClassificacaoComUso, executar_diff_fre

    versao_antiga = f"{versao_parser('pymupdf4llm')}+fre-seg-vANTIGO"
    with Session(banco) as sessao, sessao.begin():
        direcional = Company(
            codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO"
        )
        sessao.add(direcional)
        sessao.flush()
        doc_a = _fre_doc(sessao, id_doc=300001, ano=2024, versao=1, company_id=direcional.id)
        doc_b = _fre_doc(sessao, id_doc=300002, ano=2025, versao=1, company_id=direcional.id)
        sessao.execute(
            sa.update(FreDoc).where(FreDoc.id.in_([doc_a, doc_b])).values(status="parseado")
        )
        fatores = [
            _fator_entrada(f"Título de fator de risco número {i} bem longo.", f"Corpo {i} " * 20, i)
            for i in range(10)
        ]
        _gravar_fatores(sessao, doc_a, fatores, versao_antiga)
        _gravar_fatores(sessao, doc_b, fatores, versao_antiga)

    def fabrica(chave: str, prompt: str) -> Callable[[], RespostaClassificacaoComUso]:
        raise AssertionError("LLM não deve ser chamado sobre segmentação aposentada")

    resultado = executar_diff_fre(banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica)
    assert resultado.pares == 1
    assert resultado.quarentenas == 1  # sem fatores na versão corrente -> quarentena
    assert resultado.casamentos == 0
    with Session(banco) as sessao:
        assert sessao.query(RedFlag).count() == 0


@pytest.mark.integration
def test_par_em_dlq_nao_repaga_llm_ate_reprocessar(banco: sa.Engine) -> None:
    """ALTA-3 (gap-2-1): um par cuja classificação falha vira carta na DLQ e NÃO
    é reexecutado no run seguinte — senão o LLM é re-pago a cada rodada (§18,
    disciplina que o parse_fre já tem). Só --reprocessar-falhas força a
    retentativa; o sucesso resolve a carta."""
    from core.models import Company, DeadLetter, FreDoc
    from extraction.schemas import ClassificacaoMudancaFator
    from parsing.parse_fre import VERSAO_SEGMENTADOR
    from parsing.pdf import versao_parser
    from signals.computar_diff_fre import (
        JOB_DIFF_FRE,
        RespostaClassificacaoComUso,
        executar_diff_fre,
    )

    parser_versao = f"{versao_parser('pymupdf4llm')}+{VERSAO_SEGMENTADOR}"
    corpo_a = (
        "Nossos sistemas de tecnologia podem sofrer indisponibilidade. "
        "Mantemos planos de contingencia para os sistemas criticos."
    )
    corpo_b = (
        "Nossos sistemas de tecnologia podem sofrer indisponibilidade. "
        "Mantemos planos de contingencia para os sistemas criticos. "
        "Fomos alvo de ataque cibernetico que comprometeu dados de clientes."
    )
    lado_a = [_fator_entrada("Risco de tecnologia e sistemas.", corpo_a, 0)]
    lado_b = [_fator_entrada("Risco de tecnologia e sistemas.", corpo_b, 0)]

    with Session(banco) as sessao, sessao.begin():
        emp = Company(codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO")
        sessao.add(emp)
        sessao.flush()
        doc_a = _fre_doc(sessao, id_doc=146908, ano=2024, versao=1, company_id=emp.id)
        doc_b = _fre_doc(sessao, id_doc=151529, ano=2025, versao=1, company_id=emp.id)
        sessao.execute(
            sa.update(FreDoc).where(FreDoc.id.in_([doc_a, doc_b])).values(status="parseado")
        )
        _gravar_fatores(sessao, doc_a, lado_a, parser_versao)
        _gravar_fatores(sessao, doc_b, lado_b, parser_versao)

    chamadas: list[str] = []
    modo = {"falhar": True}

    def fabrica(chave: str, prompt: str) -> Callable[[], RespostaClassificacaoComUso]:
        def chamada() -> RespostaClassificacaoComUso:
            chamadas.append(chave)
            if modo["falhar"]:
                raise RuntimeError("classificacao truncada / JSON invalido (simulado)")
            return RespostaClassificacaoComUso(
                resposta=ClassificacaoMudancaFator(classificacao="material", justificativa="ok"),
                tokens_entrada=800,
                tokens_saida=90,
            )

        return chamada

    # run 1: classificação falha -> carta na DLQ; 2 tentativas (§14 retry 1x)
    executar_diff_fre(banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica)
    assert len(chamadas) == 2
    with Session(banco) as sessao:
        carta = sessao.query(DeadLetter).filter_by(job=JOB_DIFF_FRE).one()
        assert carta.resolvido_em is None

    # run 2: SEM reprocessar -> par gateado pela carta, LLM NÃO é re-pago
    executar_diff_fre(banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica)
    assert len(chamadas) == 2  # hoje FALHA: re-paga e vira 4

    # run 3: raiz corrigida + --reprocessar-falhas -> retenta e resolve a carta
    modo["falhar"] = False
    resultado = executar_diff_fre(
        banco, modelo="claude-sonnet-5", fabrica_chamador=fabrica, reprocessar_falhas=True
    )
    assert len(chamadas) == 3
    assert resultado.pares == 1
    with Session(banco) as sessao:
        carta = sessao.query(DeadLetter).filter_by(job=JOB_DIFF_FRE).one()
        assert carta.resolvido_em is not None


# --------------------------------------------------------------- eval gates


def test_eval_fre_gates_deterministicos() -> None:
    """Os 3 gates do eval (§7.1) rodam verdes na suíte — segmentação exata,
    matcher sintético 100% e pinos dos 2 pares reais anotados."""
    from evals.fre_diff import gate_matcher_sintetico, gate_pares_reais, gate_segmentacao

    assert gate_segmentacao()
    assert gate_matcher_sintetico()
    assert gate_pares_reais()


@pytest.mark.integration
def test_download_apenas_ultimas_versoes(banco: sa.Engine, tmp_path: Path) -> None:
    """--apenas-ultimas: só a última versão de cada (empresa, ano) baixa."""
    import httpx

    from core.models import Company, FreDoc
    from ingestion.carga_fre import baixar_pacotes_fre
    from ingestion.download_pdfs import cliente_rad

    zip_real = (FIXTURES / "fre_pacote_antigo_recorte_real_021350_2021.zip").read_bytes()
    with Session(banco) as sessao, sessao.begin():
        direcional = Company(
            codigo_cvm=21350, cnpj="0" * 14, nome_pregao="DIRECIONAL", situacao="ATIVO"
        )
        sessao.add(direcional)
        sessao.flush()
        _fre_doc(sessao, id_doc=300001, ano=2024, versao=1, company_id=direcional.id)
        _fre_doc(sessao, id_doc=300002, ano=2024, versao=2, company_id=direcional.id)

    servidor = httpx.MockTransport(lambda _req: httpx.Response(200, content=zip_real))
    with cliente_rad(transport=servidor) as cliente:
        resultado = baixar_pacotes_fre(
            banco,
            cliente,
            raiz=tmp_path,
            codigos_cvm=(21350,),
            apenas_ultimas=True,
            espera=lambda _s: None,
        )
    assert resultado.baixados == 1
    with Session(banco) as sessao:
        assert sessao.query(FreDoc).filter_by(id_doc=300002).one().status == "baixado"
        assert sessao.query(FreDoc).filter_by(id_doc=300001).one().status == "descoberto"
