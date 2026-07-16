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

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Company, InsiderMove

LIMIAR_VENDA_RELEVANTE = 0.20  # ≈ P90 real (calibração 2026-07-16)
CARGOS_REGUA = ("Diretor ou Vinculado", "Conselho de Administração ou Vinculado")
MOVIMENTACOES_VENDA = ("Venda", "Venda à vista", "Venda a termo")
MOVIMENTACOES_COMPRA = ("Compra", "Compra à vista", "Compra a termo")
ATIVO_REGUA = "Ações"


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


def _agregar(linhas: list[InsiderMove]) -> list[MesInsider]:
    grupos: dict[tuple[int, date, str], list[InsiderMove]] = {}
    for linha in linhas:
        if linha.tipo_ativo != ATIVO_REGUA:
            continue
        grupos.setdefault((linha.company_id, linha.data_referencia, linha.tipo_cargo), []).append(
            linha
        )

    resumo: list[MesInsider] = []
    for (_company_id, mes, cargo), itens in sorted(grupos.items(), reverse=True):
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
        pct = float(vendido / saldo) if saldo and saldo > 0 and vendido > 0 else None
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
