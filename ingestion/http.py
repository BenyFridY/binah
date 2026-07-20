"""HTTP compartilhado da ingestão: GET com retry e backoff exponencial (§18)."""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx

_TENTATIVAS = 3
_BACKOFF_INICIAL_SEGUNDOS = 1.0
# 429 (Too Many Requests) e 408 (Request Timeout) são TRANSIENTES — o throttle
# mais provável de um scraper. Tratá-los como 4xx definitivo (igual a 404)
# mandava o doc pra DLQ / derrubava o job no primeiro 429, sem backoff (§18).
_STATUS_RETRY = frozenset({408, 429})


def get_com_retry(
    cliente: httpx.Client, url: str, espera: Callable[[float], None] = time.sleep
) -> httpx.Response:
    """GET com até 3 tentativas para 5xx, 429/408 ou falha de transporte (backoff 1s, 2s).

    Demais 4xx (inclusive 404) são resposta definitiva: devolvidos ao chamador sem retry.
    """
    backoff = _BACKOFF_INICIAL_SEGUNDOS
    for tentativa in range(1, _TENTATIVAS + 1):
        try:
            resposta = cliente.get(url)
            retryavel = resposta.status_code >= 500 or resposta.status_code in _STATUS_RETRY
            if not retryavel:
                return resposta
            if tentativa == _TENTATIVAS:
                resposta.raise_for_status()
        except httpx.TransportError:
            if tentativa == _TENTATIVAS:
                raise
        espera(backoff)
        backoff *= 2
    raise AssertionError("inalcançável: a última tentativa retorna ou levanta")
