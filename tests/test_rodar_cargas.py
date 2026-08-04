"""Runner das cargas diárias (caso DIRR3, Bloco C): ordem, resiliência e resumo.

Testes de unidade puros — os jobs reais são dublês; a idempotência e o registro
em pipeline_runs/DLQ são responsabilidade de CADA job (§18), não do runner.
"""

from __future__ import annotations

from ingestion.rodar_cargas import Job, jobs_padrao, rodar


def _job_ok(nome: str, ordem: list[str]) -> Job:
    def executar() -> int:
        ordem.append(nome)
        return 0

    return Job(nome, executar)


def test_roda_na_ordem_e_exit_zero_quando_tudo_passa() -> None:
    ordem: list[str] = []
    linhas: list[str] = []
    codigo = rodar([_job_ok("a", ordem), _job_ok("b", ordem)], saida=linhas.append)
    assert codigo == 0
    assert ordem == ["a", "b"]
    assert any("a" in linha and "ok" in linha for linha in linhas)


def test_excecao_nao_derruba_os_jobs_seguintes() -> None:
    ordem: list[str] = []

    def quebra() -> int:
        ordem.append("quebra")
        raise RuntimeError("boom")

    linhas: list[str] = []
    codigo = rodar([Job("quebra", quebra), _job_ok("segue", ordem)], saida=linhas.append)
    assert codigo == 1
    assert ordem == ["quebra", "segue"]
    assert any("quebra" in linha and "falha" in linha for linha in linhas)
    assert any("boom" in linha for linha in linhas)


def test_exit_code_diferente_de_zero_conta_como_falha() -> None:
    linhas: list[str] = []
    codigo = rodar([Job("carta", lambda: 2), Job("ok", lambda: 0)], saida=linhas.append)
    assert codigo == 1
    assert any("carta" in linha and "exit 2" in linha for linha in linhas)


def test_resumo_conta_cartas_novas_na_dlq() -> None:
    contagens = iter([5, 7])
    linhas: list[str] = []
    codigo = rodar([Job("a", lambda: 0)], saida=linhas.append, contar_dlq=lambda: next(contagens))
    assert codigo == 0
    assert any("2 carta" in linha for linha in linhas)


def test_dlq_indisponivel_nao_derruba_o_resumo() -> None:
    def explode() -> int:
        raise RuntimeError("sem banco")

    linhas: list[str] = []
    codigo = rodar([Job("a", lambda: 0)], saida=linhas.append, contar_dlq=explode)
    assert codigo == 0
    assert any("indisponível" in linha for linha in linhas)


def test_jobs_padrao_sao_os_gratuitos_na_ordem_do_pipeline() -> None:
    nomes = [job.nome for job in jobs_padrao()]
    assert nomes == [
        "carga_ipe",
        "download_pdfs",
        "parse_pdfs",
        "carga_precos",
        "carga_aluguel",
        "carga_debentures",
        "carga_vlmo",
        "carga_financials",
        "carga_fre",
        "parse_fre",
        "computar_sinais",
    ]
