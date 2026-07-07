"""Fixtures compartilhadas — universo montado das amostras reais da Etapa 1."""

from pathlib import Path

import pytest

from ingestion.universo import (
    EmpresaB3,
    EmpresaUniverso,
    mesclar_fca,
    montar_universo,
    parse_busca_b3,
    parse_cadastro,
    parse_carteira,
    parse_fca_valor_mobiliario,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _sem_busca(radical: str) -> list[EmpresaB3]:
    return []


@pytest.fixture
def universo_amostra() -> list[EmpresaUniverso]:
    """Petrobras (PETR4) e Bradesco (BBDC3+BBDC4) montadas das fixtures reais."""
    carteira = [
        p
        for p in parse_carteira((FIXTURES / "carteira_ibrx.json").read_bytes())
        if p.ticker in {"PETR4", "BBDC3", "BBDC4"}
    ]
    fca = mesclar_fca(
        [
            parse_fca_valor_mobiliario(
                (FIXTURES / "fca_valor_mobiliario_2026_amostra.csv").read_bytes()
            )
        ]
    )
    cadastro = parse_cadastro((FIXTURES / "cad_cia_aberta_amostra.csv").read_bytes())
    return montar_universo(carteira, fca, cadastro, _sem_busca)
