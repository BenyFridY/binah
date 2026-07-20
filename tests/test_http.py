"""get_com_retry (§18): 5xx, 429 e 408 são transientes (retry com backoff);
demais 4xx (inclusive 404) são resposta definitiva. Achado ingest-cvm-1 da
auditoria multi-agente: 429/408 vinham tratados como definitivos e o transiente
mais provável de scraper não sofria backoff."""

import httpx
import pytest

from ingestion.http import get_com_retry


@pytest.mark.parametrize("transiente", [429, 408, 503])
def test_get_com_retry_reentrega_apos_transiente(transiente: int) -> None:
    n = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        return httpx.Response(200, content=b"ok") if n >= 3 else httpx.Response(transiente)

    esperas: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as cliente:
        resposta = get_com_retry(cliente, "https://x", espera=esperas.append)
    assert resposta.status_code == 200
    assert resposta.content == b"ok"
    assert esperas == [1.0, 2.0]  # backoff exponencial entre as 3 tentativas


@pytest.mark.parametrize("transiente", [429, 408])
def test_get_com_retry_propaga_transiente_persistente(transiente: int) -> None:
    esperas: list[float] = []
    transporte = httpx.MockTransport(lambda _req: httpx.Response(transiente))
    with (
        httpx.Client(transport=transporte) as cliente,
        pytest.raises(httpx.HTTPStatusError),
    ):
        get_com_retry(cliente, "https://x", espera=esperas.append)
    assert esperas == [1.0, 2.0]  # 3 falhas seguidas propagam após o backoff


def test_get_com_retry_404_definitivo_sem_retry() -> None:
    esperas: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(lambda _req: httpx.Response(404))) as cliente:
        resposta = get_com_retry(cliente, "https://x", espera=esperas.append)
    assert resposta.status_code == 404
    assert esperas == []  # 4xx (exceto 408/429) não gera retry
