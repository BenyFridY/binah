"""Coleta dos descontos do Placar Binah (P3.2) — read-model, nunca recomputa sinal.

Lê as MESMAS tabelas persistidas que o dossiê e o motor de alertas, com a
mesma disciplina de régua (vigente + versao_pipeline dos produtores). Não
reusa os geradores de candidatos de alerts/regras porque eles derrubam
candidato sem evidência de e-mail (EloQuebrado) — para o placar, sinal sem
link ainda desconta ponto; esconder seria mentir o score.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from alerts.regras import Versoes
from api import dossie, esquemas
from core.models import (
    Company,
    Document,
    Extraction,
    FreDoc,
    FreParDiff,
    InsiderMove,
    MediaAsset,
    Promise,
    PromiseTarget,
    ToneDrift,
    ToneScore,
    Transcript,
)
from extraction.fato_relevante import SCHEMA_TYPE_FR
from extraction.guidance import SCHEMA_VERSAO_GUIDANCE
from signals.identidade import carregar_seed_speakers
from signals.insiders import MesInsider, resumo_insiders
from signals.placar import (
    CAP_FR_MATERIAIS,
    CAP_INSIDER_MESES,
    JANELA_FR_DIAS,
    PESO_FATOR_RISCO_FRE,
    PESO_FR_MATERIAL,
    PESO_GUIDANCE_ESTOURADA,
    PESO_INSIDER_VENDA,
    PESO_PROMESSA_ABANDONADA,
    PESO_TOM_DRIFT,
    PESOS_RED_FLAG,
    Desconto,
    calcular_placar,
)
from signals.promessas import AUSENCIAS_ABANDONO, MINIMO_PERIODOS_CITADA

_DIMENSAO_HUMANA = {
    "confianca": "confiança",
    "hedging": "hedging",
    "evasao": "evasão",
    "especificidade": "especificidade",
}

NOTA_PLACAR = (
    "O placar começa em 100 e desconta o que fugiu do padrão nos últimos 12 "
    "meses — venda relevante de insider, guidance não cumprida, piora de tom "
    "confirmada, promessa abandonada, red flags — e fatos relevantes "
    "materiais dos últimos 90 dias. Cada peso vem do estudo de evento sobre "
    "o histórico: o que costuma preceder queda anormal desconta mais. O "
    "número é a soma dos descontos listados acima, achado a achado. Atenção "
    "à cobertura: sem calls analisadas, tom e promessas não pontuam — 100 "
    "nesses pilares é ausência de dado, não atestado de saúde."
)


def _descontos_tom(
    sessao: Session, company: Company, versoes: Versoes, hoje: date
) -> list[Desconto]:
    """Um desconto por episódio (período, dimensão) — N speakers não multiplicam."""
    drifts = sessao.execute(
        sa.select(ToneDrift)
        .where(
            ToneDrift.company_id == company.id,
            ToneDrift.confirmado.is_(True),
            ToneDrift.vigente.is_(True),
            ToneDrift.versao_pipeline == versoes.sinais,
            ToneDrift.periodo.is_not(None),
        )
        .order_by(ToneDrift.periodo, ToneDrift.dimensao, ToneDrift.speaker)
    ).scalars()
    episodios: dict[tuple[str, str], list[str]] = {}
    for drift in drifts:
        assert drift.periodo is not None  # garantido pelo filtro
        if dossie._e_recente(drift.periodo, hoje):
            episodios.setdefault((drift.periodo, drift.dimensao), []).append(drift.speaker)
    return [
        Desconto(
            "tom_drift",
            f"piora confirmada de {_DIMENSAO_HUMANA.get(dimensao, dimensao)} na call de "
            f"{periodo} ({', '.join(speakers)})",
            periodo,
            -PESO_TOM_DRIFT,
        )
        for (periodo, dimensao), speakers in sorted(episodios.items())
    ]


def _descontos_promessas(sessao: Session, company: Company, versoes: Versoes) -> list[Desconto]:
    """Promessa abandonada em silêncio (e não dormente) desconta.

    Por desenho, uma promessa pode descontar aqui E em _descontos_guidance
    (-8 e -6): são dois pecados independentes — calou sobre o compromisso
    (história de citação em call) E errou o alvo (confronto determinístico
    contra a série CVM). Suprimir um deles esconderia um achado real; o
    placar é a soma explicável (sig-score-3, decisão 2026-07-22)."""
    descontos = []
    for promessa in dossie.promessas(sessao, company, versoes):
        if promessa.status_atual == "abandonada_silenciosamente" and not promessa.dormente:
            descontos.append(
                Desconto(
                    "promessa_abandonada",
                    f'promessa sumiu sem explicação: "{promessa.texto_original[:90]}" '
                    f"(feita em {promessa.periodo_origem})",
                    promessa.periodo_origem,
                    -PESO_PROMESSA_ABANDONADA,
                )
            )
    return descontos


_UNIDADE_HUMANA = {
    "pct": "{n}%",
    "brl_milhoes": "R$ {n} mi",
    "usd_milhoes": "US$ {n} mi",
    "x": "{n}x",
    "dias": "{n} dias",
}


def _realizado_humano(valor: float, unidade: str | None) -> str:
    numero = f"{valor:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    return _UNIDADE_HUMANA.get(unidade or "", "{n}").format(n=numero)


def _descontos_guidance(
    sessao: Session, company: Company, versoes: Versoes, hoje: date
) -> list[Desconto]:
    """Guidance datada NÃO cumprida (confronto == 'estourada') e RECENTE.

    Lê o confronto já pronto do dossiê — não recomputa nada (§14). Shelf-life:
    um miss cujo período fechou há mais de 12 meses não é pendência de hoje (um
    analista fecha o guide quando o período passa). Só 'estourada' desconta:
    'no_prazo' ainda corre e 'venceu_sem_dado' pode ser lacuna nossa, não miss.
    """
    descontos = []
    for promessa in dossie.promessas(sessao, company, versoes, com_confronto=True, hoje=hoje):
        confronto = promessa.confronto
        if confronto is None or confronto.status != "estourada":
            continue
        if confronto.periodo is None or not dossie._e_recente(confronto.periodo, hoje):
            continue
        prometido = confronto.alvo or promessa.texto_original[:80]
        entregue = (
            _realizado_humano(confronto.realizado, confronto.unidade)
            if confronto.realizado is not None
            else "fora do alvo"
        )
        descontos.append(
            Desconto(
                "guidance_estourada",
                f"guidance não cumprida: prometeu {prometido}, entregou {entregue}",
                confronto.periodo,
                -PESO_GUIDANCE_ESTOURADA,
            )
        )
    return descontos


def _descontos_flags(
    sessao: Session, company: Company, versoes: Versoes, hoje: date
) -> list[Desconto]:
    """Flags ATIVAS e RECENTES; promessa_abandonada fica de fora (bucket próprio).

    mudanca_fator_risco é agrupada por quando: a entrega anual do FRE muda N
    fatores de uma vez — é UM evento (a faxina e o estudo P1 mostraram que é
    sazonal e não-direcional); sem agrupar, um FRE zeraria qualquer placar.
    A contagem vai na descrição, nunca escondida.
    """
    descontos = []
    fatores_por_quando: dict[str, int] = {}
    for flag in dossie.red_flags(sessao, company, versoes, apenas_ativas=True, hoje=hoje):
        if not flag.recente or flag.tipo == "promessa_abandonada":
            continue
        if flag.tipo == "mudanca_fator_risco":
            fatores_por_quando[flag.quando] = fatores_por_quando.get(flag.quando, 0) + 1
            continue
        peso = PESOS_RED_FLAG.get(flag.severidade, PESOS_RED_FLAG["baixa"])
        descontos.append(
            Desconto(
                "red_flag",
                f"red flag em aberto: {flag.tipo.replace('_', ' ')} (severidade {flag.severidade})",
                flag.quando,
                -peso,
            )
        )
    for quando, quantos in sorted(fatores_por_quando.items()):
        texto = (
            f"{quantos} fatores de risco mudaram no FRE de {quando}"
            if quantos > 1
            else f"1 fator de risco mudou no FRE de {quando}"
        )
        descontos.append(
            Desconto(
                "red_flag",
                f"{texto} (um evento — atenção, não sinal direcional: o estudo "
                "de evento não achou queda anormal depois)",
                quando,
                -PESO_FATOR_RISCO_FRE,
            )
        )
    return descontos


def _descontos_insiders(sessao: Session, company: Company, hoje: date) -> list[Desconto]:
    corte = hoje - timedelta(days=365)
    # colapsa para UMA venda por mês-calendário (a mais severa): CAP_INSIDER_MESES
    # e o texto "+N outros meses" contam MESES, não pares (mês, cargo) — um mês
    # com Diretoria E Conselho relevantes é UM mês, não -24 (gap-2-3).
    por_mes: dict[date, MesInsider] = {}
    for mes in resumo_insiders(sessao, company.id):
        if not (mes.relevante and mes.mes >= corte):
            continue
        atual = por_mes.get(mes.mes)
        if atual is None or (mes.pct_saldo_vendido or 0) > (atual.pct_saldo_vendido or 0):
            por_mes[mes.mes] = mes
    relevantes = sorted(por_mes.values(), key=lambda mes: mes.mes, reverse=True)
    excedente = len(relevantes) - CAP_INSIDER_MESES
    descontos = []
    for indice, mes in enumerate(relevantes[:CAP_INSIDER_MESES]):
        pct = f"{(mes.pct_saldo_vendido or 0) * 100:.0f}".replace(".", ",")
        extra = (
            f" (+{excedente} outros meses no ano, não descontados)"
            if excedente > 0 and indice == CAP_INSIDER_MESES - 1
            else ""
        )
        descontos.append(
            Desconto(
                "insider_venda",
                f"{mes.cargo.replace(' ou Vinculado', '')} vendeu {pct}% da própria "
                f"posição em {mes.mes.strftime('%m/%Y')}{extra}",
                mes.mes.isoformat(),
                -PESO_INSIDER_VENDA,
            )
        )
    return descontos


def _descontos_fatos_relevantes(
    sessao: Session, company: Company, versoes: Versoes, hoje: date
) -> list[Desconto]:
    """FR de materialidade ALTA (mesma regra de disparo do alerta §13.2:
    passada 1 alta, ou divergência com passada 2 alta) nos últimos 90 dias."""
    corte = datetime.combine(hoje - timedelta(days=JANELA_FR_DIAS), datetime.min.time(), UTC)
    linhas = sessao.execute(
        sa.select(Extraction, Document)
        .join(Document, Extraction.document_id == Document.id)
        .where(
            Document.company_id == company.id,
            Document.data_entrega >= corte,
            Extraction.schema_type == SCHEMA_TYPE_FR,
            Extraction.passada == 1,
            Extraction.versao_pipeline == versoes.fr,
        )
        .order_by(Document.data_entrega.desc(), Document.protocolo_enet)
    ).all()
    segundas = {
        extracao.document_id: extracao
        for extracao, _doc in linhas
        for extracao in sessao.execute(
            sa.select(Extraction).where(
                Extraction.document_id == _doc.id,
                Extraction.schema_type == SCHEMA_TYPE_FR,
                Extraction.passada == 2,
                Extraction.versao_pipeline == versoes.fr,
            )
        ).scalars()
    }

    materiais: list[tuple[str, str]] = []  # (tipo_evento, quando)
    for extracao, doc in linhas:
        payload = extracao.payload
        dispara_p1 = payload["materialidade"]["nivel"] == "alta"
        p2 = segundas.get(doc.id)
        dispara_p2 = bool(
            extracao.divergencia
            and p2 is not None
            and p2.payload["materialidade"]["nivel"] == "alta"
        )
        if dispara_p1 or dispara_p2:
            materiais.append((payload["tipo_evento"], doc.data_entrega.date().isoformat()))

    excedente = len(materiais) - CAP_FR_MATERIAIS
    descontos = []
    for indice, (tipo_evento, quando) in enumerate(materiais[:CAP_FR_MATERIAIS]):
        extra = (
            f" (+{excedente} outros na janela, não descontados)"
            if excedente > 0 and indice == CAP_FR_MATERIAIS - 1
            else ""
        )
        descontos.append(
            Desconto(
                "fato_relevante",
                f"fato relevante material ({tipo_evento}) em {quando}{extra}",
                quando,
                -PESO_FR_MATERIAL,
            )
        )
    return descontos


_SEM_CALLS = "sem calls analisadas — a cobertura profunda cresce com o corpus"
_TOM_RASO = "série de tom ainda em formação — baseline insuficiente para veredito"
_PROMESSA_RASA = "poucas calls para detectar promessa abandonada — histórico curto"
# abandono exige a promessa citada N vezes e depois ausente M — sem esse fundo de
# calls o pilar não pode ser avaliado (§7.7); alinhado à régua de signals/promessas
_MINIMO_CALLS_PROMESSA = MINIMO_PERIODOS_CITADA + AUSENCIAS_ABANDONO


def _tem_drift_confirmado(sessao: Session, company: Company, versoes: Versoes) -> bool:
    return bool(
        sessao.execute(
            sa.select(
                sa.exists().where(
                    ToneDrift.company_id == company.id,
                    ToneDrift.confirmado.is_(True),
                    ToneDrift.vigente.is_(True),
                    ToneDrift.versao_pipeline == versoes.sinais,
                )
            )
        ).scalar_one()
    )


def cobertura_da_empresa(
    sessao: Session, company: Company, versoes: Versoes, *, com_recencia: bool = False
) -> list[esquemas.PilarCobertura]:
    """Quais pilares do placar eram AVALIÁVEIS para esta empresa — para que um
    100 por ausência de dado (empresa sem calls) não se confunda com atestado
    de saúde. Read-model puro: não persiste nada, não recomputa sinal.

    Insider, fato relevante e diff de FRE são de universo (todos têm CVM); tom e
    promessa dependem de call analisada; guidance depende de alvo estruturado.

    `com_recencia` preenche `ultima_observacao` por pilar (caso DIRR3:
    "avaliável" não diz idade — a última call era de 4 meses atrás e o dossiê
    parecia fresco). Fica atrás de flag porque o ranking chama isto O(N
    empresas) e recência só é exibida no dossiê/placar por empresa.
    """
    n_calls = sessao.execute(
        sa.select(sa.func.count(sa.distinct(Transcript.media_asset_id)))
        .join(MediaAsset, MediaAsset.id == Transcript.media_asset_id)
        .where(MediaAsset.company_id == company.id)
    ).scalar_one()
    # tom é avaliável quando a série tem baseline p/ veredito (§7.7) OU já produziu
    # um drift confirmado (prova de que foi avaliado); promessa quando há calls
    # suficientes p/ o abandono ser detectável. Existir 1 transcript NÃO basta.
    tom_ok = dossie.estado_tom(
        sessao, company, versoes, carregar_seed_speakers()[1]
    ) == "ok" or _tem_drift_confirmado(sessao, company, versoes)
    promessa_ok = n_calls >= _MINIMO_CALLS_PROMESSA
    tem_alvos = bool(versoes.guidance) and bool(
        sessao.execute(
            sa.select(
                sa.exists().where(
                    PromiseTarget.promise_id == Promise.id,
                    Promise.company_id == company.id,
                    PromiseTarget.schema_versao == SCHEMA_VERSAO_GUIDANCE,
                    PromiseTarget.versao_pipeline == versoes.guidance,
                    PromiseTarget.passada == 1,
                )
            )
        ).scalar_one()
    )
    # os 3 pilares "de universo" também exigem dado INGERIDO — não basta ter CVM.
    # 1 linha prova ingestão; distingue "ingerido, nada material" (avaliável, sem
    # desconto) de "nunca ingerido" (não-avaliável), como tom/promessa/guidance.
    insider_ok = bool(
        sessao.execute(
            sa.select(sa.exists().where(InsiderMove.company_id == company.id))
        ).scalar_one()
    )
    fr_ok = bool(
        sessao.execute(
            sa.select(
                sa.exists().where(
                    Extraction.document_id == Document.id,
                    Document.company_id == company.id,
                    Extraction.schema_type == SCHEMA_TYPE_FR,
                    Extraction.passada == 1,
                    Extraction.versao_pipeline == versoes.fr,
                )
            )
        ).scalar_one()
    )
    fre_ok = bool(
        sessao.execute(
            sa.select(
                sa.exists().where(
                    FreParDiff.company_id == company.id,
                    FreParDiff.versao_pipeline == versoes.diff,
                    FreParDiff.vigente.is_(True),
                    FreParDiff.status == "ok",
                )
            )
        ).scalar_one()
    )
    recencia: dict[str, str | None] = dict.fromkeys(
        ("insider", "fato_relevante", "mudanca_fator_risco", "tom", "promessa", "guidance")
    )
    if com_recencia:
        # a data é sempre a da FONTE (evento/entrega à CVM), nunca a da ingestão
        ultima_call = dossie.ultima_data_iso(
            sessao, MediaAsset.event_date, MediaAsset.company_id == company.id
        )
        recencia = {
            "insider": dossie.ultima_data_iso(
                sessao,
                sa.func.coalesce(InsiderMove.data_entrega, InsiderMove.data_referencia),
                InsiderMove.company_id == company.id,
            ),
            "fato_relevante": dossie.ultima_data_iso(
                sessao,
                Document.data_entrega,
                Extraction.document_id == Document.id,
                Document.company_id == company.id,
                Extraction.schema_type == SCHEMA_TYPE_FR,
                Extraction.passada == 1,
                Extraction.versao_pipeline == versoes.fr,
            ),
            "mudanca_fator_risco": dossie.ultima_data_iso(
                sessao,
                FreDoc.dt_receb,
                FreDoc.id == FreParDiff.fre_doc_b_id,
                FreParDiff.company_id == company.id,
                FreParDiff.versao_pipeline == versoes.diff,
                FreParDiff.vigente.is_(True),
                FreParDiff.status == "ok",
            ),
            "tom": dossie.ultima_data_iso(
                sessao,
                sa.func.coalesce(ToneScore.data_evento, ToneScore.data_entrega),
                ToneScore.company_id == company.id,
                ToneScore.versao_pipeline == versoes.fonte,
            ),
            "promessa": ultima_call,
            "guidance": ultima_call,
        }
    return [
        esquemas.PilarCobertura(
            pilar="insider",
            avaliavel=insider_ok,
            motivo=None if insider_ok else "sem dados de insider (CVM 44) ingeridos ainda",
            ultima_observacao=recencia["insider"],
        ),
        esquemas.PilarCobertura(
            pilar="fato_relevante",
            avaliavel=fr_ok,
            motivo=None if fr_ok else "fatos relevantes ainda não extraídos",
            ultima_observacao=recencia["fato_relevante"],
        ),
        esquemas.PilarCobertura(
            pilar="mudanca_fator_risco",
            avaliavel=fre_ok,
            motivo=None if fre_ok else "FRE ainda não diferenciado (sem par diff)",
            ultima_observacao=recencia["mudanca_fator_risco"],
        ),
        esquemas.PilarCobertura(
            pilar="tom",
            avaliavel=tom_ok,
            motivo=None if tom_ok else (_SEM_CALLS if n_calls == 0 else _TOM_RASO),
            ultima_observacao=recencia["tom"],
        ),
        esquemas.PilarCobertura(
            pilar="promessa",
            avaliavel=promessa_ok,
            motivo=None if promessa_ok else (_SEM_CALLS if n_calls == 0 else _PROMESSA_RASA),
            ultima_observacao=recencia["promessa"],
        ),
        esquemas.PilarCobertura(
            pilar="guidance",
            avaliavel=tem_alvos,
            motivo=None if tem_alvos else "sem guidance estruturada mapeável a conta CVM",
            ultima_observacao=recencia["guidance"],
        ),
    ]


def descontos_da_empresa(
    sessao: Session, company: Company, versoes: Versoes, hoje: date | None = None
) -> list[Desconto]:
    """Todos os descontos vigentes da empresa, as-of AGORA.

    Contrato de `hoje` (decisão 2026-07-22, fecha gap-4-2/gap-3-1): `hoje` é a
    ÂNCORA das janelas de recência/shelf-life e o determinismo dos testes —
    NÃO é um seletor point-in-time. Nenhum pilar corta eventos superiormente
    em `hoje`, e o read-model lê o estado atual (última versão/reapresentação).
    A verdade point-in-time vive na BASE (financials.dt_entrega/versao,
    documents.data_entrega; nada é deletado) — um backtest futuro se
    reconstrói de lá, não deste read-model."""
    hoje = hoje or date.today()
    return [
        *_descontos_tom(sessao, company, versoes, hoje),
        *_descontos_promessas(sessao, company, versoes),
        *_descontos_guidance(sessao, company, versoes, hoje),
        *_descontos_flags(sessao, company, versoes, hoje),
        *_descontos_insiders(sessao, company, hoje),
        *_descontos_fatos_relevantes(sessao, company, versoes, hoje),
    ]


def montar_placar(
    sessao: Session, company: Company, versoes: Versoes, hoje: date | None = None
) -> esquemas.PlacarResposta:
    placar = calcular_placar(descontos_da_empresa(sessao, company, versoes, hoje))
    return esquemas.PlacarResposta(
        valor=placar.valor,
        descontos=[
            esquemas.DescontoPlacar(
                tipo=desconto.tipo,
                descricao=desconto.descricao,
                quando=desconto.quando,
                pontos=desconto.pontos,
            )
            for desconto in placar.descontos
        ],
        cobertura=cobertura_da_empresa(sessao, company, versoes, com_recencia=True),
        nota=NOTA_PLACAR,
    )


def ranking_placares(
    sessao: Session, versoes: Versoes, hoje: date | None = None
) -> list[esquemas.PlacarResumo]:
    """Placar de TODO o universo (ranking da carteira). O(N empresas) queries —
    aceitável no piloto; otimizar quando doer."""
    empresas = sessao.execute(sa.select(Company).order_by(Company.codigo_cvm)).scalars().all()
    return [
        esquemas.PlacarResumo(
            codigo_cvm=company.codigo_cvm,
            valor=calcular_placar(descontos_da_empresa(sessao, company, versoes, hoje)).valor,
            pilares_sem_dado=sum(
                1 for pilar in cobertura_da_empresa(sessao, company, versoes) if not pilar.avaliavel
            ),
        )
        for company in empresas
    ]
