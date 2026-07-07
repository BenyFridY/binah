"""Modelos SQLAlchemy do esquema §12.2 — Etapa 1: identidade do universo + pipeline_runs.

Colunas e nomes seguem o analista.md à risca. Timestamps sempre TIMESTAMPTZ em UTC.
Migrações só via Alembic (§18) — o env.py aponta para `Base.metadata`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Date, DateTime, Enum, ForeignKey, MetaData, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# nomes determinísticos de constraints: migração e metadata nunca divergem
_CONVENCAO_NOMES = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=_CONVENCAO_NOMES)


class Company(Base):
    """Empresa do universo coberto. Chave canônica: codigo_cvm (§12.1)."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)
    codigo_cvm: Mapped[int] = mapped_column(unique=True)
    cnpj: Mapped[str] = mapped_column(String(14))
    nome_pregao: Mapped[str]
    setor: Mapped[str | None]
    situacao: Mapped[str]
    ri_url: Mapped[str | None]
    ri_platform: Mapped[str | None]
    youtube_channel: Mapped[str | None]


class CompanyAlias(Base):
    """Mapeia código CVM ↔ tickers ↔ razões sociais (históricas inclusive) — §12.1."""

    __tablename__ = "company_aliases"
    __table_args__ = (UniqueConstraint("company_id", "tipo", "valor"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    tipo: Mapped[str] = mapped_column(
        Enum("ticker", "razao_social", "cnpj_antigo", name="alias_tipo", native_enum=False)
    )
    valor: Mapped[str]
    vigente_de: Mapped[date | None] = mapped_column(Date)
    vigente_ate: Mapped[date | None] = mapped_column(Date)


class PipelineRun(Base):
    """Registro de execução de job de pipeline (§18: todo job, sem exceção)."""

    __tablename__ = "pipeline_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    job: Mapped[str]
    iniciado: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    terminado: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str]
    docs_processados: Mapped[int]
    erros: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    custo_llm: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
