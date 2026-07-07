"""Modelos SQLAlchemy do esquema §12.2 — Etapas 1-2: universo, pipeline_runs e documents.

Colunas e nomes seguem o analista.md à risca. Timestamps sempre TIMESTAMPTZ em UTC.
Migrações só via Alembic (§18) — o env.py aponta para `Base.metadata`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    MetaData,
    Numeric,
    String,
    UniqueConstraint,
)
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


class Document(Base):
    """Documento IPE descoberto nos metadados da CVM (§12.2) — Etapa 2.

    A identidade única é `protocolo_enet` (numProtocolo do link de download): zero
    colisões nos 24 anos publicados. `protocolo_cvm` (Protocolo_Entrega) é metadado —
    colide entre documentos distintos (2015-2025) e não existe antes de 2015; o §15.11
    o supunha único e o dado real desmentiu (decisão 2026-07-07). `data_entrega` tem
    precisão DIÁRIA: o CSV do IPE só traz a data (confirmado no dicionário oficial),
    armazenada à meia-noite America/Sao_Paulo. `substituido_por_id` liga
    reapresentações (§12.3) apenas quando a cadeia de versões é inequívoca — grupos
    ambíguos ficam sem vínculo (nunca vincular errado).
    """

    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_company_id_data_entrega", "company_id", "data_entrega"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    protocolo_enet: Mapped[int] = mapped_column(unique=True)
    protocolo_cvm: Mapped[str | None]
    categoria: Mapped[str]
    tipo: Mapped[str | None]
    especie: Mapped[str | None]
    assunto: Mapped[str | None]
    data_referencia: Mapped[date | None] = mapped_column(Date)
    data_entrega: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    versao: Mapped[int]
    link_download: Mapped[str]
    raw_path: Mapped[str | None]  # preenchido na Etapa 3 (download)
    sha256: Mapped[str | None]  # preenchido na Etapa 3 (download)
    status: Mapped[str] = mapped_column(
        Enum(
            "descoberto",
            "baixado",
            "parseado",
            "extraido",
            "falha",
            name="document_status",
            native_enum=False,
        )
    )
    substituido_por_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))


class DeadLetter(Base):
    """Fila de mortos genérica (§18: todo job tem DLQ) — uma carta por (job, referencia).

    `referencia` identifica o item no domínio do job (no download de PDFs: o
    protocolo_enet). Falha recorrente acumula `tentativas` na MESMA carta (upsert);
    sucesso posterior preenche `resolvido_em` — nada é deletado (§18). A extração
    da Etapa 6 (§14: validação falhou → retry 1x → DLQ) reutiliza esta tabela.
    """

    __tablename__ = "dlq"
    __table_args__ = (UniqueConstraint("job", "referencia"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job: Mapped[str]
    referencia: Mapped[str]
    erro: Mapped[str]
    tentativas: Mapped[int]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolvido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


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
