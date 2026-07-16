"""Job da Etapa 10: sinais (Etapas 6-9) → alerts em `pendente_revisao` (§13.2).

Motor 100% determinístico (§14): as regras leem os sinais vigentes, o texto é
template e a evidência é copiada por código. O job SÓ INSERE — alerta é ledger
point-in-time: a UNIQUE (company, tipo, referencia) sem versão implementa o
cooldown (§13.2) e garante que recompute/re-régua de sinal não re-alerta.

Corte do go-live (decisão do Beny, 2026-07-14): só sinal com tempo-de-mundo
>= corte vira alerta; `--desde` abre janela histórica marcada em
detalhe.historico (calibração/demo). `--dry-run` conta sem gravar.

Ordem de orquestração: rodar APÓS extração do dia + computar_sinais +
computar_diff_fre (cron → Dagster no deploy, §6).

Uso:
    uv run python -m alerts.gerar_alertas [--dry-run] [--desde 2025-01-01]
        [--corte 2026-07-14] [--limite N]
"""

import argparse
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from alerts.regras import (
    CandidatoAlerta,
    FalhaCandidato,
    Versoes,
    candidatos_fato_relevante,
    candidatos_promessa_abandonada,
    candidatos_red_flag_nova,
    candidatos_tom_drift,
)
from core.config import Settings
from core.models import Alert
from extraction.fato_relevante import versao_pipeline as versao_pipeline_fr
from extraction.guidance import versao_pipeline_guidance
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from signals.computar_diff_fre import versao_pipeline_diff
from signals.computar_sinais import VERSAO_FONTE_PADRAO, versao_pipeline_sinais
from signals.identidade import carregar_seed_speakers

JOB_ALERTAS = "gerar_alertas"
VERSAO_ALERTAS = "alertas-v1"
STATUS_INICIAL = "pendente_revisao"
# Tripwire de régua doida (§13.2 [ABERTO] fica p/ Etapa 11): uma run que crie
# mais que isto é anômala — vira aviso em pipeline_runs.erros, nunca silêncio.
TRIPWIRE_CRIADOS = 50


@dataclass(frozen=True)
class ResultadoAlertas:
    candidatos: int
    criados: int
    cooldown: int
    filtrados: int
    historico: int
    falhas: int
    versao_nao_configurada: int
    por_tipo: dict[str, int] = field(default_factory=dict)
    dry_run: bool = False


def versoes_padrao(modelo: str) -> Versoes:
    """Réguas vigentes importadas dos produtores (fonte única, §7.4)."""
    versao_seed, _seed = carregar_seed_speakers()
    return Versoes(
        sinais=versao_pipeline_sinais(VERSAO_FONTE_PADRAO, versao_seed),
        fonte=VERSAO_FONTE_PADRAO,
        diff=versao_pipeline_diff(modelo),
        fr=versao_pipeline_fr(modelo),
        guidance=versao_pipeline_guidance(modelo),
    )


def executar_gerar_alertas(
    engine: sa.Engine,
    *,
    corte: date,
    desde: date | None = None,
    dry_run: bool = False,
    modelo: str = "claude-sonnet-5",
    versoes: Versoes | None = None,
    limite: int | None = None,
) -> ResultadoAlertas:
    versoes = versoes or versoes_padrao(modelo)
    limite_mundo = desde or corte

    with registrar_execucao(engine, JOB_ALERTAS) as execucao:
        with Session(engine) as sessao:
            _versao_seed, seed = carregar_seed_speakers()
            r1, falhas1 = candidatos_tom_drift(sessao, versoes, seed)
            r2, falhas2 = candidatos_promessa_abandonada(sessao, versoes)
            r3, falhas3, nao_configuradas = candidatos_red_flag_nova(sessao, versoes)
            r4, falhas4 = candidatos_fato_relevante(sessao, versoes)
        todos: list[CandidatoAlerta] = [*r1, *r2, *r3, *r4]
        falhas: list[FalhaCandidato] = [*falhas1, *falhas2, *falhas3, *falhas4]

        dentro = [c for c in todos if c.dentro(limite_mundo)]
        filtrados = len(todos) - len(dentro)
        dentro.sort(key=lambda c: (c.company_id, c.tipo, c.referencia))
        if limite is not None:
            dentro = dentro[:limite]

        criados = cooldown = historico_n = 0
        por_tipo: dict[str, int] = {}
        agora = datetime.now(tz=UTC)
        if dry_run:
            historico_n = sum(1 for c in dentro if not c.dentro(corte))
            for candidato in dentro:
                por_tipo[candidato.tipo] = por_tipo.get(candidato.tipo, 0) + 1
        else:
            for candidato in dentro:
                historico = not candidato.dentro(corte)
                detalhe = dict(candidato.detalhe)
                if historico:
                    detalhe["historico"] = True
                try:
                    with Session(engine) as sessao, sessao.begin():
                        resultado = sessao.execute(
                            insert(Alert)
                            .values(
                                company_id=candidato.company_id,
                                tipo=candidato.tipo,
                                severidade=candidato.severidade,
                                titulo=candidato.titulo,
                                corpo=candidato.corpo,
                                evidencias=candidato.evidencias,
                                referencia=candidato.referencia,
                                status=STATUS_INICIAL,
                                detalhe=detalhe,
                                data_evento=candidato.data_mundo,
                                criado_em=agora,
                                versao_pipeline=VERSAO_ALERTAS,
                            )
                            .on_conflict_do_nothing(
                                index_elements=["company_id", "tipo", "referencia"]
                            )
                            # RETURNING decide criado vs cooldown: o rowcount
                            # deste caminho ORM mente em ON CONFLICT.
                            .returning(Alert.id)
                        )
                        if resultado.scalar_one_or_none() is not None:
                            criados += 1
                            historico_n += historico
                            por_tipo[candidato.tipo] = por_tipo.get(candidato.tipo, 0) + 1
                            resolver_carta_dlq(sessao, JOB_ALERTAS, candidato.chave_dlq)
                        else:
                            cooldown += 1
                except Exception as exc:  # falha isolada não derruba o lote
                    falhas.append(
                        FalhaCandidato(
                            candidato.tipo,
                            candidato.codigo_cvm,
                            candidato.referencia,
                            repr(exc),
                        )
                    )
            for falha in falhas:
                with Session(engine) as sessao, sessao.begin():
                    registrar_carta_dlq(sessao, JOB_ALERTAS, falha.chave_dlq, falha.erro)

        erros: dict[str, object] = {}
        if falhas:
            erros["falhas"] = {f.chave_dlq: f.erro for f in falhas}
        if nao_configuradas:
            erros["versao_nao_configurada"] = nao_configuradas
        if criados > TRIPWIRE_CRIADOS:
            erros["tripwire_criados"] = criados
        if dry_run:
            erros["dry_run"] = True
        execucao.docs_processados = criados
        execucao.custo_llm = Decimal(0)
        execucao.erros = erros or None

    return ResultadoAlertas(
        candidatos=len(dentro),
        criados=criados,
        cooldown=cooldown,
        filtrados=filtrados,
        historico=historico_n,
        falhas=len(falhas),
        versao_nao_configurada=nao_configuradas,
        por_tipo=por_tipo,
        dry_run=dry_run,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Motor de alertas §13.2 (Etapa 10)")
    parser.add_argument("--dry-run", action="store_true", help="conta candidatos sem gravar")
    parser.add_argument(
        "--desde",
        type=date.fromisoformat,
        default=None,
        help="janela histórica (marcada detalhe.historico) a partir desta data",
    )
    parser.add_argument(
        "--corte", type=date.fromisoformat, default=None, help="override do corte do go-live"
    )
    parser.add_argument("--limite", type=int, default=None, help="máximo de alertas na run")
    args = parser.parse_args()

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    resultado = executar_gerar_alertas(
        engine,
        corte=args.corte or settings.alerts_corte,
        desde=args.desde,
        dry_run=args.dry_run,
        modelo=settings.extraction_modelo,
        limite=args.limite,
    )
    modo = " (dry-run)" if resultado.dry_run else ""
    print(
        f"gerar_alertas{modo}: {resultado.candidatos} candidatos | "
        f"{resultado.criados} criados | {resultado.cooldown} cooldown | "
        f"{resultado.filtrados} filtrados pelo corte | {resultado.historico} históricos | "
        f"{resultado.falhas} falhas (dlq) | "
        f"{resultado.versao_nao_configurada} de versão não configurada | "
        f"por tipo: {resultado.por_tipo}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
