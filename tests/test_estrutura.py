"""Esqueleto do monorepo (§18): todos os pacotes Python existem e são importáveis."""

import importlib

import pytest

PACOTES = ["core", "ingestion", "parsing", "extraction", "signals", "alerts", "api", "evals"]


@pytest.mark.parametrize("pacote", PACOTES)
def test_pacotes_do_monorepo_importaveis(pacote: str) -> None:
    importlib.import_module(pacote)
