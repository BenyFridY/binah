"""Etapa 7 — áudio e transcrição de calls: migração, curadoria, descoberta,
download e importação de transcrições.

Fixtures = dado REAL gravado na Fase 0 de 2026-07-12 (yt-dlp --flat-playlist de
canais reais, metadados reais de vídeo, output real do WhisperX num clipe real
de call da Direcional). Nada de dado sintético que "parece" YouTube.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).parent / "fixtures"


def _entries(nome: str) -> list[dict[str, object]]:
    """Entries reais de um flat-playlist gravado na Fase 0."""
    dados: dict[str, list[dict[str, object]]] = json.loads(
        (FIXTURES / nome).read_text(encoding="utf-8")
    )
    return dados["entries"]


def _company_id(banco: sa.Engine, ticker: str = "PETR4") -> int:
    with banco.connect() as conn:
        resultado: int = conn.execute(
            sa.text("SELECT company_id FROM company_aliases WHERE tipo='ticker' AND valor=:t"),
            {"t": ticker},
        ).scalar_one()
        return resultado


@pytest.mark.integration
def test_migracao_cria_media_assets_transcripts_e_transcript_id(banco: sa.Engine) -> None:
    inspector = sa.inspect(banco)
    tabelas = inspector.get_table_names()
    assert "media_assets" in tabelas
    assert "transcripts" in tabelas

    colunas_media = {c["name"] for c in inspector.get_columns("media_assets")}
    assert {
        "company_id",
        "event_date",
        "tipo",
        "fonte",
        "url_origem",
        "raw_path",
        "sha256",
        "duracao_seg",
        "idioma",
        "status",
        "criado_em",
    } <= colunas_media
    unicas_media = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("media_assets")
    }
    # identidade natural do asset é a URL de origem — re-descobrir nunca duplica
    assert ("url_origem",) in unicas_media

    colunas_transcript = {c["name"] for c in inspector.get_columns("transcripts")}
    assert {
        "media_asset_id",
        "document_id",
        "origem",
        "modelo_transcricao",
        "versao_pipeline",
        "texto",
        "segments",
        "diarizado",
        "fonte_degradada",
        "criado_em",
    } <= colunas_transcript
    fks_transcript = {fk["referred_table"] for fk in inspector.get_foreign_keys("transcripts")}
    assert fks_transcript == {"media_assets", "documents"}
    unicas_transcript = {
        tuple(uc["column_names"]) for uc in inspector.get_unique_constraints("transcripts")
    }
    # re-transcrever com modelo novo CONVIVE com a linha antiga (§7.4 — nada é deletado)
    assert ("media_asset_id", "versao_pipeline") in unicas_transcript

    # dívida declarada da Etapa 6: extração pode apontar para transcript OU documento
    colunas_extraction = {c["name"] for c in inspector.get_columns("extractions")}
    assert "transcript_id" in colunas_extraction


@pytest.mark.integration
def test_carga_curadoria_preenche_colunas_de_ri_idempotente(banco: sa.Engine) -> None:
    """Só as 3 colunas de curadoria (§12.1) são tocadas; ticker desconhecido é
    contado, não explode; re-run não muda nada."""
    from ingestion.carga_curadoria_ri import carregar_curadoria

    curadoria = [
        {
            "ticker": "PETR4",
            "ri_url": "https://www.investidorpetrobras.com.br",
            "ri_platform": "proprio",
            "youtube_channel": "https://www.youtube.com/channel/UCzalkV0qhOTKYlBnkcC8Y6Q",
        },
        {"ticker": "XXXX9", "ri_url": "https://exemplo.invalido"},
    ]
    resultado = carregar_curadoria(banco, curadoria)
    assert resultado.atualizadas == 1
    assert resultado.tickers_desconhecidos == 1

    with banco.connect() as conn:
        linha = conn.execute(
            sa.text(
                "SELECT ri_url, ri_platform, youtube_channel FROM companies c "
                "JOIN company_aliases a ON a.company_id = c.id "
                "WHERE a.tipo='ticker' AND a.valor='PETR4'"
            )
        ).one()
    assert linha.ri_url == "https://www.investidorpetrobras.com.br"
    assert linha.ri_platform == "proprio"
    assert linha.youtube_channel == "https://www.youtube.com/channel/UCzalkV0qhOTKYlBnkcC8Y6Q"

    repeticao = carregar_curadoria(banco, curadoria)
    assert repeticao.atualizadas == 1  # idempotente: mesmo efeito, nenhum erro


def test_selecao_por_duracao_derruba_teasers_reais_da_weg() -> None:
    """Achado real da Fase 0: os vídeos de 'resultados' do canal oficial da WEG
    são teasers de 2-4 min — a call completa não está lá. O filtro de duração
    derruba TODOS; sem ele o pipeline transcreveria resumo institucional."""
    from ingestion.descobrir_calls import selecionar_calls

    entries = _entries("flat_playlist_weg_videos_recorte.json")
    assert entries  # o recorte real tem os teasers
    selecionadas = selecionar_calls(entries, r"(?i)divulgação de resultados")
    assert selecionadas == []


def test_selecao_acha_as_calls_completas_da_direcional() -> None:
    """A série real 1T21-4T25 está na aba /streams (lives arquivadas) — 27
    transmissões de 68-93 min; título e duração selecionam todas."""
    from ingestion.descobrir_calls import DURACAO_MINIMA_CALL_SEGUNDOS, selecionar_calls

    entries = _entries("flat_playlist_direcional_streams.json")
    selecionadas = selecionar_calls(entries, r"(?i)apresentação de resultados")
    assert len(selecionadas) >= 20
    assert all(e["duration"] >= DURACAO_MINIMA_CALL_SEGUNDOS for e in selecionadas)


def test_detecta_idioma_pelos_titulos_reais() -> None:
    """§15.10: PT e EN são vídeos separados; o idioma sai do título. Formatos
    reais de trimestre: 1T25 / TELECONFERÊNCIA (pt); 1Q26 / Q1 26 / EARNINGS
    CONFERENCE CALL (en)."""
    from ingestion.descobrir_calls import detectar_idioma

    for entry in _entries("flat_playlist_itati_recorte.json"):
        titulo = str(entry["title"])
        maiusculo = titulo.upper()
        if "TELECONFER" in maiusculo:
            assert detectar_idioma(titulo) == "pt", titulo
        elif "CONFERENCE CALL" in maiusculo or "EARNINGS" in maiusculo:
            assert detectar_idioma(titulo) == "en", titulo
    assert detectar_idioma("Apresentação de Resultados ● Direcional 4T25") == "pt"
    assert detectar_idioma("LOCALIZA - Q1 26 EARNINGS CALL (RENT3)") == "en"


@pytest.mark.integration
def test_descoberta_cataloga_calls_e_e_idempotente(banco: sa.Engine) -> None:
    from ingestion.descobrir_calls import descobrir_calls

    entries = _entries("flat_playlist_direcional_streams.json")
    empresa = {
        "ticker": "PETR4",
        "fontes_calls": [
            {
                "fonte": "youtube",
                "canal_url": "https://www.youtube.com/channel/UCFseRrWUeqBzpog1sEA8IYg",
                "abas": ["streams"],
                "filtro_titulo": r"(?i)apresentação de resultados",
            }
        ],
    }
    resultado = descobrir_calls(banco, [empresa], listar_aba=lambda url, aba: entries)
    assert resultado.catalogados >= 20
    assert resultado.falhas == 0

    with banco.connect() as conn:
        linhas = conn.execute(
            sa.text(
                "SELECT company_id, tipo, fonte, idioma, duracao_seg, status, titulo "
                "FROM media_assets"
            )
        ).fetchall()
    assert len(linhas) == resultado.catalogados
    assert {li.tipo for li in linhas} == {"call_video"}
    assert {li.fonte for li in linhas} == {"youtube"}
    assert {li.idioma for li in linhas} == {"pt"}
    assert {li.status for li in linhas} == {"descoberto"}
    assert {li.company_id for li in linhas} == {_company_id(banco)}
    assert all(li.duracao_seg and li.duracao_seg >= 1200 for li in linhas)

    repeticao = descobrir_calls(banco, [empresa], listar_aba=lambda url, aba: entries)
    assert repeticao.catalogados == 0
    assert repeticao.ja_existiam == resultado.catalogados


@pytest.mark.integration
def test_descoberta_ri_cataloga_audios_curados(banco: sa.Engine) -> None:
    """URLs diretas de áudio do RI (caso real: Iguatemi/Prisma serve m4a/mp3
    por trimestre) entram como call_audio sem tocar o YouTube."""
    from ingestion.descobrir_calls import descobrir_calls

    def listar_aba_proibido(url: str, aba: str) -> list[dict[str, object]]:
        raise AssertionError("fonte ri não deve tocar o YouTube")

    empresa = {
        "ticker": "PETR4",
        "fontes_calls": [
            {
                "fonte": "ri",
                "audios": [
                    {
                        "titulo": "Áudio da Teleconferência 3T23 — Iguatemi",
                        "idioma": "pt",
                        "url": (
                            "https://ri.iguatemi.com.br/Download.aspx"
                            "?Arquivo=rCHS9kSH4huSTiShIeKUDA=="
                        ),
                    },
                    {
                        "titulo": "Áudio da Teleconferência 1T26 — Iguatemi",
                        "idioma": "pt",
                        "url": (
                            "https://ri.iguatemi.com.br/Download.aspx"
                            "?Arquivo=zVhvIj1Z7GQXx55zgkxzQQ=="
                        ),
                    },
                ],
            }
        ],
    }
    resultado = descobrir_calls(banco, [empresa], listar_aba=listar_aba_proibido)
    assert resultado.catalogados == 2
    with banco.connect() as conn:
        linhas = conn.execute(
            sa.text("SELECT tipo, fonte, idioma, duracao_seg FROM media_assets")
        ).fetchall()
    assert {li.tipo for li in linhas} == {"call_audio"}
    assert {li.fonte for li in linhas} == {"ri"}
    assert {li.idioma for li in linhas} == {"pt"}
    assert {li.duracao_seg for li in linhas} == {None}  # medida no download


@pytest.mark.integration
def test_falha_de_canal_vira_carta_e_nao_derruba_a_descoberta(banco: sa.Engine) -> None:
    from ingestion.descobrir_calls import JOB_DESCOBRIR_CALLS, descobrir_calls

    entries = _entries("flat_playlist_direcional_streams.json")

    def listar_aba(url: str, aba: str) -> list[dict[str, object]]:
        if "quebrado" in url:
            raise RuntimeError("canal fora do ar")
        return entries

    empresas = [
        {
            "ticker": "PETR4",
            "fontes_calls": [
                {
                    "fonte": "youtube",
                    "canal_url": "https://www.youtube.com/channel/quebrado",
                    "abas": ["streams"],
                    "filtro_titulo": r"(?i).",
                }
            ],
        },
        {
            "ticker": "BBDC3",
            "fontes_calls": [
                {
                    "fonte": "youtube",
                    "canal_url": "https://www.youtube.com/channel/UCFseRrWUeqBzpog1sEA8IYg",
                    "abas": ["streams"],
                    "filtro_titulo": r"(?i)apresentação de resultados",
                }
            ],
        },
    ]
    resultado = descobrir_calls(banco, empresas, listar_aba=listar_aba)
    assert resultado.falhas == 1
    assert resultado.catalogados >= 20  # a segunda empresa seguiu

    with banco.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT referencia, resolvido_em FROM dlq WHERE job = :j"),
            {"j": JOB_DESCOBRIR_CALLS},
        ).one()
    assert "PETR4" in carta.referencia
    assert carta.resolvido_em is None


def _catalogar_asset(
    banco: sa.Engine,
    url: str,
    fonte: str = "youtube",
    tipo: str = "call_video",
    idioma: str | None = "pt",
    titulo: str = "Apresentação de Resultados ● DIRECIONAL 2T23",
) -> int:
    with banco.begin() as conn:
        linha: int = conn.execute(
            sa.text(
                "INSERT INTO media_assets (company_id, tipo, fonte, url_origem, titulo,"
                " idioma, status, criado_em)"
                " VALUES (:c, :t, :f, :u, :ti, :i, 'descoberto', now()) RETURNING id"
            ),
            {"c": _company_id(banco), "t": tipo, "f": fonte, "u": url, "ti": titulo, "i": idioma},
        ).scalar_one()
    return linha


@pytest.mark.integration
def test_download_audio_grava_sha256_duracao_event_date_e_status(
    banco: sa.Engine, tmp_path: Path
) -> None:
    """Dublê de download devolve o CLIPE REAL da call da Direcional; o job grava
    chave calls/{ano}/{id}.{ext}, sha256 do arquivo, event_date e status."""
    import hashlib
    from datetime import date

    from ingestion.download_audio import InfoDownload, executar_download_audio

    asset_id = _catalogar_asset(banco, "https://www.youtube.com/watch?v=ra6poXDh0sQ")
    clipe = (FIXTURES / "clipe_call_direcional_2t23.wav").read_bytes()

    def baixar(url: str, destino_sem_ext: Path) -> InfoDownload:
        caminho = destino_sem_ext.with_suffix(".wav")
        caminho.write_bytes(clipe)
        # metadados reais do vídeo ra6poXDh0sQ (upload_date=20230808, duration=5295)
        return InfoDownload(caminho=caminho, duracao_seg=5295, event_date=date(2023, 8, 8))

    resultado = executar_download_audio(banco, tmp_path, baixadores={"youtube": baixar})
    assert resultado.baixados == 1
    assert resultado.falhas == 0

    with banco.connect() as conn:
        linha = conn.execute(
            sa.text(
                "SELECT raw_path, sha256, duracao_seg, event_date, status "
                "FROM media_assets WHERE id = :i"
            ),
            {"i": asset_id},
        ).one()
    assert linha.status == "baixado"
    assert linha.raw_path == f"calls/2023/{asset_id}.wav"
    assert linha.duracao_seg == 5295
    assert str(linha.event_date) == "2023-08-08"
    assert (tmp_path / linha.raw_path).exists()
    assert linha.sha256 == hashlib.sha256(clipe).hexdigest()

    repeticao = executar_download_audio(banco, tmp_path, baixadores={"youtube": baixar})
    assert repeticao.baixados == 0  # idempotente: 'baixado' não é pendente


@pytest.mark.integration
def test_download_falha_vira_carta_e_reprocessar_resolve(
    banco: sa.Engine, tmp_path: Path
) -> None:
    from ingestion.download_audio import (
        JOB_DOWNLOAD_AUDIO,
        InfoDownload,
        executar_download_audio,
    )

    quebrado = _catalogar_asset(banco, "https://www.youtube.com/watch?v=quebrado111")
    saudavel = _catalogar_asset(banco, "https://www.youtube.com/watch?v=ra6poXDh0sQ")
    clipe = (FIXTURES / "clipe_call_direcional_2t23.wav").read_bytes()

    def baixar(url: str, destino_sem_ext: Path) -> InfoDownload:
        if "quebrado" in url:
            raise RuntimeError("vídeo indisponível")
        caminho = destino_sem_ext.with_suffix(".wav")
        caminho.write_bytes(clipe)
        return InfoDownload(caminho=caminho, duracao_seg=5295, event_date=None)

    resultado = executar_download_audio(banco, tmp_path, baixadores={"youtube": baixar})
    assert resultado.baixados == 1  # a falha não derrubou o lote
    assert resultado.falhas == 1

    with banco.connect() as conn:
        status: dict[int, str] = {
            linha.id: linha.status
            for linha in conn.execute(sa.text("SELECT id, status FROM media_assets"))
        }
        carta = conn.execute(
            sa.text("SELECT referencia, resolvido_em FROM dlq WHERE job = :j"),
            {"j": JOB_DOWNLOAD_AUDIO},
        ).one()
    assert status[quebrado] == "falha"
    assert status[saudavel] == "baixado"
    assert carta.referencia == str(quebrado)
    assert carta.resolvido_em is None

    def baixar_agora_funciona(url: str, destino_sem_ext: Path) -> InfoDownload:
        caminho = destino_sem_ext.with_suffix(".wav")
        caminho.write_bytes(clipe)
        return InfoDownload(caminho=caminho, duracao_seg=5295, event_date=None)

    retentativa = executar_download_audio(
        banco, tmp_path, baixadores={"youtube": baixar_agora_funciona}, reprocessar_falhas=True
    )
    assert retentativa.baixados == 1
    with banco.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT resolvido_em FROM dlq WHERE job = :j"),
            {"j": JOB_DOWNLOAD_AUDIO},
        ).one()
    assert carta.resolvido_em is not None


def test_download_ri_recusa_pagina_de_erro_html(tmp_path: Path) -> None:
    """O RI pode devolver 200 com HTML de erro (o rad faz isso — fixture real);
    gravar HTML como 'áudio' seria corrupção silenciosa do corpus."""
    from ingestion.download_audio import ConteudoNaoAudio, classificar_audio

    html_real = (FIXTURES / "rad_erro_protocolo_inexistente.html").read_bytes()
    with pytest.raises(ConteudoNaoAudio):
        classificar_audio(html_real)
    # os três formatos reais vistos na Fase 0: mp3 com ID3 (Iguatemi), wav (clipe), m4a
    assert classificar_audio(b"ID3\x04\x00\x00" + b"\x00" * 64) == "mp3"
    assert (
        classificar_audio((FIXTURES / "clipe_call_direcional_2t23.wav").read_bytes()) == "wav"
    )
    assert classificar_audio(b"\x00\x00\x00 ftypM4A \x00" + b"\x00" * 64) == "m4a"


def _resultado_whisperx_real() -> dict[str, object]:
    """Output REAL do WhisperX (CPU, modelo small) no clipe real da call 2T23
    da Direcional — gravado na Fase 0 (2026-07-12)."""
    dados: dict[str, object] = json.loads(
        (FIXTURES / "whisperx_clipe_direcional_2t23.json").read_text(encoding="utf-8")
    )
    return dados


def _asset_baixado(
    banco: sa.Engine, url: str = "https://www.youtube.com/watch?v=ra6poXDh0sQ"
) -> int:
    asset_id = _catalogar_asset(banco, url)
    with banco.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE media_assets SET status='baixado', raw_path=:p, sha256='x' WHERE id=:i"
            ),
            {"p": f"calls/2023/{asset_id}.wav", "i": asset_id},
        )
    return asset_id


@pytest.mark.integration
def test_transcricao_importa_resultado_whisperx_real(banco: sa.Engine) -> None:
    from parsing.transcrever_calls import importar_resultado

    asset_id = _asset_baixado(banco)
    novo = importar_resultado(banco, asset_id, _resultado_whisperx_real(), modelo="small")
    assert novo

    with banco.connect() as conn:
        linha = conn.execute(
            sa.text(
                "SELECT origem, modelo_transcricao, versao_pipeline, texto, segments,"
                " diarizado, fonte_degradada FROM transcripts WHERE media_asset_id=:i"
            ),
            {"i": asset_id},
        ).one()
        status = conn.execute(
            sa.text("SELECT status FROM media_assets WHERE id=:i"), {"i": asset_id}
        ).scalar_one()
    assert linha.origem == "propria"
    assert linha.modelo_transcricao == "small"
    assert linha.versao_pipeline == "wx-v1/small"
    assert linha.fonte_degradada is False
    # a fixture real não tem speakers (diarização exige token HF — fallback registrado)
    assert linha.diarizado is False
    assert "74 milhões" in linha.texto  # fala real do CFO no clipe
    assert len(linha.segments) == 9
    assert all(
        s["inicio"] >= 0 and s["fim"] > s["inicio"] and s["texto"] for s in linha.segments
    )
    assert status == "transcrito"


@pytest.mark.integration
def test_transcricao_idempotente_e_nova_versao_convive(banco: sa.Engine) -> None:
    from parsing.transcrever_calls import importar_resultado

    asset_id = _asset_baixado(banco)
    resultado = _resultado_whisperx_real()
    assert importar_resultado(banco, asset_id, resultado, modelo="small")
    assert not importar_resultado(banco, asset_id, resultado, modelo="small")  # re-import
    assert importar_resultado(banco, asset_id, resultado, modelo="large-v3")  # régua nova

    with banco.connect() as conn:
        versoes = [
            v[0]
            for v in conn.execute(
                sa.text(
                    "SELECT versao_pipeline FROM transcripts WHERE media_asset_id=:i ORDER BY 1"
                ),
                {"i": asset_id},
            )
        ]
    assert versoes == ["wx-v1/large-v3", "wx-v1/small"]  # nada é deletado (§7.4)


@pytest.mark.integration
def test_pendentes_de_transcricao_excluem_carta_aberta(banco: sa.Engine) -> None:
    from parsing.transcrever_calls import (
        JOB_TRANSCREVER_CALLS,
        pendentes_transcricao,
        registrar_falha_transcricao,
    )

    com_carta = _asset_baixado(banco, "https://www.youtube.com/watch?v=aaaaaaaa111")
    livre = _asset_baixado(banco, "https://www.youtube.com/watch?v=bbbbbbbb222")
    registrar_falha_transcricao(banco, com_carta, RuntimeError("OOM no pod"))

    ids = [p.id for p in pendentes_transcricao(banco, "wx-v1/large-v3")]
    assert livre in ids
    assert com_carta not in ids  # carta aberta sai da fila até --reprocessar-falhas

    ids_retry = [
        p.id for p in pendentes_transcricao(banco, "wx-v1/large-v3", reprocessar_falhas=True)
    ]
    assert com_carta in ids_retry

    with banco.connect() as conn:
        carta = conn.execute(
            sa.text("SELECT referencia FROM dlq WHERE job=:j"), {"j": JOB_TRANSCREVER_CALLS}
        ).one()
    assert carta.referencia == str(com_carta)


@pytest.mark.skipif(
    __import__("os").environ.get("TESTES_WHISPERX") != "1",
    reason="WhisperX é pesado (env isolado + torch + modelos): TESTES_WHISPERX=1",
)
def test_whisperx_real_em_clipe_de_call(tmp_path: Path) -> None:
    """Worker REAL (env isolado, modelo tiny em CPU) no clipe real — prova o
    contrato manifesto → .json.gz que o --importar consome."""
    import gzip
    import shutil

    from core.config import Settings
    from parsing.transcrever_calls import montar_segments, rodar_worker

    entrada = tmp_path / "entrada"
    saida = tmp_path / "saida"
    entrada.mkdir()
    shutil.copy2(FIXTURES / "clipe_call_direcional_2t23.wav", entrada / "clipe.wav")
    (entrada / "manifest.json").write_text(
        json.dumps(
            {
                "modelo": "tiny",  # o pinado é large-v3; tiny mantém o teste rápido em CPU
                "itens": [{"media_asset_id": 1, "arquivo": "clipe.wav", "idioma": "pt"}],
            }
        ),
        encoding="utf-8",
    )
    rodar_worker(
        entrada, saida, device="cpu", hf_token=None, ffmpeg_dir=Settings().ffmpeg_dir
    )

    with gzip.open(saida / "1.json.gz", "rt", encoding="utf-8") as f:
        dados = json.load(f)
    assert dados["media_asset_id"] == 1
    assert dados.get("erro") is None
    segments = montar_segments(dados["resultado"])
    assert segments
    texto = " ".join(s["texto"] for s in segments)
    assert "lucro" in texto.lower()  # fala real do CFO no clipe
    assert all(s["fim"] > s["inicio"] for s in segments)


@pytest.mark.integration
def test_transcript_exige_exatamente_uma_origem(banco: sa.Engine) -> None:
    """CHECK exatamente-um-de (media_asset_id, document_id): transcrição órfã ou
    dupla-origem é bug de pipeline e o banco recusa na borda."""
    with banco.begin() as conn, pytest.raises(sa.exc.IntegrityError):
        conn.execute(
            sa.text(
                "INSERT INTO transcripts (origem, modelo_transcricao, versao_pipeline,"
                " texto, segments, diarizado, fonte_degradada, criado_em)"
                " VALUES ('propria', 'large-v3', 'wx-v1', 'x', '[]'::jsonb,"
                " false, false, now())"
            )
        )
