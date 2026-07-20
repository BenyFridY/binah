"""Job do diff FRE (ciclo 9.2): pares ano→ano+1, casamento, LLM e red flags.

Fluxo por par (empresa, ano_a→ano_b, última versão PARSEADA de cada ano):
1. Carrega os fatores dos dois lados (parser vigente) e roda o matcher
   determinístico (`signals/diff_fre.py`). Lado sem fatores = par em
   QUARENTENA — sem casamentos, sem flags, nunca red flag fantasma.
2. **LLM só nos `alterado` textuais** ({classificacao material|redacional,
   justificativa}); a EVIDÊNCIA vem dos hunks por CÓDIGO (primeira sentença
   adicionada/removida) — o LLM nunca cita, logo não há citação a validar
   (simplificação registrada sobre o plano). **Cache por (hash_a, hash_b,
   prompt)**: reapresentação re-executa o par mas não re-paga a mesma mudança.
3. Red flag `MUDANCA_FATOR_RISCO` POR REGRA para `novo` e `removido`
   (§13.1 literal: "fator novo OU materialmente alterado") e por
   materialidade para `alterado`. Referência estável =
   "{ano_a}->{ano_b}:{hash_mascarado[:16]}" (nunca o título).
4. Recompute: a chave do par registra doc+versão dos DOIS lados — versão nova
   re-executa (upsert) e casamentos/flags não regenerados são
   soft-supersedidos (nada é deletado).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import Company, FreDoc, FreFator, FreFatorCasamento, FreParDiff, RedFlag
from extraction.extrair_fatos_relevantes import PRECOS_USD_POR_MTOKEN
from extraction.schemas import ClassificacaoMudancaFator
from ingestion.pipeline import registrar_carta_dlq, registrar_execucao, resolver_carta_dlq
from parsing.parse_fre import SECAO_41, VERSAO_SEGMENTADOR
from parsing.pdf import versao_parser
from signals.diff_fre import MATCHER_VERSAO, Casamento, FatorEntrada, casar_fatores

JOB_DIFF_FRE = "diff_fre"
TENTATIVAS_CLASSIFICACAO = 2  # §14: retry 1x -> carta
VERSAO_DIFF = "fre-diff-v1"
VERSAO_PROMPT_CLASSIFICACAO = "fre-class-v1"
MAX_TOKENS_CLASSIFICACAO = 8192
SEVERIDADE_MUDANCA_FATOR = "media"
DESBALANCEIO_MAXIMO = 0.4

PROMPT_CLASSIFICACAO_V1 = (
    "Você é analista de risco de um buy-side que monitora empresas da B3. Um "
    "fator de risco do Formulário de Referência foi ALTERADO entre dois anos; "
    "o diff determinístico já isolou as sentenças mudadas. Classifique a "
    "mudança:\n"
    "- material: muda a substância do risco (evento novo, escopo maior/menor, "
    "quantificação nova relevante, admissão de ocorrência)\n"
    "- redacional: reescrita/estilo/reordenação sem mudar a substância\n"
    "Responda APENAS no schema pedido, com justificativa curta em português."
)


@dataclass(frozen=True)
class RespostaClassificacaoComUso:
    """Saída estruturada + tokens reais (padrão RespostaCallComUso da Etapa 8)."""

    resposta: ClassificacaoMudancaFator
    tokens_entrada: int
    tokens_saida: int


FabricaChamador = Callable[[str, str], Callable[[], RespostaClassificacaoComUso]]


def versao_pipeline_diff(modelo: str) -> str:
    return f"{VERSAO_DIFF}/{modelo}"


def _custo_usd(modelo: str, tokens_entrada: int, tokens_saida: int) -> Decimal:
    precos = PRECOS_USD_POR_MTOKEN.get(modelo)
    if precos is None:
        return Decimal(0)
    entrada, saida = precos
    return (tokens_entrada * entrada + tokens_saida * saida) / Decimal(1_000_000)


def montar_prompt_classificacao(titulo_a: str, titulo_b: str, hunks: dict[str, list[str]]) -> str:
    removidas = "\n".join(f"- {s}" for s in hunks.get("removidas", [])) or "(nenhuma)"
    adicionadas = "\n".join(f"- {s}" for s in hunks.get("adicionadas", [])) or "(nenhuma)"
    return (
        f"TÍTULO (ano anterior): {titulo_a}\n"
        f"TÍTULO (ano novo): {titulo_b}\n\n"
        f"SENTENÇAS REMOVIDAS:\n{removidas}\n\n"
        f"SENTENÇAS ADICIONADAS:\n{adicionadas}"
    )


def chamador_classificacao(cliente: Any, modelo: str) -> FabricaChamador:
    """Fábrica de produção: messages.parse com schema estrito (padrão Etapa 6)."""

    def fabrica(chave: str, prompt: str) -> Callable[[], RespostaClassificacaoComUso]:
        def chamada() -> RespostaClassificacaoComUso:
            resposta = cliente.messages.parse(
                model=modelo,
                max_tokens=MAX_TOKENS_CLASSIFICACAO,
                system=PROMPT_CLASSIFICACAO_V1,
                messages=[{"role": "user", "content": prompt}],
                output_format=ClassificacaoMudancaFator,
            )
            if resposta.parsed_output is None:
                msg = f"classificação sem saída estruturada ({chave})"
                raise ValueError(msg)
            return RespostaClassificacaoComUso(
                resposta=resposta.parsed_output,
                tokens_entrada=resposta.usage.input_tokens,
                tokens_saida=resposta.usage.output_tokens,
            )

        return chamada

    return fabrica


@dataclass(frozen=True)
class ResultadoDiffFre:
    pares: int
    casamentos: int
    chamadas_llm: int
    flags: int
    quarentenas: int
    superseded: int
    custo: Decimal


@dataclass(frozen=True)
class _ParPendente:
    company: Company
    ano_a: int
    ano_b: int
    doc_a: FreDoc
    doc_b: FreDoc


def _ultima_versao_por_ano(docs: list[FreDoc]) -> dict[int, FreDoc]:
    por_ano: dict[int, FreDoc] = {}
    for doc in docs:
        ano = doc.dt_refer.year
        atual = por_ano.get(ano)
        if atual is None or doc.versao > atual.versao:
            por_ano[ano] = doc
    return por_ano


def _pares_pendentes(
    sessao: Session, versao_pipeline: str, reprocessar_falhas: bool = False
) -> list[_ParPendente]:
    from core.models import DeadLetter

    # gate de DLQ (mesma disciplina do parse_fre): um par que já falhou tem carta
    # aberta e NÃO re-executa — senão o LLM é re-pago a cada rodada (§18).
    cartas_abertas: set[str] = set()
    if not reprocessar_falhas:
        cartas_abertas = {
            ref
            for (ref,) in sessao.execute(
                sa.select(DeadLetter.referencia).where(
                    DeadLetter.job == JOB_DIFF_FRE,
                    DeadLetter.resolvido_em.is_(None),
                )
            ).all()
        }
    docs = list(
        sessao.execute(
            sa.select(FreDoc).where(FreDoc.status == "parseado").order_by(FreDoc.id_doc)
        ).scalars()
    )
    companies = {
        c.id: c
        for c in sessao.execute(
            sa.select(Company).where(Company.id.in_({d.company_id for d in docs}))
        ).scalars()
    }
    vigentes = {
        (p.company_id, p.ano_a, p.ano_b): p
        for p in sessao.execute(
            sa.select(FreParDiff).where(
                FreParDiff.versao_pipeline == versao_pipeline,
                FreParDiff.vigente.is_(True),
            )
        ).scalars()
    }

    pares: list[_ParPendente] = []
    por_company: dict[int, list[FreDoc]] = {}
    for doc in docs:
        por_company.setdefault(doc.company_id, []).append(doc)
    for company_id, docs_da_empresa in sorted(por_company.items()):
        por_ano = _ultima_versao_por_ano(docs_da_empresa)
        for ano in sorted(por_ano):
            if ano + 1 not in por_ano:
                continue
            referencia = f"{companies[company_id].codigo_cvm}:{ano}->{ano + 1}"
            if referencia in cartas_abertas:
                continue  # par na DLQ: não re-executa (não re-paga o LLM)
            doc_a, doc_b = por_ano[ano], por_ano[ano + 1]
            existente = vigentes.get((company_id, ano, ano + 1))
            if (
                existente is not None
                and existente.fre_doc_a_id == doc_a.id
                and existente.fre_doc_b_id == doc_b.id
            ):
                continue  # par já computado com as MESMAS versões
            pares.append(
                _ParPendente(
                    company=companies[company_id],
                    ano_a=ano,
                    ano_b=ano + 1,
                    doc_a=doc_a,
                    doc_b=doc_b,
                )
            )
    return pares


def _fatores_do_doc(sessao: Session, fre_doc_id: int, parser_versao: str) -> list[FatorEntrada]:
    linhas = sessao.execute(
        sa.select(FreFator)
        .where(
            FreFator.fre_doc_id == fre_doc_id,
            FreFator.secao == SECAO_41,
            FreFator.bucket == "fator",
            # versão COMPLETA (lib+segmentador), igualdade exata: o diff nunca lê
            # fatores de uma segmentação aposentada (mesma lição do gate de parse).
            FreFator.parser_versao == parser_versao,
        )
        .order_by(FreFator.ordem)
    ).scalars()
    return [
        FatorEntrada(
            id=f.id,
            categoria=f.categoria,
            titulo=f.titulo or "",
            corpo=f.corpo,
            hash=f.hash,
            hash_mascarado=f.hash_mascarado,
            ordem=f.ordem,
        )
        for f in linhas
    ]


def _classificacao_em_cache(sessao: Session, hash_a: str, hash_b: str) -> tuple[str, str] | None:
    """Reusa classificação já paga para o MESMO par de conteúdos + prompt."""
    fator_a = sa.orm.aliased(FreFator)
    fator_b = sa.orm.aliased(FreFator)
    linha = sessao.execute(
        sa.select(FreFatorCasamento.classificacao, FreFatorCasamento.justificativa)
        .join(fator_a, fator_a.id == FreFatorCasamento.fator_a_id)
        .join(fator_b, fator_b.id == FreFatorCasamento.fator_b_id)
        .where(
            FreFatorCasamento.llm_prompt_versao == VERSAO_PROMPT_CLASSIFICACAO,
            FreFatorCasamento.classificacao.is_not(None),
            fator_a.hash == hash_a,
            fator_b.hash == hash_b,
        )
        .limit(1)
    ).first()
    if linha is None:
        return None
    return str(linha.classificacao), str(linha.justificativa or "")


def _primeira_sentenca(texto: str) -> str:
    limpo = " ".join(texto.split())
    for fim in (". ", "! ", "? "):
        idx = limpo.find(fim)
        if idx > 40:
            return limpo[: idx + 1]
    return limpo[:280]


def _trecho_da_flag(casamento: Casamento) -> str:
    if casamento.hunks:
        lados = casamento.hunks.get("adicionadas") or casamento.hunks.get("removidas")
        if lados:
            return lados[0][:500]
    alvo = casamento.fator_b or casamento.fator_a
    return _primeira_sentenca(alvo.corpo) if alvo is not None else ""


def executar_diff_fre(
    engine: sa.Engine,
    *,
    modelo: str,
    fabrica_chamador: FabricaChamador,
    limite: int | None = None,
    reprocessar_falhas: bool = False,
) -> ResultadoDiffFre:
    """Computa os pares pendentes (idempotente; custo só nas mudanças novas)."""
    versao = versao_pipeline_diff(modelo)
    parser_versao = f"{versao_parser('pymupdf4llm')}+{VERSAO_SEGMENTADOR}"
    agora = datetime.now(tz=UTC)
    totais = {"pares": 0, "casamentos": 0, "llm": 0, "flags": 0, "quarentenas": 0, "superseded": 0}
    custo = Decimal(0)

    with registrar_execucao(engine, JOB_DIFF_FRE) as execucao:
        with Session(engine) as sessao:
            pendentes = _pares_pendentes(sessao, versao, reprocessar_falhas)

        erros: dict[str, Any] = {}
        for par in pendentes[:limite]:
            ref_dlq = f"{par.company.codigo_cvm}:{par.ano_a}->{par.ano_b}"
            try:
                with Session(engine) as sessao, sessao.begin():
                    lado_a = _fatores_do_doc(sessao, par.doc_a.id, parser_versao)
                    lado_b = _fatores_do_doc(sessao, par.doc_b.id, parser_versao)

                    motivo = None
                    if not lado_a or not lado_b:
                        motivo = f"lado sem fatores (a={len(lado_a)}, b={len(lado_b)})"
                    elif (
                        abs(len(lado_a) - len(lado_b)) / max(len(lado_a), len(lado_b))
                        > DESBALANCEIO_MAXIMO
                    ):
                        # sub-segmentação de um lado geraria dezenas de 'removidos'
                        # falsos (caso real: GMAT 2025 rendeu 31 fatores vs 65 em
                        # 2024 por negrito parcial no PDF) — melhor calar
                        motivo = (
                            f"desbalanceio suspeito de segmentação:"
                            f" a={len(lado_a)}, b={len(lado_b)}"
                        )
                    quarentena = motivo is not None
                    status_par = "quarentena" if quarentena else "ok"
                    casamentos = [] if quarentena else casar_fatores(lado_a, lado_b)

                    valores_par = {
                        "fre_doc_a_id": par.doc_a.id,
                        "fre_doc_b_id": par.doc_b.id,
                        "versao_a": par.doc_a.versao,
                        "versao_b": par.doc_b.versao,
                        "parser_versao": parser_versao,
                        "matcher_versao": MATCHER_VERSAO,
                        "status": status_par,
                        "motivo_quarentena": motivo,
                        "contadores": None,
                        "vigente": True,
                        "superseded_em": None,
                    }
                    linha_par = sessao.execute(
                        insert(FreParDiff)
                        .values(
                            company_id=par.company.id,
                            ano_a=par.ano_a,
                            ano_b=par.ano_b,
                            versao_pipeline=versao,
                            criado_em=agora,
                            **valores_par,
                        )
                        .on_conflict_do_update(
                            index_elements=["company_id", "ano_a", "ano_b", "versao_pipeline"],
                            set_=valores_par,
                        )
                        .returning(FreParDiff.id)
                    )
                    par_id = linha_par.scalar_one()
                    totais["pares"] += 1
                    if quarentena:
                        totais["quarentenas"] += 1
                        erros.setdefault("quarentenas", []).append(
                            {
                                "empresa": par.company.nome_pregao,
                                "par": f"{par.ano_a}->{par.ano_b}",
                                "motivo": motivo,
                            }
                        )

                    contadores: dict[str, int] = {}
                    vivos_casamento: set[tuple[int, int | None, int | None]] = set()
                    flags_escritas: set[str] = set()
                    for casamento in casamentos:
                        contadores[casamento.status] = contadores.get(casamento.status, 0) + 1
                        classificacao: str | None = None
                        justificativa: str | None = None
                        prompt_usado: str | None = None
                        if casamento.status == "alterado" and casamento.hunks is not None:
                            assert casamento.fator_a is not None
                            assert casamento.fator_b is not None
                            cache = _classificacao_em_cache(
                                sessao, casamento.fator_a.hash, casamento.fator_b.hash
                            )
                            if cache is not None:
                                classificacao, justificativa = cache
                            else:
                                prompt = montar_prompt_classificacao(
                                    casamento.fator_a.titulo,
                                    casamento.fator_b.titulo,
                                    casamento.hunks,
                                )
                                chave = f"{par.company.codigo_cvm}:{par.ano_a}->{par.ano_b}"
                                ultima_falha: Exception | None = None
                                for _tentativa in range(TENTATIVAS_CLASSIFICACAO):
                                    try:
                                        resposta = fabrica_chamador(chave, prompt)()
                                        break
                                    except Exception as exc:  # truncamento/JSON inválido reais
                                        ultima_falha = exc
                                else:
                                    raise ultima_falha  # type: ignore[misc]
                                classificacao = resposta.resposta.classificacao.value
                                justificativa = resposta.resposta.justificativa
                                custo += _custo_usd(
                                    modelo, resposta.tokens_entrada, resposta.tokens_saida
                                )
                                totais["llm"] += 1
                            prompt_usado = VERSAO_PROMPT_CLASSIFICACAO

                        chave_casamento = (
                            par_id,
                            casamento.fator_a.id if casamento.fator_a else None,
                            casamento.fator_b.id if casamento.fator_b else None,
                        )
                        vivos_casamento.add(chave_casamento)
                        valores_casamento = {
                            "status": casamento.status,
                            "metodo": casamento.metodo,
                            "score": casamento.score,
                            "delta_ordem": casamento.delta_ordem,
                            "mudanca_categoria": casamento.mudanca_categoria,
                            "classificacao": classificacao,
                            "justificativa": justificativa,
                            "hunks": casamento.hunks,
                            "llm_prompt_versao": prompt_usado,
                            "vigente": True,
                            "superseded_em": None,
                        }
                        sessao.execute(
                            insert(FreFatorCasamento)
                            .values(
                                par_id=par_id,
                                fator_a_id=chave_casamento[1],
                                fator_b_id=chave_casamento[2],
                                criado_em=agora,
                                **valores_casamento,
                            )
                            .on_conflict_do_update(
                                index_elements=["par_id", "fator_a_id", "fator_b_id"],
                                set_=valores_casamento,
                            )
                        )
                        totais["casamentos"] += 1

                        # red flag POR REGRA (novo/removido) e por materialidade
                        abre_flag = casamento.status in ("novo", "removido") or (
                            casamento.status == "alterado" and classificacao == "material"
                        )
                        if abre_flag:
                            lado = casamento.fator_b or casamento.fator_a
                            assert lado is not None
                            referencia = f"{par.ano_a}->{par.ano_b}:{lado.hash_mascarado[:16]}"
                            origem = par.doc_b.id if casamento.fator_b is not None else par.doc_a.id
                            valores_flag = {
                                "severidade": SEVERIDADE_MUDANCA_FATOR,
                                "fre_doc_origem_id": origem,
                                "trecho": _trecho_da_flag(casamento),
                                "ativa": True,
                                "periodo_abertura": str(par.ano_b),
                                "vigente": True,
                                "superseded_em": None,
                            }
                            sessao.execute(
                                insert(RedFlag)
                                .values(
                                    company_id=par.company.id,
                                    tipo="mudanca_fator_risco",
                                    referencia=referencia,
                                    versao_pipeline=versao,
                                    criado_em=agora,
                                    **valores_flag,
                                )
                                .on_conflict_do_update(
                                    index_elements=[
                                        "company_id",
                                        "tipo",
                                        "referencia",
                                        "versao_pipeline",
                                    ],
                                    set_=valores_flag,
                                )
                            )
                            flags_escritas.add(referencia)
                            totais["flags"] += 1

                    # soft-supersede DENTRO do par recomputado
                    prefixo = f"{par.ano_a}->{par.ano_b}:"
                    for linha in sessao.execute(
                        sa.select(FreFatorCasamento).where(
                            FreFatorCasamento.par_id == par_id,
                            FreFatorCasamento.vigente.is_(True),
                        )
                    ).scalars():
                        if (
                            linha.par_id,
                            linha.fator_a_id,
                            linha.fator_b_id,
                        ) not in vivos_casamento:
                            linha.vigente = False
                            linha.superseded_em = agora
                            totais["superseded"] += 1
                    for flag in sessao.execute(
                        sa.select(RedFlag).where(
                            RedFlag.company_id == par.company.id,
                            RedFlag.tipo == "mudanca_fator_risco",
                            RedFlag.versao_pipeline == versao,
                            RedFlag.vigente.is_(True),
                            RedFlag.referencia.like(f"{prefixo}%"),
                        )
                    ).scalars():
                        if flag.referencia not in flags_escritas:
                            flag.vigente = False
                            flag.superseded_em = agora
                            totais["superseded"] += 1

                    sessao.execute(
                        sa.update(FreParDiff)
                        .where(FreParDiff.id == par_id)
                        .values(contadores=contadores or None)
                    )
                    resolver_carta_dlq(sessao, JOB_DIFF_FRE, ref_dlq)  # sucesso fecha a carta

            except Exception as exc:  # falha isolada vira carta; o lote segue (§18)
                totais["falhas_par"] = totais.get("falhas_par", 0) + 1
                with Session(engine) as sessao_dlq, sessao_dlq.begin():
                    registrar_carta_dlq(sessao_dlq, JOB_DIFF_FRE, ref_dlq, repr(exc))

        if totais.get("falhas_par"):
            erros["pares_com_falha"] = totais["falhas_par"]
        execucao.docs_processados = totais["pares"]
        execucao.custo_llm = custo
        execucao.erros = erros or None

    return ResultadoDiffFre(
        pares=totais["pares"],
        casamentos=totais["casamentos"],
        chamadas_llm=totais["llm"],
        flags=totais["flags"],
        quarentenas=totais["quarentenas"],
        superseded=totais["superseded"],
        custo=custo,
    )


def main() -> int:
    import anthropic

    parser = argparse.ArgumentParser(description="Diff de fatores de risco FRE ano vs ano")
    parser.add_argument("--limite", type=int, default=None)
    parser.add_argument("--reprocessar-falhas", action="store_true")
    args = parser.parse_args()

    settings = Settings()
    if not settings.anthropic_api_key:
        print("ANTHROPIC_API_KEY ausente no .env")
        return 1
    engine = sa.create_engine(settings.database_url)
    cliente = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    resultado = executar_diff_fre(
        engine,
        modelo=settings.extraction_modelo,
        fabrica_chamador=chamador_classificacao(cliente, settings.extraction_modelo),
        limite=args.limite,
        reprocessar_falhas=args.reprocessar_falhas,
    )
    print(
        f"diff_fre: {resultado.pares} pares ({resultado.quarentenas} quarentenas) | "
        f"{resultado.casamentos} casamentos | {resultado.chamadas_llm} chamadas LLM | "
        f"{resultado.flags} red flags | superseded {resultado.superseded} | "
        f"custo US$ {resultado.custo:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
