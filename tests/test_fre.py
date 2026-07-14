"""Ciclo 9.2 — diff FRE: migração, carga, extração, segmentação, casamento.

Fixtures 100% reais da Fase 0 (2026-07-14): PDFs 4.1 da Direcional 2021-2025
decodificados dos pacotes oficiais, amostra do CSV de metadados (latin-1) e
recortes de bytes reais dos DOIS contêineres (novo: XML plano com PDF base64;
antigo: .fre aninhado com AnexoDocumento, quadro 805 = seção 4.1).
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

FIXTURES = Path(__file__).parent / "fixtures"

# ---------------------------------------------------------------- migração


def _fre_doc(sessao: Session, id_doc: int, ano: int = 2025, versao: int = 3) -> int:
    from core.models import FreDoc

    doc = FreDoc(
        company_id=1,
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
    assert ("fre_doc_id", "secao", "ordem") in uniques["fre_fatores"]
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
