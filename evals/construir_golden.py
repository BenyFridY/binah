"""Constrói o golden dataset (§7.1) por SNAPSHOT da produção já validada.

O golden NÃO é anotado à mão item a item: os lotes de extração que o Beny já
revisou (guidance, fato relevante, calls) são a baseline correta. Este builder
puxa essas saídas do banco e grava os pares do golden como JSON versionado e
**self-contained** (o eval roda no CI sem tocar no banco). O eval é então o que
o §7.1 pede: teste de REGRESSÃO — trava a baseline e acusa quando um prompt/
modelo/schema novo faz a saída derivar.

Rodar (dev, contra o banco de produção; regrava os arquivos versionados):

    uv run python -m evals.construir_golden --guidance

Cada saída carrega proveniência (`fonte`): a versão de pipeline que a produziu.
Corrigir um caso individual = editar o `.esperado.json` à mão (raro, documentado
na própria proveniência); o builder não sobrescreve o que já existe sem --forcar.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, Document, Extraction, Promise, PromiseTarget
from extraction.fato_relevante import SCHEMA_TYPE_FR
from extraction.fato_relevante import versao_pipeline as versao_pipeline_fr
from extraction.guidance import versao_pipeline_guidance
from parsing.textos import texto_vigente

GOLDEN = Path(__file__).parent / "golden"

# Células (tipo_evento, materialidade) a cobrir no golden de FR, em ordem de
# prioridade — os raros e de alta severidade primeiro (auditor, RJ). A escolha é
# das CÉLULAS (design da cobertura §13), não das respostas: o "esperado" sai da
# extração de produção validada. Célula sem documento é pulada.
_FR_CELULAS = (
    ("auditor", "alta"),
    # rj já coberto pelo golden original (Cosan 1488759); o 1º snapshot de rj
    # (CVC 1055248) era instável e provável erro de rótulo — a CVC renegociou
    # dívida, não entrou em recuperação judicial. Célula omitida de propósito.
    ("investigacao", "alta"),
    ("investigacao", "media"),
    ("executivo", "alta"),
    ("executivo", "media"),
    ("guidance", "alta"),
    ("guidance", "media"),
    ("ma", "media"),
    ("ma", "baixa"),
    ("outro", "alta"),
    ("outro", "media"),
)

# nao_mapeavel instrutivos a incluir junto dos mapeáveis (cobrem as decisões de
# rejeição do prompt v3): WEG "margens próximas à média" (sem número), Iguatemi
# "crescimento de renda" (métrica de segmento/ambígua), Iguatemi alavancagem
# (exemplo hipotético). Os mapeáveis entram todos automaticamente.
_GUIDANCE_NAO_MAPEAVEL = (369, 405, 379)


def _escrever(caminho: Path, dado: dict[str, Any], forcar: bool) -> str:
    if caminho.exists() and not forcar:
        return "mantido"
    caminho.write_text(json.dumps(dado, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return "gravado"


def construir_guidance(engine: sa.Engine, forcar: bool) -> int:
    """Snapshot dos alvos de guidance validados (passada 1, versão vigente)."""
    destino = GOLDEN / "guidance"
    destino.mkdir(parents=True, exist_ok=True)
    versao = versao_pipeline_guidance(Settings().extraction_modelo)
    total = 0
    with Session(engine) as sessao:
        alvos = sessao.execute(
            sa.select(PromiseTarget, Promise, Company)
            .join(Promise, Promise.id == PromiseTarget.promise_id)
            .join(Company, Company.id == Promise.company_id)
            .where(PromiseTarget.passada == 1, PromiseTarget.versao_pipeline == versao)
            .order_by(Promise.id)
        ).all()
    for alvo, promessa, company in alvos:
        conta = alvo.payload["conta_mapeavel"]
        instrutivo = conta != "nao_mapeavel" or promessa.id in _GUIDANCE_NAO_MAPEAVEL
        if not instrutivo:
            continue
        base = destino / str(promessa.id)
        entrada = {
            "promise_id": promessa.id,
            "empresa": company.nome_pregao,
            "codigo_cvm": company.codigo_cvm,
            "periodo_origem": promessa.periodo_origem,
            "metrica": promessa.metrica,
            "prazo_declarado": promessa.prazo_declarado,
            "texto_original": promessa.texto_original,
        }
        esperado = {
            "conta_mapeavel": conta,
            "direcao": alvo.payload.get("direcao"),
            "valor_alvo": alvo.payload.get("valor_alvo"),
            "valor_min": alvo.payload.get("valor_min"),
            "valor_max": alvo.payload.get("valor_max"),
            "unidade": alvo.payload.get("unidade"),
            "periodo_alvo": alvo.payload.get("periodo_alvo"),
            "justificativa": alvo.payload.get("justificativa"),
            "fonte": (
                f"snapshot da produção validada (lote {versao}); baseline de regressão §7.1, "
                "revisável pelo Beny editando este arquivo"
            ),
        }
        _escrever(base.with_suffix(".promessa.json"), entrada, forcar)
        _escrever(base.with_suffix(".esperado.json"), esperado, forcar)
        total += 1
    return total


def construir_fr(engine: sa.Engine, forcar: bool) -> int:
    """Snapshot de FRs de produção validada, cobrindo a taxonomia de tipo_evento
    e os níveis de materialidade (uma célula por vez, determinístico)."""
    destino = GOLDEN / "fato_relevante"
    destino.mkdir(parents=True, exist_ok=True)
    modelo = Settings().extraction_modelo
    versao = versao_pipeline_fr(modelo)
    ja = {int(p.name.split(".")[0]) for p in destino.glob("*.doc.json")}

    por_celula: dict[tuple[str, str], list[tuple[int, int, str, dict[str, Any]]]] = {}
    with Session(engine) as sessao:
        linhas = sessao.execute(
            sa.select(Extraction, Document, Company)
            .join(Document, Document.id == Extraction.document_id)
            .join(Company, Company.id == Document.company_id)
            .where(
                Extraction.schema_type == SCHEMA_TYPE_FR,
                Extraction.passada == 1,
                Extraction.versao_pipeline == versao,
            )
            .order_by(Document.protocolo_enet)
        ).all()
    for extracao, doc, company in linhas:
        if doc.protocolo_enet in ja:
            continue
        payload = extracao.payload
        celula = (payload["tipo_evento"], payload["materialidade"]["nivel"])
        por_celula.setdefault(celula, []).append(
            (doc.protocolo_enet, doc.id, company.nome_pregao, payload)
        )

    escolhidos = [candidatos[0] for celula in _FR_CELULAS if (candidatos := por_celula.get(celula))]
    total = 0
    with engine.begin() as conn:
        for protocolo, doc_id, empresa, payload in escolhidos:
            vigente = texto_vigente(conn, doc_id)
            if vigente is None:
                continue
            base = destino / str(protocolo)
            doc_json = {
                "protocolo_enet": protocolo,
                "empresa": empresa,
                "texto": vigente.texto,
                "paginas": vigente.paginas,
            }
            esperado = {
                "tipo_evento": payload["tipo_evento"],
                "materialidade_nivel": payload["materialidade"]["nivel"],
                "entidades_obrigatorias": payload["entidades"],
                "fonte": (
                    f"snapshot da produção validada (lote {versao}); baseline de regressão §7.1, "
                    "revisável pelo Beny editando este arquivo"
                ),
            }
            _escrever(base.with_suffix(".doc.json"), doc_json, forcar)
            _escrever(base.with_suffix(".esperado.json"), esperado, forcar)
            total += 1
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Snapshot do golden a partir da produção (§7.1)")
    parser.add_argument("--guidance", action="store_true", help="reconstrói o golden de guidance")
    parser.add_argument("--fr", action="store_true", help="amplia o golden de fato relevante")
    parser.add_argument("--forcar", action="store_true", help="sobrescreve arquivos existentes")
    args = parser.parse_args(argv)
    engine = sa.create_engine(Settings().database_url)
    if args.guidance:
        n = construir_guidance(engine, args.forcar)
        print(f"guidance: {n} casos no golden ({GOLDEN / 'guidance'})")
    if args.fr:
        n = construir_fr(engine, args.forcar)
        print(f"fato_relevante: +{n} casos novos no golden ({GOLDEN / 'fato_relevante'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
