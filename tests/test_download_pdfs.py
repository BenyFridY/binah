"""Etapa 3 — download dos PDFs do rad: sniffing, retry, chave e job idempotente.

Fixtures reais capturadas do rad em 2026-07-07:
- `fr_petrobras_1470713.pdf`: o FR real da amostra de 2026, baixado do Link_Download
  (o rad devolve content-type text/html MENTINDO — o conteúdo é %PDF; sniffing por
  magic bytes, nunca por header);
- `rad_erro_protocolo_inexistente.html`: para numProtocolo inexistente o rad devolve
  **200 com página HTML de erro**, não 404 — tratar como sucesso salvaria lixo.
"""

import hashlib
from datetime import date
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

from core.config import CATEGORIAS_IPE_PADRAO
from ingestion.carga_ipe import executar_carga
from ingestion.download_pdfs import (
    JOB_DOWNLOAD_PDFS,
    PaginaDeErroRad,
    baixar_documento,
    chave_bruta,
    classificar_conteudo,
    cliente_rad,
    executar_download,
)
from ingestion.ipe import LinhaIpe

FIXTURES = Path(__file__).parent / "fixtures"
PDF_REAL = (FIXTURES / "fr_petrobras_1470713.pdf").read_bytes()
ERRO_REAL = (FIXTURES / "rad_erro_protocolo_inexistente.html").read_bytes()
CSV_REAL = (FIXTURES / "ipe_cia_aberta_2026_amostra.csv").read_bytes()

FR_PETROBRAS = 1470713
SHA256_FR = "42a1b567cbe7c46e5a88fdab2c7d83116fe4fcd666d0cd41026e269c84129e62"


def _nao_esperar(_: float) -> None:
    return None


# ---------------------------------------------------------------- unit


def test_chave_bruta() -> None:
    # Mesma chave que valerá no bucket (decisão 2026-07-07: disco local agora, nuvem depois)
    assert chave_bruta(date(2026, 1, 28), FR_PETROBRAS, "pdf") == "ipe/2026/1470713.pdf"
    assert chave_bruta(date(2023, 3, 29), 1079828, "bin") == "ipe/2023/1079828.bin"


def test_classificar_conteudo_com_bytes_reais() -> None:
    assert classificar_conteudo(PDF_REAL) == "pdf"
    # a página de erro real começa com \r\n\r\n<!DOCTYPE — o sniff ignora espaço em branco
    assert classificar_conteudo(ERRO_REAL) == "html"
    assert classificar_conteudo(CSV_REAL) == "outro"


def test_baixar_documento_pdf_real() -> None:
    agentes: list[str] = []

    def servidor(pedido: httpx.Request) -> httpx.Response:
        agentes.append(pedido.headers["user-agent"])
        # o rad mente no content-type: text/html servindo PDF (capturado real)
        return httpx.Response(200, content=PDF_REAL, headers={"content-type": "text/html"})

    with cliente_rad(transport=httpx.MockTransport(servidor)) as cliente:
        conteudo, tipo = baixar_documento(cliente, "https://www.rad.cvm.gov.br/x", _nao_esperar)
    assert conteudo == PDF_REAL
    assert tipo == "pdf"
    assert hashlib.sha256(conteudo).hexdigest() == SHA256_FR
    assert "Mozilla/5.0" in agentes[0]  # o rad reseta conexão de cliente sem UA de navegador


def test_baixar_documento_retry_em_5xx() -> None:
    tentativas = 0

    def instavel(pedido: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        if tentativas < 3:
            return httpx.Response(503)
        return httpx.Response(200, content=PDF_REAL)

    esperas: list[float] = []
    with cliente_rad(transport=httpx.MockTransport(instavel)) as cliente:
        conteudo, _ = baixar_documento(cliente, "https://www.rad.cvm.gov.br/x", esperas.append)
    assert conteudo == PDF_REAL
    assert esperas == [1.0, 2.0]  # mesmo backoff exponencial da Etapa 2


def test_baixar_documento_pagina_de_erro_html() -> None:
    # 200 + HTML de erro (bytes reais): nunca tratar como sucesso silencioso
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=ERRO_REAL))
    with cliente_rad(transport=transport) as cliente, pytest.raises(PaginaDeErroRad):
        baixar_documento(cliente, "https://www.rad.cvm.gov.br/x", _nao_esperar)


# ---------------------------------------------------------------- integração


@pytest.fixture
def banco_com_documentos(banco: sa.Engine, amostras_ipe: list[LinhaIpe]) -> sa.Engine:
    """Banco migrado com os 14 documentos reais das amostras em status 'descoberto'."""
    executar_carga(banco, lambda: amostras_ipe, CATEGORIAS_IPE_PADRAO)
    return banco


def _servidor_pdf(urls: list[str]) -> httpx.MockTransport:
    def responder(pedido: httpx.Request) -> httpx.Response:
        urls.append(str(pedido.url))
        return httpx.Response(200, content=PDF_REAL, headers={"content-type": "text/html"})

    return httpx.MockTransport(responder)


def _documento(engine: sa.Engine, protocolo_enet: int) -> sa.Row[tuple[str | None, str | None, str]]:
    with engine.connect() as conn:
        return conn.execute(
            sa.text("SELECT raw_path, sha256, status FROM documents WHERE protocolo_enet = :e"),
            {"e": protocolo_enet},
        ).one()


@pytest.mark.integration
def test_migracao_cria_dlq(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    assert "dlq" in inspector.get_table_names()
    colunas = {c["name"] for c in inspector.get_columns("dlq")}
    assert {"job", "referencia", "erro", "tentativas", "criado_em", "resolvido_em"} <= colunas
    unicas = {tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("dlq")}
    assert ("job", "referencia") in unicas  # falha recorrente acumula tentativas, não duplica


@pytest.mark.integration
def test_download_job_baixa_e_atualiza_documents(
    banco_com_documentos: sa.Engine, tmp_path: Path
) -> None:
    urls: list[str] = []
    with cliente_rad(transport=_servidor_pdf(urls)) as cliente:
        resultado = executar_download(
            banco_com_documentos, cliente, tmp_path, espera=_nao_esperar
        )
    assert resultado.baixados == 14
    assert resultado.falhas == 0

    arquivo = tmp_path / "ipe" / "2026" / "1470713.pdf"
    assert arquivo.read_bytes() == PDF_REAL
    doc = _documento(banco_com_documentos, FR_PETROBRAS)
    assert doc.raw_path == "ipe/2026/1470713.pdf"
    assert doc.sha256 == SHA256_FR == hashlib.sha256(arquivo.read_bytes()).hexdigest()
    assert doc.status == "baixado"

    with banco_com_documentos.connect() as conn:
        run = conn.execute(
            sa.text(
                "SELECT job, status, docs_processados, erros FROM pipeline_runs "
                "ORDER BY id DESC LIMIT 1"
            )
        ).one()
    assert run.job == JOB_DOWNLOAD_PDFS
    assert run.status == "sucesso"
    assert run.docs_processados == 14
    assert run.erros is None


@pytest.mark.integration
def test_download_job_idempotente(banco_com_documentos: sa.Engine, tmp_path: Path) -> None:
    urls: list[str] = []
    with cliente_rad(transport=_servidor_pdf(urls)) as cliente:
        primeira = executar_download(banco_com_documentos, cliente, tmp_path, espera=_nao_esperar)
        segunda = executar_download(banco_com_documentos, cliente, tmp_path, espera=_nao_esperar)
    assert primeira.baixados == 14
    assert segunda.baixados == 0  # nada em 'descoberto' → nada é rebaixado
    assert len(urls) == 14  # re-run não gera nenhum request novo


@pytest.mark.integration
def test_download_job_falha_terminal_vai_para_dlq(
    banco_com_documentos: sa.Engine, tmp_path: Path
) -> None:
    def servidor(pedido: httpx.Request) -> httpx.Response:
        if f"numProtocolo={FR_PETROBRAS}" in str(pedido.url):
            return httpx.Response(500)
        return httpx.Response(200, content=PDF_REAL)

    with cliente_rad(transport=httpx.MockTransport(servidor)) as cliente:
        resultado = executar_download(banco_com_documentos, cliente, tmp_path, espera=_nao_esperar)
    assert resultado.baixados == 13
    assert resultado.falhas == 1

    doc = _documento(banco_com_documentos, FR_PETROBRAS)
    assert doc.status == "falha"
    assert doc.raw_path is None  # nada de meio-baixado

    with banco_com_documentos.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT job, erro, tentativas, resolvido_em FROM dlq WHERE referencia = :r"),
            {"r": str(FR_PETROBRAS)},
        ).one()
        erros = conn.execute(
            sa.text("SELECT erros FROM pipeline_runs ORDER BY id DESC LIMIT 1")
        ).scalar_one()
    assert carta.job == JOB_DOWNLOAD_PDFS
    assert "500" in carta.erro
    assert carta.tentativas == 1
    assert carta.resolvido_em is None
    assert erros == {"falhas_download": 1}  # anomalia visível no registro do job


@pytest.mark.integration
def test_download_job_reprocessa_falhas(banco_com_documentos: sa.Engine, tmp_path: Path) -> None:
    quebrado = httpx.MockTransport(lambda _: httpx.Response(500))
    with cliente_rad(transport=quebrado) as cliente:
        executar_download(banco_com_documentos, cliente, tmp_path, espera=_nao_esperar)

    urls: list[str] = []
    with cliente_rad(transport=_servidor_pdf(urls)) as cliente:
        # sem a flag, 'falha' não é reprocessado (retry é decisão explícita, não loop infinito)
        sem_flag = executar_download(banco_com_documentos, cliente, tmp_path, espera=_nao_esperar)
        com_flag = executar_download(
            banco_com_documentos, cliente, tmp_path, reprocessar_falhas=True, espera=_nao_esperar
        )
    assert sem_flag.baixados == 0
    assert com_flag.baixados == 14

    doc = _documento(banco_com_documentos, FR_PETROBRAS)
    assert doc.status == "baixado"
    with banco_com_documentos.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT resolvido_em FROM dlq WHERE referencia = :r"),
            {"r": str(FR_PETROBRAS)},
        ).one()
    assert carta.resolvido_em is not None  # sucesso posterior fecha a carta na DLQ


@pytest.mark.integration
def test_download_job_respeita_limite_e_nao_toca_parseados(
    banco_com_documentos: sa.Engine, tmp_path: Path
) -> None:
    with banco_com_documentos.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE documents SET status = 'parseado', raw_path = 'raw/antigo.pdf', "
                "sha256 = 'abc' WHERE protocolo_enet = :e"
            ),
            {"e": FR_PETROBRAS},
        )

    urls: list[str] = []
    with cliente_rad(transport=_servidor_pdf(urls)) as cliente:
        resultado = executar_download(
            banco_com_documentos, cliente, tmp_path, limite=1, espera=_nao_esperar
        )
    assert resultado.baixados == 1
    assert len(urls) == 1  # --limite vale para o lote de medição (tarefa 2 da Semana 1)

    with cliente_rad(transport=_servidor_pdf(urls)) as cliente:
        executar_download(banco_com_documentos, cliente, tmp_path, espera=_nao_esperar)
    assert all(f"numProtocolo={FR_PETROBRAS}" not in url for url in urls)
    doc = _documento(banco_com_documentos, FR_PETROBRAS)
    assert doc.status == "parseado"  # progresso downstream é intocável
    assert doc.raw_path == "raw/antigo.pdf"
