"""Tarefa 5b (§16): diff da NOSSA transcrição vs a transcrição oficial humana.

Métrica por alinhamento de tokens em ordem (difflib): `cobertura` = fração
das palavras do oficial que a nossa cobre; `precisao` = fração das nossas
que casam com o oficial. O oficial (MZ/Local Conference Call) é editado —
remove hesitações e corrige concordância — então 100% é impossível por
construção; transcrição fiel exibe cobertura ALTA com sobra de palavras
nossas (as hesitações que o produto QUER preservar, §4.4.1). 1ª medição real
(Iguatemi 3T25, 2026-07-13): 94,7% de cobertura em 12.157 palavras.

CLI:
    uv run python -m evals.diff_transcricao --transcript-id N --url-oficial URL
"""

from __future__ import annotations

import argparse
import difflib
import re
from dataclasses import dataclass

_TOKEN = re.compile(r"[a-zà-ÿ0-9]+")


def _tokens(texto: str) -> list[str]:
    return _TOKEN.findall(texto.lower())


@dataclass(frozen=True)
class MetricasDiff:
    palavras_oficial: int
    palavras_nossa: int
    casadas_em_ordem: int

    @property
    def cobertura(self) -> float:
        return self.casadas_em_ordem / self.palavras_oficial if self.palavras_oficial else 0.0

    @property
    def precisao(self) -> float:
        return self.casadas_em_ordem / self.palavras_nossa if self.palavras_nossa else 0.0


def metricas_diff(texto_oficial: str, texto_nosso: str) -> MetricasDiff:
    """Alinhamento de tokens em ordem — autojunk desligado (transcrições longas
    repetem muito token comum e o autojunk descartaria âncoras legítimas)."""
    oficial, nossa = _tokens(texto_oficial), _tokens(texto_nosso)
    casador = difflib.SequenceMatcher(a=oficial, b=nossa, autojunk=False)
    casadas = sum(bloco.size for bloco in casador.get_matching_blocks())
    return MetricasDiff(
        palavras_oficial=len(oficial), palavras_nossa=len(nossa), casadas_em_ordem=casadas
    )


def maiores_divergencias(
    texto_oficial: str, texto_nosso: str, quantos: int = 5
) -> list[tuple[str, str]]:
    """Os maiores trechos que não casam (oficial, nossa) — inspeção qualitativa."""
    oficial, nossa = _tokens(texto_oficial), _tokens(texto_nosso)
    casador = difflib.SequenceMatcher(a=oficial, b=nossa, autojunk=False)
    diferencas = [
        (i1, i2, j1, j2)
        for op, i1, i2, j1, j2 in casador.get_opcodes()
        if op != "equal" and (i2 - i1) + (j2 - j1) > 8
    ]
    diferencas.sort(key=lambda d: (d[1] - d[0]) + (d[3] - d[2]), reverse=True)
    return [
        (" ".join(oficial[i1:i2]), " ".join(nossa[j1:j2]))
        for i1, i2, j1, j2 in diferencas[:quantos]
    ]


def _texto_pdf_oficial(url: str) -> str:
    import httpx
    import pymupdf

    from ingestion.download_pdfs import USER_AGENT_NAVEGADOR

    with httpx.Client(
        timeout=120, follow_redirects=True, headers={"User-Agent": USER_AGENT_NAVEGADOR}
    ) as cliente:
        resposta = cliente.get(url)
        resposta.raise_for_status()
    if not resposta.content.startswith(b"%PDF"):
        raise ValueError(f"URL não devolveu PDF: {resposta.content[:40]!r}")
    with pymupdf.open(stream=resposta.content, filetype="pdf") as documento:  # type: ignore[no-untyped-call]
        return "\n".join(pagina.get_text() for pagina in documento)


def main() -> int:
    import sqlalchemy as sa

    from core.config import Settings

    parser = argparse.ArgumentParser(description="Diff vs transcrição oficial (tarefa 5b)")
    parser.add_argument("--transcript-id", type=int, required=True)
    parser.add_argument("--url-oficial", required=True, help="PDF oficial (MZ/RI)")
    args = parser.parse_args()

    engine = sa.create_engine(Settings().database_url)
    with engine.connect() as conexao:
        nossa = conexao.execute(
            sa.text("SELECT texto FROM transcripts WHERE id = :id"), {"id": args.transcript_id}
        ).scalar_one()
    oficial = _texto_pdf_oficial(args.url_oficial)

    metricas = metricas_diff(oficial, nossa)
    print(f"palavras no oficial : {metricas.palavras_oficial}")
    print(f"palavras na nossa   : {metricas.palavras_nossa}")
    print(f"casadas em ordem    : {metricas.casadas_em_ordem}")
    print(f"cobertura do oficial: {metricas.cobertura:.1%}")
    print(f"precisão da nossa   : {metricas.precisao:.1%}")
    print("\nmaiores divergências (oficial → nossa):")
    for trecho_oficial, trecho_nosso in maiores_divergencias(oficial, nossa):
        print(f"  oficial: {trecho_oficial[:100]!r}")
        print(f"  nossa  : {trecho_nosso[:100]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
