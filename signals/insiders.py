"""Leitura de insiders — CVM 44 (P2.2 pós-§17): resumo mensal e régua v0.

Régua v0 (decisão do Beny 2026-07-16: dossiê/briefing/estudo primeiro, SEM
mudar a taxonomia §13): "venda relevante" = Diretoria ou Conselho de Adm
vendeu >= 20% do saldo inicial do grupo no mês, SÓ em Ações e só
Compra/Venda (à vista ou não) — planos de remuneração, empréstimos e
derivativos ficam fora da régua, visíveis na tabela. O limiar 20% ≈ P90 da
distribuição REAL 2021-2026 (P50 1,3% · P75 6,0% · P90 21,3% · P95 45,7%;
calibrado 2026-07-16 sobre 1.778 meses-grupo com venda). Controlador fica
FORA da régua (follow-on distorce; grupo separado na visão).

Reapresentação: a leitura usa a ÚLTIMA versão por (empresa, mês) — as
versões convivem no banco (§12.3).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Company, InsiderMove

LIMIAR_VENDA_RELEVANTE = 0.20  # ≈ P90 real (calibração 2026-07-16)
CARGOS_REGUA = ("Diretor ou Vinculado", "Conselho de Administração ou Vinculado")
# o dado real grava "à termo" (com crase); a grafia sem crase fica por segurança
MOVIMENTACOES_VENDA = ("Venda", "Venda à vista", "Venda a termo", "Venda à termo")
MOVIMENTACOES_COMPRA = ("Compra", "Compra à vista", "Compra a termo", "Compra à termo")
ATIVO_REGUA = "Ações"

# Guarda de consistência do saldo (caso DIRR3, armadilha §15 nova): o VLMO já
# reportou saldo de grupo 2x/3x inflado (>100% da companhia). A identidade
# saldo(t+1) = saldo(t) + entradas - saídas verifica o denominador da régua.
# Classificação FECHADA dos 37 tipos do censo real (2026-08-04; 88,2% das
# 21.516 transições verificáveis conciliam) — tipo fora das listas torna a
# transição NÃO VERIFICÁVEL, nunca suspeita.
MOVIMENTACOES_ENTRADA = frozenset(
    {
        *MOVIMENTACOES_COMPRA,
        "Outras Entradas",
        "Ações de plano de remuneração",
        "Desdobramento/bonificação",
        "Posse",
        "Doação (donatário)",
        "Herança (donatário)",
        "Subscrição",
        "Homologação de subscrição",
        "Units de plano de remuneração",
        "Ações decorrentes de exercício de opção de compra",
        "Ações de exercício de bônus de subscrição",
        "Bônus de subscrição exercido",
        "Recebimento como vantagem adicional em subscrição",
        "Recebimento de opção de Plano de Remuneração",
        "Permuta (recebimento)",
        "Ações resultantes de conversão de debêntures",
        "Exercício opção de compra",
        "Devolução de empréstimo (locador)",
        "Contratação de empréstimo (tomador)",
    }
)
MOVIMENTACOES_SAIDA = frozenset(
    {
        *MOVIMENTACOES_VENDA,
        "Outras Saídas",
        "Desligamento/saída",
        "Doação (doador)",
        "Herança (doador)",
        "Permuta (entrega)",
        "Grupamento",
        "Ações reduzidas (exercício de opção de venda)",
        "Exercício opção de venda",
        "Contratação de empréstimo (locador)",
        "Devolução de empréstimo (tomador)",
        "Debêntures convertidas",
    }
)
TOLERANCIA_SALDO = Decimal("0.005")  # 0,5% relativo — arredondamento de forma


@dataclass(frozen=True)
class MesInsider:
    mes: date  # data_referencia (1º dia do mês)
    cargo: str
    comprado: Decimal
    vendido: Decimal
    saldo_inicial: Decimal | None
    pct_saldo_vendido: float | None
    data_entrega: date | None
    relevante: bool
    # denominador não concilia com NENHUM vizinho verificável (caso DIRR3):
    # pct fica None — número nenhum em vez de número podre
    saldo_suspeito: bool = False


@dataclass(frozen=True)
class EventoInsider:
    company_id: int
    codigo_cvm: int
    ancora: date  # data_entrega do formulário — quando o mercado soube
    mes: date
    cargo: str
    pct_saldo_vendido: float


def _linhas_ultima_versao(sessao: Session, company_id: int | None = None) -> list[InsiderMove]:
    ultima = (
        sa.select(
            InsiderMove.company_id,
            InsiderMove.data_referencia,
            sa.func.max(InsiderMove.versao).label("versao"),
        )
        .group_by(InsiderMove.company_id, InsiderMove.data_referencia)
        .subquery()
    )
    consulta = sa.select(InsiderMove).join(
        ultima,
        sa.and_(
            InsiderMove.company_id == ultima.c.company_id,
            InsiderMove.data_referencia == ultima.c.data_referencia,
            InsiderMove.versao == ultima.c.versao,
        ),
    )
    if company_id is not None:
        consulta = consulta.where(InsiderMove.company_id == company_id)
    return list(sessao.execute(consulta).scalars())


def _mes_seguinte(mes: date) -> date:
    return date(mes.year + (mes.month == 12), mes.month % 12 + 1, 1)


def _saldo_delta(itens: list[InsiderMove]) -> tuple[Decimal | None, Decimal, bool]:
    """(saldo inicial, movimento líquido classificado, mês verificável?)."""
    saldos = [i.quantidade for i in itens if i.tipo_movimentacao == "Saldo Inicial"]
    saldo = sum(saldos, Decimal(0)) if saldos else None
    delta = Decimal(0)
    verificavel = True
    for item in itens:
        if item.tipo_movimentacao == "Saldo Inicial":
            continue
        if item.tipo_movimentacao in MOVIMENTACOES_ENTRADA:
            delta += item.quantidade
        elif item.tipo_movimentacao in MOVIMENTACOES_SAIDA:
            delta -= item.quantidade
        else:  # tipo novo da CVM: não se inventa sinal do desconhecido
            verificavel = False
    return saldo, delta, verificavel


def _meses_suspeitos(
    grupos: dict[tuple[int, date, str], list[InsiderMove]],
) -> set[tuple[int, date, str]]:
    """Meses cujo saldo não concilia com NENHUM vizinho verificável.

    Errado-mas-consistente passa (limite honesto do método — sem o total de
    ações da companhia não há como saber); o que a guarda pega é o mês em que
    o denominador SALTA sem movimento que explique (DIRR3 nov/2025)."""
    info = {chave: _saldo_delta(itens) for chave, itens in grupos.items()}
    concilia: dict[tuple[int, date, str], list[bool]] = defaultdict(list)
    for (cid, mes, cargo), (saldo, delta, verificavel) in info.items():
        proxima = (cid, _mes_seguinte(mes), cargo)
        vizinho = info.get(proxima)
        if saldo is None or not verificavel or vizinho is None or vizinho[0] is None:
            continue  # transição não verificável não acusa ninguém
        esperado = saldo + delta
        base = max(abs(esperado), abs(vizinho[0]), Decimal(1))
        fecha = abs(esperado - vizinho[0]) / base <= TOLERANCIA_SALDO
        concilia[(cid, mes, cargo)].append(fecha)
        concilia[proxima].append(fecha)
    return {chave for chave, resultados in concilia.items() if not any(resultados)}


def _agregar(linhas: list[InsiderMove]) -> list[MesInsider]:
    grupos: dict[tuple[int, date, str], list[InsiderMove]] = {}
    for linha in linhas:
        if linha.tipo_ativo != ATIVO_REGUA:
            continue
        grupos.setdefault((linha.company_id, linha.data_referencia, linha.tipo_cargo), []).append(
            linha
        )

    suspeitos = _meses_suspeitos(grupos)
    resumo: list[MesInsider] = []
    for (company_id, mes, cargo), itens in sorted(grupos.items(), reverse=True):
        comprado = sum(
            (i.quantidade for i in itens if i.tipo_movimentacao in MOVIMENTACOES_COMPRA),
            Decimal(0),
        )
        vendido = sum(
            (i.quantidade for i in itens if i.tipo_movimentacao in MOVIMENTACOES_VENDA),
            Decimal(0),
        )
        saldos = [i.quantidade for i in itens if i.tipo_movimentacao == "Saldo Inicial"]
        saldo = sum(saldos, Decimal(0)) if saldos else None
        suspeito = (company_id, mes, cargo) in suspeitos
        pct = (
            float(vendido / saldo) if saldo and saldo > 0 and vendido > 0 and not suspeito else None
        )
        entregas = [i.data_entrega for i in itens if i.data_entrega is not None]
        resumo.append(
            MesInsider(
                mes=mes,
                cargo=cargo,
                comprado=comprado,
                vendido=vendido,
                saldo_inicial=saldo,
                pct_saldo_vendido=pct,
                data_entrega=max(entregas) if entregas else None,
                relevante=(
                    cargo in CARGOS_REGUA and pct is not None and pct >= LIMIAR_VENDA_RELEVANTE
                ),
                saldo_suspeito=suspeito,
            )
        )
    return resumo


def resumo_insiders(
    sessao: Session, company_id: int, *, meses: int | None = None
) -> list[MesInsider]:
    resumo = _agregar(_linhas_ultima_versao(sessao, company_id))
    if meses is not None:
        mais_recentes = sorted({m.mes for m in resumo}, reverse=True)[:meses]
        resumo = [m for m in resumo if m.mes in set(mais_recentes)]
    return resumo


def eventos_insider(sessao: Session) -> tuple[list[EventoInsider], int]:
    """Vendas relevantes de TODO o universo, ancoradas na ENTREGA do formulário
    (point-in-time). Relevante sem data_entrega é contado, nunca mudo."""
    codigos = {
        company_id: codigo
        for company_id, codigo in sessao.execute(sa.select(Company.id, Company.codigo_cvm)).all()
    }
    por_empresa: dict[int, list[InsiderMove]] = {}
    for linha in _linhas_ultima_versao(sessao):
        por_empresa.setdefault(linha.company_id, []).append(linha)

    eventos: list[EventoInsider] = []
    sem_entrega = 0
    for company_id, linhas in por_empresa.items():
        for mes in _agregar(linhas):
            if not mes.relevante:
                continue
            if mes.data_entrega is None:
                sem_entrega += 1
                continue
            eventos.append(
                EventoInsider(
                    company_id=company_id,
                    codigo_cvm=codigos[company_id],
                    ancora=mes.data_entrega,
                    mes=mes.mes,
                    cargo=mes.cargo,
                    pct_saldo_vendido=mes.pct_saldo_vendido or 0.0,
                )
            )
    return eventos, sem_entrega
