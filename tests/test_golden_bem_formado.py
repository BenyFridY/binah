"""Integridade do golden dataset (§7.1) — OFFLINE, sem chamar o LLM.

Trava o contrato do golden: todo caso tem sua fonte auto-contida, os enums do
esperado são da taxonomia FECHADA (§13/§14), e o dataset tem ≥30 casos — o marco
que liga o gate de eval no CI. Roda no pytest normal; os runners que chamam o
LLM (evals/*.py) são scripts à parte, fora da suíte determinística.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, get_args

from extraction.guidance import ContaMapeavel, Direcao, Unidade
from extraction.schemas import NivelMaterialidade, TipoEventoFR

GOLDEN = Path(__file__).resolve().parent.parent / "evals" / "golden"
MINIMO_GOLDEN = 30  # §7.1 / evals/fato_relevante.py: liga o gate no CI

_CONTAS = set(get_args(ContaMapeavel))
_DIRECOES = set(get_args(Direcao)) | {None}
_UNIDADES = set(get_args(Unidade)) | {None}
_TIPOS_FR = {e.value for e in TipoEventoFR}
_NIVEIS = {e.value for e in NivelMaterialidade}


def _carregar(caminho: Path) -> dict[str, Any]:
    dados: dict[str, Any] = json.loads(caminho.read_text(encoding="utf-8"))
    return dados


def test_contagem_minima_liga_o_gate() -> None:
    """O gate de eval no CI só é honesto com o dataset no piso do §7.1."""
    esperados = list(GOLDEN.rglob("*.esperado.json"))
    assert len(esperados) >= MINIMO_GOLDEN, (
        f"golden tem {len(esperados)} casos, mínimo {MINIMO_GOLDEN} (§7.1)"
    )


def test_fato_relevante_pares_e_taxonomia() -> None:
    docs = sorted((GOLDEN / "fato_relevante").glob("*.doc.json"))
    assert docs, "golden de FR vazio"
    for doc in docs:
        base = doc.name.split(".")[0]
        esperado_path = doc.parent / f"{base}.esperado.json"
        assert esperado_path.exists(), f"{doc.name} sem par esperado"
        doc_json = _carregar(doc)
        assert doc_json.get("texto") and "paginas" in doc_json, f"{doc.name} sem texto/paginas"
        esperado = _carregar(esperado_path)
        assert esperado["tipo_evento"] in _TIPOS_FR, f"{base}: tipo fora da taxonomia"
        assert esperado["materialidade_nivel"] in _NIVEIS, f"{base}: nível inválido"
        assert isinstance(esperado["entidades_obrigatorias"], list)


def test_guidance_pares_e_taxonomia() -> None:
    promessas = sorted((GOLDEN / "guidance").glob("*.promessa.json"))
    assert promessas, "golden de guidance vazio"
    for promessa_path in promessas:
        base = promessa_path.name.split(".")[0]
        esperado_path = promessa_path.parent / f"{base}.esperado.json"
        assert esperado_path.exists(), f"{promessa_path.name} sem par esperado"
        promessa = _carregar(promessa_path)
        for campo in ("metrica", "texto_original", "periodo_origem", "promise_id"):
            assert promessa.get(campo) is not None, f"{base}: promessa sem {campo}"
        esperado = _carregar(esperado_path)
        assert esperado["conta_mapeavel"] in _CONTAS, f"{base}: conta fora da taxonomia"
        assert esperado.get("direcao") in _DIRECOES, f"{base}: direcao inválida"
        assert esperado.get("unidade") in _UNIDADES, f"{base}: unidade inválida"
        if esperado["conta_mapeavel"] == "nao_mapeavel":
            assert esperado.get("direcao") is None, f"{base}: nao_mapeavel com direcao"


def test_calls_tem_par() -> None:
    calls = sorted((GOLDEN / "calls").glob("*.call.json"))
    assert calls, "golden de calls vazio"
    for call in calls:
        base = call.name.split(".")[0]
        assert (call.parent / f"{base}.esperado.json").exists(), f"{call.name} sem par esperado"


def test_todo_esperado_tem_fonte() -> None:
    """Nenhum esperado órfão: ou tem par de entrada (FR/guidance/calls), ou é um
    esperado standalone de FRE (o fre_diff monta a entrada a partir do banco)."""
    for esperado in GOLDEN.rglob("*.esperado.json"):
        base = esperado.name.split(".")[0]
        pares = [
            esperado.parent / f"{base}.doc.json",
            esperado.parent / f"{base}.promessa.json",
            esperado.parent / f"{base}.call.json",
        ]
        tem_par = any(p.exists() for p in pares)
        assert tem_par or esperado.parent.name == "fre", f"{esperado} órfão"
