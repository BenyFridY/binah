"""Eval do diff FRE (ciclo 9.2) — TRÊS gates, todos bloqueantes (§7.1).

1. **Segmentação** (exato): contagem de fatores por categoria nos docs golden
   das duas eras — pino de regressão do segmentador.
2. **Matcher sintético** (100%): mutações programáticas de fatores REAIS
   (adicionar, remover, fundir, dividir, trocar números, reescrever título) —
   verdade por construção; nenhum texto inventado (o fator "novo" é um fator
   real de outro ano transplantado).
3. **Pares reais** (pino + recall): o mapa completo de status dos 2 pares
   anotados (2024→2025 limpo; 2022→2023 = fronteira da Res. 59 com fusões e
   divisões) precisa bater com o golden; nenhum material anotado pode escapar
   do conjunto detectado; falso novo/removido no par de fronteira = reprova.

`--com-llm` adiciona o RELATÓRIO de classificação (não bloqueante quando não
há materiais anotados): roda o modelo real nos `alterado` de 2024→2025 e
imprime a distribuição material/redacional com custo.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from parsing.parse_fre import parsear_secao_41
from signals.diff_fre import FatorEntrada, casar_fatores, fatores_de_parse

RAIZ = Path(__file__).resolve().parent.parent
FIXTURES = RAIZ / "tests" / "fixtures"
GOLDEN = RAIZ / "evals" / "golden" / "fre"


def _fatores(nome: str) -> list[FatorEntrada]:
    return fatores_de_parse(parsear_secao_41((FIXTURES / nome).read_bytes()))


def _refazer(fator: FatorEntrada, **mudancas: object) -> FatorEntrada:
    from parsing.parse_fre import hash_do_corpo, hash_mascarado_do_corpo

    corpo = str(mudancas.get("corpo", fator.corpo))
    return FatorEntrada(
        id=None,
        categoria=str(mudancas.get("categoria", fator.categoria)),
        titulo=str(mudancas.get("titulo", fator.titulo)),
        corpo=corpo,
        hash=hash_do_corpo(corpo),
        hash_mascarado=hash_mascarado_do_corpo(corpo),
        ordem=int(str(mudancas.get("ordem", fator.ordem))),
    )


# ------------------------------------------------------------------- gates


def gate_segmentacao() -> bool:
    golden = json.loads((GOLDEN / "segmentacao.esperado.json").read_text(encoding="utf-8"))
    ok = True
    for rotulo, doc in golden["docs"].items():
        resultado = parsear_secao_41((FIXTURES / doc["arquivo"]).read_bytes())
        contagem: dict[str, int] = {}
        for f in resultado.fatores:
            if f.bucket == "fator":
                contagem[f.categoria or "?"] = contagem.get(f.categoria or "?", 0) + 1
        esperado = doc["fatores_por_categoria"]
        if contagem != esperado:
            ok = False
            print(f"  SEGMENTACAO {rotulo}: DIVERGIU")
            for cat in sorted(set(contagem) | set(esperado)):
                if contagem.get(cat) != esperado.get(cat):
                    print(f"    {cat}: esperado={esperado.get(cat)} obtido={contagem.get(cat)}")
        else:
            print(f"  segmentacao {rotulo}: {sum(contagem.values())} fatores OK (exato)")
    return ok


def _transplantes_unicos(
    candidatos: list[FatorEntrada], lado_a: list[FatorEntrada], n: int
) -> list[FatorEntrada]:
    """Fatores reais de OUTRO ano sem identidade em lado_a (título e corpo).

    O gate v1 tropeçou num achado real: riscos boilerplate atravessam anos
    ("Podemos não dispor de seguro..." existe em 2021 E 2025) — transplantar
    um desses não é "novo". Seleção determinística: primeiro os que não
    colidem por título nem por similaridade de corpo.
    """
    from signals.diff_fre import _chave_titulo, _jaccard, _trigramas

    chaves_a = {_chave_titulo(a.titulo) for a in lado_a}
    tri_a = [_trigramas(a.corpo) for a in lado_a]
    unicos = []
    for cand in candidatos:
        if _chave_titulo(cand.titulo) in chaves_a:
            continue
        tri = _trigramas(cand.corpo)
        if max((_jaccard(tri, ta) for ta in tri_a), default=0.0) >= 0.4:
            continue
        unicos.append(cand)
        if len(unicos) == n:
            break
    if len(unicos) < n:
        msg = f"só {len(unicos)} transplantes únicos disponíveis (precisa {n})"
        raise AssertionError(msg)
    return unicos


def gate_matcher_sintetico() -> bool:
    """Mutações programáticas de fatores reais em CENÁRIOS DISJUNTOS (100%).

    Cada mutação vive num par pequeno e limpo — na sopa única as mutações
    interferiam entre si (o corpo fundido casava por similaridade com a metade
    maior antes da camada de contenção), o que testava a interação e não a
    mutação. Verdade por construção; nenhum texto inventado.
    """
    reais = _fatores("fre_41_direcional_2025v3.pdf")[:12]
    transplantes = _transplantes_unicos(_fatores("fre_41_direcional_2021.pdf"), reais, n=4)
    fillers = reais[8:12]  # intactos que ancoram cada cenário

    falhas: list[str] = []

    def caso(
        nome: str,
        lado_a: list[FatorEntrada],
        lado_b: list[FatorEntrada],
        esperados: dict[str, str],
    ) -> None:
        casamentos = casar_fatores(list(lado_a), list(lado_b))
        vistos: dict[str, list[str]] = {}
        for c in casamentos:
            if c.status in ("removido", "fundido", "dividido"):
                chave = c.fator_a.titulo if c.fator_a else ""
            else:
                chave = c.fator_b.titulo if c.fator_b else ""
            vistos.setdefault(chave, []).append(c.status)
        for titulo, esperado in esperados.items():
            if esperado not in vistos.get(titulo, []):
                falhas.append(
                    f"{nome}: {titulo[:60]!r} esperado={esperado} obtido={vistos.get(titulo, [])}"
                )

    # numérico, textual, título-reescrito e reordenação (sem fusão/divisão)
    corpo_num = re.sub(r"\d", lambda m: str((int(m.group(0)) + 3) % 10), reais[1].corpo)
    sentenca_real = transplantes[0].corpo.strip().split(". ")[0] + "."
    titulo_reescrito = transplantes[3].titulo + " (reescrito)"
    caso(
        "edicoes",
        [reais[0], reais[1], reais[2], reais[7], *fillers],
        [
            _refazer(reais[1], corpo=corpo_num, ordem=0),
            _refazer(reais[2], corpo=reais[2].corpo + " " + sentenca_real, ordem=1),
            _refazer(reais[7], titulo=titulo_reescrito, ordem=2),
            _refazer(reais[0], ordem=3),
            *[_refazer(f, ordem=9 - i) for i, f in enumerate(fillers)],
        ],
        {
            reais[0].titulo: "inalterado",
            reais[1].titulo: "alterado_numerico",
            reais[2].titulo: "alterado",
            titulo_reescrito: "inalterado",
        },
    )

    # novo e removido
    caso(
        "orfaos",
        [reais[3], *fillers],
        [*[_refazer(f) for f in fillers], _refazer(transplantes[1], ordem=20)],
        {reais[3].titulo: "removido", transplantes[1].titulo: "novo"},
    )

    # fusão 2->1 (título novo no fundido)
    fundido = _refazer(
        reais[4],
        titulo=transplantes[2].titulo,
        corpo=reais[4].corpo + " " + reais[5].corpo,
        ordem=0,
    )
    # a metade DOMINANTE de uma fusão pode casar como "alterado" (recebe as
    # sentenças da outra como hunks) — semântica correta e sem falso removido;
    # a metade menor TEM de sair "fundido". Gate aceita os dois no dominante.
    casamentos_fusao = casar_fatores(
        [reais[4], reais[5], *fillers], [fundido, *[_refazer(f) for f in fillers]]
    )
    status_por_a = {(c.fator_a.titulo if c.fator_a else ""): c.status for c in casamentos_fusao}
    if status_por_a.get(reais[4].titulo) not in ("fundido", "alterado"):
        falhas.append(f"fusao: metade dominante saiu {status_por_a.get(reais[4].titulo)!r}")
    if status_por_a.get(reais[5].titulo) != "fundido":
        falhas.append(f"fusao: metade menor saiu {status_por_a.get(reais[5].titulo)!r}")
    if any(c.status == "removido" for c in casamentos_fusao):
        falhas.append("fusao: gerou falso removido")

    # divisão 1->2 (títulos novos nas metades)
    sentencas = reais[6].corpo.split(". ")
    metade = max(1, len(sentencas) // 2)
    caso(
        "divisao",
        [reais[6], *fillers],
        [
            _refazer(
                reais[6],
                titulo=transplantes[2].titulo,
                corpo=". ".join(sentencas[:metade]) + ".",
                ordem=0,
            ),
            _refazer(
                reais[6],
                titulo=transplantes[3].titulo,
                corpo=". ".join(sentencas[metade:]),
                ordem=1,
            ),
            *[_refazer(f) for f in fillers],
        ],
        {reais[6].titulo: "dividido"},
    )

    # reordenação registra delta_ordem
    casamentos = casar_fatores(
        list(fillers), [_refazer(f, ordem=9 - i) for i, f in enumerate(fillers)]
    )
    if not any(c.status == "inalterado" and c.delta_ordem not in (None, 0) for c in casamentos):
        falhas.append("reordenacao: delta_ordem não registrado")

    for falha in falhas:
        print(f"  MATCHER: {falha}")
    if not falhas:
        print("  matcher sintetico: 5 cenarios OK (100%)")
    return not falhas


def gate_pares_reais() -> bool:
    ok = True
    for rotulo in ("2024_2025", "2022_2023"):
        golden = json.loads((GOLDEN / f"par_{rotulo}.esperado.json").read_text(encoding="utf-8"))
        nome_a, nome_b = golden["arquivos"]
        casamentos = casar_fatores(_fatores(nome_a), _fatores(nome_b))
        contagens: dict[str, int] = {}
        for c in casamentos:
            contagens[c.status] = contagens.get(c.status, 0) + 1
        if contagens != golden["contagens"]:
            ok = False
            print(f"  PAR {rotulo}: contagens divergiram: {contagens} != {golden['contagens']}")
            continue
        detectados = {
            (c.fator_b.titulo if c.fator_b else (c.fator_a.titulo if c.fator_a else ""))
            for c in casamentos
            if c.status in ("alterado", "novo", "removido")
        }
        perdidos = [m for m in golden["materiais_anotados"] if m not in detectados]
        if perdidos:
            ok = False
            print(f"  PAR {rotulo}: materiais anotados FORA do detectado: {perdidos}")
        falsos_orfaos = contagens.get("novo", 0) + contagens.get("removido", 0)
        if rotulo == "2022_2023" and falsos_orfaos:
            ok = False
            print(f"  PAR {rotulo}: {falsos_orfaos} novo/removido na fronteira (esperado 0)")
        print(f"  par {rotulo}: {contagens} OK")
    return ok


def relatorio_llm(modelo: str) -> None:
    """Relatório (não bloqueante sem materiais anotados): classifica os alterados."""
    import anthropic

    from core.config import Settings
    from signals.computar_diff_fre import chamador_classificacao, montar_prompt_classificacao

    settings = Settings()
    if not settings.anthropic_api_key:
        print("  llm: ANTHROPIC_API_KEY ausente - relatório pulado")
        return
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    fabrica = chamador_classificacao(cliente, modelo)
    casamentos = casar_fatores(
        _fatores("fre_41_direcional_2024.pdf"), _fatores("fre_41_direcional_2025v3.pdf")
    )
    alterados = [c for c in casamentos if c.status == "alterado" and c.hunks]
    contagem = {"material": 0, "redacional": 0}
    tokens = [0, 0]
    for c in alterados:
        assert c.fator_a is not None
        assert c.fator_b is not None
        prompt = montar_prompt_classificacao(c.fator_a.titulo, c.fator_b.titulo, c.hunks or {})
        resposta = fabrica("eval", prompt)()
        contagem[resposta.resposta.classificacao.value] += 1
        tokens[0] += resposta.tokens_entrada
        tokens[1] += resposta.tokens_saida
    print(
        f"  llm ({modelo}): {len(alterados)} alterados -> {contagem} | "
        f"tokens {tokens[0]}/{tokens[1]} (anotação humana: 0 materiais - divergências "
        "de 'material' aqui são superalerta a vigiar, não bloqueio)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Eval do diff FRE (3 gates §7.1)")
    parser.add_argument("--com-llm", action="store_true")
    args = parser.parse_args()

    print("GATE 1 - segmentacao")
    g1 = gate_segmentacao()
    print("GATE 2 - matcher sintetico")
    g2 = gate_matcher_sintetico()
    print("GATE 3 - pares reais anotados")
    g3 = gate_pares_reais()

    if args.com_llm:
        from core.config import Settings

        print("RELATORIO - classificacao LLM")
        relatorio_llm(Settings().extraction_modelo)

    aprovado = g1 and g2 and g3
    print(f"\nGATE: {'APROVADO' if aprovado else 'REPROVADO'}")
    return 0 if aprovado else 1


if __name__ == "__main__":
    sys.exit(main())
