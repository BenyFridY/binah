"""Modelos SQLAlchemy do esquema §12.2 — Etapas 1-2: universo, pipeline_runs e documents.

Colunas e nomes seguem o analista.md à risca. Timestamps sempre TIMESTAMPTZ em UTC.
Migrações só via Alembic (§18) — o env.py aponta para `Base.metadata`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    MetaData,
    Numeric,
    String,
    Text,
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


class DocumentText(Base):
    """Texto extraído de um documento (§12.2) — Etapa 5.

    Uma linha por (documento, parser, versão do parser): reprocessar com lib
    nova CONVIVE com o texto antigo — nada é deletado (§18). `paginas` guarda
    offsets [{pagina, inicio, fim}] no texto (citação por página, §14) sem
    duplicar o conteúdo. `metricas` grava os sinais da heurística de roteamento
    calculados POR DOCUMENTO (razão md/bruto, páginas sem texto, densidade de
    tabelas — calibrados na Fase 0 de 2026-07-08): auditoria de qualidade do
    corpus inteiro via SQL e re-calibração futura sem re-parse.
    """

    __tablename__ = "document_texts"
    __table_args__ = (UniqueConstraint("document_id", "parser", "parser_versao"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    parser: Mapped[str]
    parser_versao: Mapped[str]
    texto: Mapped[str] = mapped_column(Text)
    paginas: Mapped[list[dict[str, int]]] = mapped_column(JSONB)
    metricas: Mapped[dict[str, Any]] = mapped_column(JSONB)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Financial(Base):
    """Linha de demonstração financeira estruturada ITR/DFP (§12.2) — Etapa 4.

    O dado real (validado 2026-07-07 nos ZIPs oficiais) exige colunas além do
    §12.2: `demonstracao` (BPA…DVA), `dt_ini_exerc` (a DRE do ITR traz trimestre
    isolado E acumulado para a mesma conta — sem o início do período eles
    colidem; BP é estoque e fica NULL), `dt_fim_exerc` e `coluna_df` (DMPL repete
    a mesma conta por componente do PL). `vl_conta` é sempre normalizado para
    UNIDADE (§15.2, `escala_aplicada` marca a conversão de MIL). `versao` na
    chave única faz reapresentações CONVIVEREM (§12.3/§15.7): os arquivos da CVM
    guardam só a última versão — o banco é quem acumula o histórico. NULLS NOT
    DISTINCT: sem isso cada NULL de dt_ini/coluna_df seria "único" no Postgres
    e a idempotência da carga morreria silenciosamente.
    """

    __tablename__ = "financials"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "doc_type",
            "dt_refer",
            "versao",
            "consolidado",
            "demonstracao",
            "cd_conta",
            "dt_ini_exerc",
            "dt_fim_exerc",
            "coluna_df",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_financials_company_id_dt_refer", "company_id", "dt_refer"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    doc_type: Mapped[str] = mapped_column(
        Enum("ITR", "DFP", name="financial_doc_type", native_enum=False)
    )
    dt_refer: Mapped[date] = mapped_column(Date)
    dt_entrega: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    versao: Mapped[int]
    consolidado: Mapped[bool]
    demonstracao: Mapped[str]
    moeda: Mapped[str]
    escala_aplicada: Mapped[bool]
    dt_ini_exerc: Mapped[date | None] = mapped_column(Date)
    dt_fim_exerc: Mapped[date] = mapped_column(Date)
    coluna_df: Mapped[str | None]
    cd_conta: Mapped[str]
    ds_conta: Mapped[str]
    vl_conta: Mapped[Decimal] = mapped_column(Numeric)


class FinancialDerived(Base):
    """Métrica derivada por código (§12.2) — Etapa 4: 4T = DFP - acumulado 3T (§15.5).

    Uma linha por conta consolidada das demonstrações de fluxo (decisão do Beny:
    derivar tudo, não perder info). `metrica` é rótulo semântico anulável — só
    onde o significado é estável entre templates (3.01=receita, 3.11=lucro
    líquido; o nível 2 de banco diverge do de indústria). Recomputada a cada
    carga sobre a MAIOR versão de cada entrega (autocorretiva); `versao_pipeline`
    audita a regra que gerou o número (§18).
    """

    __tablename__ = "financials_derived"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "periodo", "demonstracao", "cd_conta", "consolidado", "metodo"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    periodo: Mapped[str]
    metrica: Mapped[str | None]
    demonstracao: Mapped[str]
    cd_conta: Mapped[str]
    ds_conta: Mapped[str]
    consolidado: Mapped[bool]
    valor: Mapped[Decimal] = mapped_column(Numeric)
    metodo: Mapped[str]
    versao_pipeline: Mapped[str]


class MediaAsset(Base):
    """Áudio/vídeo de call de resultado (§12.2) — Etapa 7.

    Identidade natural: `url_origem` (re-descobrir o mesmo canal nunca duplica).
    `event_date` vem do upload do vídeo (metadado por vídeo do yt-dlp; o
    flat-playlist não traz data — achado da Fase 0 de 2026-07-12). `idioma` é
    'pt'/'en' pelo título/metadado: empresas publicam as DUAS versões como
    vídeos separados (§15.10 — o canal PT é o padrão do tom). Desvios do §12.2
    literal registrados: `sha256` (proveniência, como em documents), `status` e
    `criado_em` (progresso de pipeline).
    """

    __tablename__ = "media_assets"
    __table_args__ = (Index("ix_media_assets_company_id_event_date", "company_id", "event_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    event_date: Mapped[date | None] = mapped_column(Date)
    tipo: Mapped[str] = mapped_column(
        Enum("call_audio", "call_video", "webcast", name="media_asset_tipo", native_enum=False)
    )
    fonte: Mapped[str] = mapped_column(
        Enum("youtube", "ri", "podcast", "quartr", name="media_asset_fonte", native_enum=False)
    )
    url_origem: Mapped[str] = mapped_column(unique=True)
    titulo: Mapped[str | None]
    raw_path: Mapped[str | None]  # preenchido no download
    sha256: Mapped[str | None]  # preenchido no download
    duracao_seg: Mapped[int | None]
    idioma: Mapped[str | None]
    status: Mapped[str] = mapped_column(
        Enum(
            "descoberto",
            "baixado",
            "transcrito",
            "falha",
            name="media_asset_status",
            native_enum=False,
        )
    )
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Transcript(Base):
    """Transcrição de uma call (§12.2) — Etapa 7.

    Exatamente UMA origem física: `media_asset_id` (transcrição própria de
    áudio) OU `document_id` (transcrição oficial protocolada/PDF — entra na
    Etapa 8 com o Sinal B do §4.4.4); o CHECK recusa órfã/dupla na borda.
    Re-transcrever com modelo novo (versao_pipeline nova) CONVIVE com a linha
    antiga (§7.4 — nada é deletado). `segments` guarda os trechos com
    start/end (e speaker quando `diarizado`) — a citação por timestamp do §14.
    `fonte_degradada` marca transcrição pronta usada como fallback do tom
    (§4.4.4: threshold de alerta mais conservador).
    """

    __tablename__ = "transcripts"
    __table_args__ = (
        CheckConstraint("(media_asset_id IS NULL) != (document_id IS NULL)", name="uma_origem"),
        UniqueConstraint("media_asset_id", "versao_pipeline"),
        UniqueConstraint("document_id", "versao_pipeline"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    media_asset_id: Mapped[int | None] = mapped_column(ForeignKey("media_assets.id"))
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    origem: Mapped[str] = mapped_column(
        Enum("propria", "mz", "ri", "ipe", name="transcript_origem", native_enum=False)
    )
    modelo_transcricao: Mapped[str]
    versao_pipeline: Mapped[str]
    texto: Mapped[str] = mapped_column(Text)
    segments: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    diarizado: Mapped[bool]
    fonte_degradada: Mapped[bool]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Extraction(Base):
    """Extração LLM de um documento OU transcrição (§12.2) — Etapas 6-7.

    Uma linha por (origem, schema, versão do schema, versão do pipeline,
    passada): a dupla passada (§6.5) grava passada 1 e 2 e `divergencia` marca
    quando o CÓDIGO detectou leituras diferentes entre elas — é a fila de
    revisão humana da Etapa 10. Reprocessar com prompt/modelo novo
    (versao_pipeline nova) CONVIVE com o antigo: trocar a régua sem evento
    registrado quebraria a série longitudinal (§7.4). `payload` é o contrato
    Pydantic validado (extraction/schemas.py). A origem é exatamente-um-de
    (`document_id`, `transcript_id`) — CHECK na borda; a extração de
    transcrição em si entra na Etapa 8.
    """

    __tablename__ = "extractions"
    __table_args__ = (
        CheckConstraint("(document_id IS NULL) != (transcript_id IS NULL)", name="uma_origem"),
        UniqueConstraint(
            "document_id", "schema_type", "schema_versao", "versao_pipeline", "passada"
        ),
        UniqueConstraint(
            "transcript_id", "schema_type", "schema_versao", "versao_pipeline", "passada"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    transcript_id: Mapped[int | None] = mapped_column(ForeignKey("transcripts.id"))
    schema_type: Mapped[str]
    schema_versao: Mapped[int]
    versao_pipeline: Mapped[str]
    passada: Mapped[int]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    divergencia: Mapped[bool]
    revisado_por: Mapped[str | None]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ToneScore(Base):
    """Score de tom por speaker de uma call (§12.2) — Etapa 8.

    A régua é a rubrica ancorada do §7.2 (4 dimensões 1-5, CHECK no banco);
    o LLM pontua, o CÓDIGO deriva esta linha da passada 1 da extração.
    Desvios registrados do §12.2 (mesmo padrão das etapas anteriores):
    `event_id` vira `transcript_id` (o evento v0 É a call transcrita; a data
    vem do media_asset); `data_evento` é nullable (áudio de RI sem data no
    nome do arquivo — caso real Iguatemi); `data_entrega` é a data em que NÓS
    obtivemos o áudio (call não tem protocolo CVM — verdade point-in-time da
    aquisição). `speaker` é nome/cargo quando o mapeamento existir, senão o
    rótulo SPEAKER_XX da diarização. `incerto` marca instabilidade entre as
    duas passadas (§7.2 self-consistency); `fonte_degradada` marca tom medido
    sobre faixa de tradução simultânea/diarização colapsada (<6 vozes —
    achado real da Fase 0: Vale e Iguatemi 4T24). Re-régua com prompt/modelo
    novo (versao_pipeline nova) CONVIVE com a antiga (§7.4).
    """

    __tablename__ = "tone_scores"
    __table_args__ = (
        UniqueConstraint("transcript_id", "speaker", "versao_pipeline"),
        CheckConstraint(
            "dim_confianca BETWEEN 1 AND 5 AND dim_hedging BETWEEN 1 AND 5"
            " AND dim_evasao BETWEEN 1 AND 5 AND dim_especificidade BETWEEN 1 AND 5",
            name="dims_na_regua",
        ),
        Index("ix_tone_scores_company_id_data_evento", "company_id", "data_evento"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    transcript_id: Mapped[int] = mapped_column(ForeignKey("transcripts.id"))
    speaker: Mapped[str]
    event_type: Mapped[str] = mapped_column(
        Enum("tri", "anual", "extraordinaria", name="tone_score_event_type", native_enum=False)
    )
    dim_confianca: Mapped[int]
    dim_hedging: Mapped[int]
    dim_evasao: Mapped[int]
    dim_especificidade: Mapped[int]
    incerto: Mapped[bool]
    fonte_degradada: Mapped[bool]
    versao_pipeline: Mapped[str]
    data_evento: Mapped[date | None] = mapped_column(Date)
    data_entrega: Mapped[date] = mapped_column(Date)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
