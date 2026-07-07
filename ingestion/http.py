"""HTTP compartilhado da ingestão: GET com retry e backoff exponencial (§18)."""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx

_TENTATIVAS = 3
_BACKOFF_INICIAL_SEGUNDOS = 1.0


def get_com_retry(
    cliente: httpx.Client, url: str, espera: Callable[[float], None] = time.sleep
) -> httpx.Response:
    """GET com até 3 tentativas para erro 5xx ou falha de transporte (backoff 1s, 2s).

    4xx (inclusive 404) é resposta definitiva: devolvida ao chamador sem retry.
    """
    backoff = _BACKOFF_INICIAL_SEGUNDOS
    for tentativa in range(1, _TENTATIVAS + 1):
        try:
            resposta = cliente.get(url)
            if resposta.status_code < 500:
                return resposta
            if tentativa == _TENTATIVAS:
                resposta.raise_for_status()
        except httpx.TransportError:
            if tentativa == _TENTATIVAS:
                raise
        espera(backoff)
        backoff *= 2
    raise AssertionError("inalcançável: a última tentativa retorna ou levanta")
