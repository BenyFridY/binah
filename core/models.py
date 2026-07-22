"""Modelos SQLAlchemy do esquema §12.2 — Etapas 1-2: universo, pipeline_runs e documents.

Colunas e nomes seguem o analista.md à risca. Timestamps sempre TIMESTAMPTZ em UTC.
Migrações só via Alembic (§18) — o env.py aponta para `Base.metadata`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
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
    text,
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
        Enum(
            "ticker",
            "razao_social",
            "cnpj_antigo",
            name="alias_tipo",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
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
            create_constraint=True,
            validate_strings=True,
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
        Enum(
            "ITR",
            "DFP",
            name="financial_doc_type",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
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

    Cache do estado ATUAL, não point-in-time (gap-1-4, decisão 2026-07-22):
    não há dt_entrega/versão aqui de propósito — a verdade point-in-time vive
    em `financials` (dt_entrega + versao, nada deletado) e uma reconstrução
    "como se sabia em D" recomputa de lá.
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
        Enum(
            "call_audio",
            "call_video",
            "webcast",
            name="media_asset_tipo",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    fonte: Mapped[str] = mapped_column(
        Enum(
            "youtube",
            "ri",
            "podcast",
            "quartr",
            name="media_asset_fonte",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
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
            create_constraint=True,
            validate_strings=True,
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
        Enum(
            "propria",
            "mz",
            "ri",
            "ipe",
            name="transcript_origem",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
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
        Enum(
            "tri",
            "anual",
            "extraordinaria",
            name="tone_score_event_type",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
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


class SpeakerAlias(Base):
    """Identidade canônica de porta-voz por empresa — Etapa 9 (desvio registrado).

    O ASR gera variantes do MESMO executivo entre calls ("Ricardo" / "Ricardo
    Gontijo" / "Ricardo Ribeiro Valadares"; typos como "Gontígio") e matching
    por string provou-se insuficiente (revisão adversarial da Etapa 9). O seed
    é CURADO (signals/dados/speaker_aliases.csv, dado versionado no repo) e
    materializado aqui para os consumidores (tone_drifts, corporate_events,
    dossiê §16.1). Sem identidade persistida, `versao_pipeline` em linha
    derivada apontaria para um canônico que só existe em memória (§7.4).
    Append-only por `versao_seed`; editar o seed exige bump de versão.
    """

    __tablename__ = "speaker_aliases"
    __table_args__ = (UniqueConstraint("company_id", "alias", "versao_seed"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    alias: Mapped[str]
    canonico: Mapped[str]
    cargo: Mapped[str | None]
    versao_seed: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CorporateEvent(Base):
    """Evento societário/de série — dado de primeira classe (§12.1, §12.2).

    Adiada desde a Etapa 1 (dependia de documents); nasce na Etapa 9 para os
    eventos DERIVADOS da série de calls: troca de porta-voz (§7.3 — reinicia a
    régua e é marcador do dossiê §16.1) e retirada geral de guidance (agregador
    das flags individuais; a taxonomia §13.1 é fechada e não ganha tipo novo).
    Desvios registrados: `fonte_transcript_id` além do `fonte_document_id` do
    §12.2 (evento detectado em call); `referencia` + `versao_pipeline` = chave
    de recompute idempotente; saída de porta-voz no fim da série nasce
    `provisorio` e reaparição gera evento `revertido` que a supersede —
    soft-supersede via `vigente`/`superseded_em` (nada é deletado).
    """

    __tablename__ = "corporate_events"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "tipo",
            "referencia",
            "versao_pipeline",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "(fonte_document_id IS NULL) OR (fonte_transcript_id IS NULL)",
            name="fonte_unica",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    tipo: Mapped[str]
    data: Mapped[date | None] = mapped_column(Date)
    periodo: Mapped[str | None]
    descricao: Mapped[str] = mapped_column(Text)
    referencia: Mapped[str]
    fonte_document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    fonte_transcript_id: Mapped[int | None] = mapped_column(ForeignKey("transcripts.id"))
    detalhe: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(
        Enum(
            "detectado",
            "provisorio",
            "revertido",
            name="corporate_event_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    vigente: Mapped[bool]
    superseded_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    versao_pipeline: Mapped[str | None]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RedFlag(Base):
    """Red flag da taxonomia FECHADA §13.1 (§12.2) — Etapa 9.

    v0 emite `promessa_abandonada` (rastreador); a tabela já nasce pronta para
    os demais detectores (reapresentacao, evasao_qa_recorrente, ...). Desvios
    registrados: origem exatamente-um-de (documento, transcript) como em
    extractions; evidência de áudio usa `timestamp_inicio_seg` no lugar de
    `pagina`; `periodo_abertura/_resolucao` porque a série de calls ordena por
    período do título (21/120 scores sem data — achado da Fase 0). `ativa` é o
    estado no MUNDO (reaparição resolve); `vigente` é o soft-supersede do
    recompute — linha não regenerada é inativada, nunca apagada.
    """

    __tablename__ = "red_flags"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(doc_origem_id, transcript_origem_id, fre_doc_origem_id) = 1",
            name="uma_origem",
        ),
        UniqueConstraint("company_id", "tipo", "referencia", "versao_pipeline"),
        Index("ix_red_flags_company_id_ativa", "company_id", "ativa"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    tipo: Mapped[str] = mapped_column(
        Enum(
            "troca_auditor",
            "ressalva_auditor",
            "saida_executivo",
            "atraso_balanco",
            "reapresentacao",
            "guidance_retirado",
            "promessa_abandonada",
            "evasao_qa_recorrente",
            "linguagem_alavancagem",
            "mudanca_fator_risco",
            "partes_relacionadas",
            "mudanca_politica_contabil",
            name="red_flag_tipo",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    severidade: Mapped[str] = mapped_column(
        Enum(
            "alta",
            "media",
            "baixa",
            name="red_flag_severidade",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    doc_origem_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    transcript_origem_id: Mapped[int | None] = mapped_column(ForeignKey("transcripts.id"))
    fre_doc_origem_id: Mapped[int | None] = mapped_column(ForeignKey("fre_docs.id"))
    trecho: Mapped[str | None] = mapped_column(Text)
    pagina: Mapped[int | None]
    timestamp_inicio_seg: Mapped[float | None]
    referencia: Mapped[str]
    ativa: Mapped[bool]
    periodo_abertura: Mapped[str]
    periodo_resolucao: Mapped[str | None]
    data_abertura: Mapped[date | None] = mapped_column(Date)
    data_resolucao: Mapped[date | None] = mapped_column(Date)
    vigente: Mapped[bool]
    superseded_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    versao_pipeline: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Promise(Base):
    """Promessa/meta declarada pelo management (§12.2) — Etapa 9.

    v0: uma promessa por (empresa, métrica CANÔNICA) — a métrica vem do
    agrupamento determinístico das guidances extraídas das calls com o seed
    curado signals/dados/metricas_alias.csv (§14: LLM extrai, código agrupa).
    `texto_original`/`trecho` = 1ª citação observada, com timestamp de áudio.
    Desvios registrados: origem document|transcript (call não é documento);
    `periodo_origem` pelo título. FRs de guidance (296 no corpus) ficam para
    fr-v2 — ExtracaoFatoRelevante não tem métrica estruturada.
    """

    __tablename__ = "promises"
    __table_args__ = (
        CheckConstraint(
            "(doc_origem_id IS NULL) != (transcript_origem_id IS NULL)", name="uma_origem"
        ),
        UniqueConstraint("company_id", "metrica", "versao_pipeline"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    metrica: Mapped[str]
    texto_original: Mapped[str] = mapped_column(Text)
    prazo_declarado: Mapped[str | None]
    doc_origem_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    transcript_origem_id: Mapped[int | None] = mapped_column(ForeignKey("transcripts.id"))
    trecho: Mapped[str] = mapped_column(Text)
    pagina: Mapped[int | None]
    timestamp_inicio_seg: Mapped[float | None]
    periodo_origem: Mapped[str]
    vigente: Mapped[bool]
    superseded_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    versao_pipeline: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PromiseStatus(Base):
    """Status da promessa por período (§12.2, taxonomia §13.3) — Etapa 9.

    Derivado por CÓDIGO sobre a série de citações: citada → `pendente`;
    valor numérico parseável mudou → `revisada` (proxy determinístico do
    "alterou a meta explicitamente"); citada ≥3 períodos e ausente ≥2 períodos
    válidos consecutivos → `abandonada_silenciosamente` (red flag §13.1).
    Ausência SÓ conta em call existente, não-degradada e do mesmo event_type
    em que a métrica era citada (revisão adversarial). `cumprida` fica fora do
    v0 (exigiria casar com financials §15.6) — Etapa 10 pode setar via revisão
    humana. `detalhe` guarda os contadores da decisão (auditoria).
    """

    __tablename__ = "promise_status"
    __table_args__ = (
        UniqueConstraint("promise_id", "periodo"),
        CheckConstraint(
            "(evidencia_doc_id IS NULL) OR (evidencia_transcript_id IS NULL)",
            name="evidencia_unica",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    promise_id: Mapped[int] = mapped_column(ForeignKey("promises.id"))
    periodo: Mapped[str]
    status: Mapped[str] = mapped_column(
        Enum(
            "cumprida",
            "pendente",
            "abandonada_silenciosamente",
            "revisada",
            name="promise_status_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    evidencia_doc_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    evidencia_transcript_id: Mapped[int | None] = mapped_column(ForeignKey("transcripts.id"))
    valor: Mapped[str | None]
    trecho: Mapped[str | None] = mapped_column(Text)
    timestamp_inicio_seg: Mapped[float | None]
    detalhe: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    vigente: Mapped[bool]
    superseded_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    versao_pipeline: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LendingPosition(Base):
    """Posição em aberto de empréstimo de ativos — B3 BTB (P4, roadmap item 3).

    Fonte: POST arquivos.b3.com.br/bdi/table/BTBLendingOpenPosition (validada
    2026-07-17 com amostra real; layout no glossário oficial de Dados Públicos
    de 05/09/2023). Uma linha por (ticker, data, mercado) — a B3 publica
    Registro / Neg. Eletrônica D+0 / D+1 e a linha 'Total' por ativo; tudo é
    guardado (nada se perde), a leitura usa 'Total'. A B3 só serve ~21 dias
    retroativos (limitDate D-21): a série longitudinal se constrói com a carga
    diária, como o insider CVM 44. Só tickers do universo entram (resolvidos
    por company_aliases na carga).
    """

    __tablename__ = "lending_positions"
    __table_args__ = (
        UniqueConstraint("ticker", "data", "mercado"),
        Index("ix_lending_positions_company_id_data", "company_id", "data"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    ticker: Mapped[str]
    data: Mapped[date] = mapped_column(Date)
    mercado: Mapped[str]
    saldo_quantidade: Mapped[Decimal] = mapped_column(Numeric(24, 4))
    preco_medio: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    saldo_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DebentureQuote(Base):
    """Taxa indicativa diária de debênture no secundário — ANBIMA (P5, item 2).

    Fonte: TXT público diário `anbima.com.br/informacoes/merc-sec-debentures/
    arqs/dbAAMMDD.txt` (validada 2026-07-17 com amostra real; ~1.246 papéis/dia,
    separador `@`, latin-1). A ANBIMA só serve ~100 pregões retroativos e o
    arquivo antigo SOME — por isso a linha é guardada completa. Para papéis
    "DI + X%" a taxa indicativa É o spread de crédito sobre o DI; para "IPCA +"
    é a taxa real (move também com juros) — a leitura separa por família, nunca
    mistura. Só emissores do universo entram, casados por razão social
    NORMALIZADA e EXATA (substring casaria "TIM" dentro de "VOTORANTIM").
    """

    __tablename__ = "debenture_quotes"
    __table_args__ = (
        UniqueConstraint("codigo", "data"),
        Index("ix_debenture_quotes_company_id_data", "company_id", "data"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    codigo: Mapped[str]
    data: Mapped[date] = mapped_column(Date)
    emissor: Mapped[str]
    vencimento: Mapped[date | None] = mapped_column(Date)
    indice: Mapped[str]
    taxa_compra: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    taxa_venda: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    taxa_indicativa: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    desvio_padrao: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    intervalo_minimo: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    intervalo_maximo: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    pu: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    percentual_pu_par: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    duration_dias: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    percentual_reune: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    referencia_ntnb: Mapped[date | None] = mapped_column(Date)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PromiseTarget(Base):
    """Alvo estruturado de uma promessa (P3.3) — o LLM estrutura, o código confronta.

    Mesma arquitetura de `extractions` (dupla passada §6.5, versao_pipeline
    §7.4, payload = contrato Pydantic validado), mas com a PROMESSA como
    origem — `extractions` exige documento|transcrição e aqui a unidade de
    trabalho é a promessa já consolidada pela Etapa 9. Reprocessar com
    prompt/modelo novo CONVIVE com o antigo; nada é deletado. O confronto
    determinístico (signals/guidance.py) lê a passada 1 e trata divergência
    como "aguarda revisão" — leitura instável não vira número publicado.
    """

    __tablename__ = "promise_targets"
    __table_args__ = (
        UniqueConstraint("promise_id", "schema_versao", "versao_pipeline", "passada"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    promise_id: Mapped[int] = mapped_column(ForeignKey("promises.id"))
    schema_versao: Mapped[int]
    versao_pipeline: Mapped[str]
    passada: Mapped[int]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    divergencia: Mapped[bool]
    revisado_por: Mapped[str | None]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ToneDrift(Base):
    """Drift de tom por (evento, speaker canônico, dimensão) — Etapa 9 (desvio registrado).

    O §12.2 não define onde o drift materializa; o motor §13.2 e o dossiê
    §16.1 precisam ler de algum lugar (precedente: financials_derived).
    Estatística do §7.3 com as correções da revisão adversarial: baseline em
    janela móvel K=8 preferindo mesmo event_type (n mínimo 4, senão
    `em_formacao`), sigma com piso 0,5 + componente pooled p/ n<8, `z` assinado
    na direção de piora, candidato >=1,5 sigma (2,0 se incerto/degradado) e
    confirmação do episódio contra o baseline CONGELADO do candidato
    (`prev_transcript_id` = evento confirmador anterior; gap ≤ 2 trimestres).
    Colunas de auditoria explicam cada veredito sem recomputar.
    """

    __tablename__ = "tone_drifts"
    __table_args__ = (
        UniqueConstraint("transcript_id", "speaker", "dimensao", "versao_pipeline"),
        Index("ix_tone_drifts_company_id_speaker", "company_id", "speaker"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    transcript_id: Mapped[int] = mapped_column(ForeignKey("transcripts.id"))
    speaker: Mapped[str]
    cargo: Mapped[str | None]
    dimensao: Mapped[str] = mapped_column(
        Enum(
            "confianca",
            "hedging",
            "evasao",
            "especificidade",
            name="tone_drift_dimensao",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    periodo: Mapped[str | None]
    event_type: Mapped[str]
    nota: Mapped[int]
    media_baseline: Mapped[float | None]
    sigma: Mapped[float | None]
    n_baseline: Mapped[int]
    tier_baseline: Mapped[str] = mapped_column(
        Enum(
            "mesmo_tipo",
            "todos",
            "em_formacao",
            name="tone_drift_tier",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    baseline_transcript_ids: Mapped[list[int] | None] = mapped_column(JSONB)
    z: Mapped[float | None]
    threshold: Mapped[float | None]
    drift: Mapped[bool]
    confirmado: Mapped[bool]
    prev_transcript_id: Mapped[int | None] = mapped_column(ForeignKey("transcripts.id"))
    ponto_incerto: Mapped[bool]
    ponto_degradado: Mapped[bool]
    dedup_speakers: Mapped[bool]
    vigente: Mapped[bool]
    superseded_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    versao_pipeline: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FreDoc(Base):
    """Formulário de Referência entregue (metadados + pacote baixado) — ciclo 9.2.

    Tabela PRÓPRIA, não reusa `documents` (desvio registrado): o `ID_DOC` do
    dataset FRE é outro contador ENET (~148k em 2025) e pode colidir com
    `numProtocolo` antigos do IPE — arriscar a unicidade dos 33.975 docs
    existentes é inaceitável. `dt_receb` é a verdade point-in-time (precisão
    diária, meia-noite America/Sao_Paulo, como o IPE); reapresentações do
    mesmo ano CONVIVEM como linhas próprias (Direcional 2023 tem v1-v10) e o
    diff usa a última versão de cada ano. O pacote bruto (ZIP com XML de
    ~16 MB; formato novo 2023+ = PDFs base64 por seção; antigo 2021-22 =
    `.fre` aninhado) fica em `raw_path` — seções além da 4.1 parseiam no
    futuro sem re-download.
    """

    __tablename__ = "fre_docs"
    __table_args__ = (Index("ix_fre_docs_company_id_dt_refer", "company_id", "dt_refer"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    dt_refer: Mapped[date] = mapped_column(Date)
    versao: Mapped[int]
    id_doc: Mapped[int] = mapped_column(unique=True)
    dt_receb: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    link_download: Mapped[str]
    raw_path: Mapped[str | None]
    sha256: Mapped[str | None]
    status: Mapped[str] = mapped_column(
        Enum(
            "descoberto",
            "baixado",
            "parseado",
            "falha",
            name="fre_doc_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FreFator(Base):
    """Um fator de risco segmentado da seção 4.1 de um FRE — ciclo 9.2.

    Segmentação 100% por CÓDIGO (§14): o PDF da seção vira markdown na nossa
    pipeline e os headings tipográficos delimitam categoria (lista fechada do
    Anexo 24) e título-frase de cada fator; o preâmbulo da seção vive em
    bucket próprio e nunca é diffado como fator. `hash` = corpo normalizado
    (limpo de lixo de página); `hash_mascarado` = idem com dígitos
    mascarados — o degrau "alterado_numerico" (atualização anual de
    números/datas) nunca vai ao LLM. Offsets no markdown fonte tornam a
    evidência auditável. Fatores de TODAS as versões persistem.
    """

    __tablename__ = "fre_fatores"
    __table_args__ = (
        UniqueConstraint("fre_doc_id", "secao", "parser_versao", "ordem"),
        Index("ix_fre_fatores_fre_doc_id", "fre_doc_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    fre_doc_id: Mapped[int] = mapped_column(ForeignKey("fre_docs.id"))
    secao: Mapped[str]
    bucket: Mapped[str] = mapped_column(
        Enum(
            "preambulo",
            "fator",
            name="fre_fator_bucket",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    categoria: Mapped[str | None]
    titulo: Mapped[str | None] = mapped_column(Text)
    corpo: Mapped[str] = mapped_column(Text)
    hash: Mapped[str]
    hash_mascarado: Mapped[str]
    ordem: Mapped[int]
    offset_inicio: Mapped[int]
    offset_fim: Mapped[int]
    parser_versao: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FreParDiff(Base):
    """O diff de um par de FREs (empresa, ano_a→ano_b) — entidade persistida.

    Revisão adversarial do ciclo 9.2: sem persistir o CASAMENTO não se audita
    o matcher, não se recomputa classificação sem re-casar e a red flag não
    tem âncora estável. A chave de recompute registra doc+versão dos DOIS
    lados: reapresentação posterior re-executa o par (upsert na chave única)
    e os casamentos antigos são soft-supersedidos. `status=quarentena`
    (segmentação fora dos invariantes, seção escaneada/vazia) = par NÃO
    diffado e contado em pipeline_runs.erros — nunca red flag fantasma.
    """

    __tablename__ = "fre_par_diff"
    __table_args__ = (
        UniqueConstraint("company_id", "ano_a", "ano_b", "versao_pipeline"),
        Index("ix_fre_par_diff_company_id", "company_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    ano_a: Mapped[int]
    ano_b: Mapped[int]
    fre_doc_a_id: Mapped[int] = mapped_column(ForeignKey("fre_docs.id"))
    fre_doc_b_id: Mapped[int] = mapped_column(ForeignKey("fre_docs.id"))
    versao_a: Mapped[int]
    versao_b: Mapped[int]
    parser_versao: Mapped[str]
    matcher_versao: Mapped[str]
    status: Mapped[str] = mapped_column(
        Enum(
            "ok",
            "quarentena",
            name="fre_par_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    motivo_quarentena: Mapped[str | None]
    contadores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    vigente: Mapped[bool]
    superseded_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    versao_pipeline: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FreFatorCasamento(Base):
    """Um fator casado (ou órfão) entre os dois lados de um par — ciclo 9.2.

    Vocabulário fechado da revisão adversarial: `fundido`/`dividido` existem
    porque fusão 2→1 rotulada como "removido" seria red flag falsa;
    `alterado_numerico` (só troca de número/data, por hash mascarado + diff
    de sentenças) nunca vai ao LLM. `classificacao`/`justificativa` são a
    saída do LLM APENAS para `alterado` com sentença mudada (cache por
    hashes+prompt: recompute não re-paga); `novo`/`removido` viram red flag
    POR REGRA (§13.1 literal). `hunks` guarda a evidência dos DOIS lados.
    """

    __tablename__ = "fre_fator_casamentos"
    __table_args__ = (
        CheckConstraint("num_nonnulls(fator_a_id, fator_b_id) >= 1", name="uma_ponta"),
        UniqueConstraint("par_id", "fator_a_id", "fator_b_id", postgresql_nulls_not_distinct=True),
        Index("ix_fre_fator_casamentos_par_id", "par_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    par_id: Mapped[int] = mapped_column(ForeignKey("fre_par_diff.id"))
    fator_a_id: Mapped[int | None] = mapped_column(ForeignKey("fre_fatores.id"))
    fator_b_id: Mapped[int | None] = mapped_column(ForeignKey("fre_fatores.id"))
    status: Mapped[str] = mapped_column(
        Enum(
            "inalterado",
            "alterado",
            "alterado_numerico",
            "novo",
            "removido",
            "fundido",
            "dividido",
            name="fre_casamento_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    metodo: Mapped[str | None]
    score: Mapped[float | None]
    delta_ordem: Mapped[int | None]
    mudanca_categoria: Mapped[bool]
    classificacao: Mapped[str | None] = mapped_column(
        Enum(
            "material",
            "redacional",
            name="fre_casamento_classificacao",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    justificativa: Mapped[str | None] = mapped_column(Text)
    hunks: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    llm_prompt_versao: Mapped[str | None]
    vigente: Mapped[bool]
    superseded_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Alert(Base):
    """Alerta da taxonomia FECHADA §13.2 — fila de revisão humana (Etapa 10).

    O motor (alerts/gerar_alertas.py) é 100% determinístico e SÓ INSERE:
    alerta é artefato point-in-time de saída, nunca atualizado/deletado pelo
    recompute — o desvio DELIBERADO do padrão soft-supersede do repo. Por isso
    a UNIQUE (company_id, tipo, referencia) NÃO inclui versao_pipeline:
    re-régua dos sinais não re-alerta o mesmo fato do mundo (cooldown §13.2).
    Piloto (§7.6): todo alerta nasce `pendente_revisao`; o painel transiciona
    para aprovado/morto e o job de envio para enviado — únicos mutadores.
    Desvios do §12.2 registrados: +referencia (chave natural do cooldown),
    +detalhe (ponteiros de auditoria ao sinal; divergencia; historico),
    +data_evento (tempo-de-mundo, para corte e ordenação), +revisado_em,
    +enviado_em, +versao_pipeline (auditoria da régua que criou o alerta).
    `evidencias` (§13.2: todo alerta carrega ≥1) = lista de
    {rotulo, trecho, link, pagina | timestamp_inicio_seg}.
    """

    __tablename__ = "alerts"
    __table_args__ = (
        UniqueConstraint("company_id", "tipo", "referencia"),
        Index("ix_alerts_status_criado_em", "status", "criado_em"),
        Index("ix_alerts_company_id_criado_em", "company_id", "criado_em"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    tipo: Mapped[str] = mapped_column(
        Enum(
            "tom_drift",
            "promessa_abandonada",
            "divergencia_call_filing",
            "red_flag_nova",
            "fato_relevante_material",
            "atraso_documento",
            name="alert_tipo",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    severidade: Mapped[str] = mapped_column(
        Enum(
            "alta",
            "media_alta",
            "media",
            "baixa",
            name="alert_severidade",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    titulo: Mapped[str]
    corpo: Mapped[str] = mapped_column(Text)
    evidencias: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    referencia: Mapped[str]
    status: Mapped[str] = mapped_column(
        Enum(
            "pendente_revisao",
            "aprovado",
            "enviado",
            "morto",
            name="alert_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    detalhe: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    data_evento: Mapped[date | None] = mapped_column(Date)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revisado_por: Mapped[str | None]
    revisado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enviado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    feedback: Mapped[str | None] = mapped_column(
        Enum(
            "util",
            "inutil",
            name="alert_feedback",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    versao_pipeline: Mapped[str]


class Org(Base):
    """Gestora cliente (§12.2) — Etapa 11. No piloto existe 1 org seed."""

    __tablename__ = "orgs"

    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str]
    plano: Mapped[str]
    seats: Mapped[int]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class User(Base):
    """Usuário de uma org (§12.2). Auth real é pendência pré-deploy (§7.8)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"))
    email: Mapped[str] = mapped_column(unique=True)
    role: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Portfolio(Base):
    """Carteira de uma org (§12.2) — o filtro do briefing §16.3."""

    __tablename__ = "portfolios"
    __table_args__ = (UniqueConstraint("org_id", "nome"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"))
    nome: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PortfolioPosition(Base):
    """Posição da carteira — SEGREDO COMERCIAL da gestora (§7.8, §12.2).

    DELETE é SOFT (`removido_em` — "nada é deletado" §18 vale para dado de
    usuário; o histórico da carteira é auditoria). O UNIQUE é PARCIAL: uma
    posição VIVA por (carteira, empresa) — re-adicionar após remoção cria
    linha nova e preserva o histórico. Desvio §7.8 registrado: "cifrado em
    repouso" será cifra de disco/backup + RLS + auth na fase de deploy —
    cifrar `company_id` na coluna quebraria FK e joins (a posição É um FK);
    no piloto o app roda em 127.0.0.1 no laptop do founder.
    """

    __tablename__ = "portfolio_positions"
    __table_args__ = (
        Index(
            "uq_portfolio_positions_viva",
            "portfolio_id",
            "company_id",
            unique=True,
            postgresql_where=text("removido_em IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    lente: Mapped[str] = mapped_column(
        Enum(
            "equity",
            name="portfolio_lente",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    adicionado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    removido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    """Trilha de auditoria de mutações de usuário (§7.8, §12.2) — Etapa 11."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_quando", "quando"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    quem: Mapped[str]
    o_que: Mapped[str]
    quando: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    detalhe: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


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


class InsiderMove(Base):
    """Movimentação mensal de administradores e vinculados — CVM 44 (P2 pós-§17).

    Desvio §12.2 registrado (tabela pós-MVP): o CSV consolidado do VLMO não
    tem chave de linha (mesmo achado do IPE §15.11) — idempotência por
    CONTEÚDO via `hash_linha`; reapresentações CONVIVEM por `versao` (padrão
    financials §12.3) e a LEITURA usa a última por (empresa, mês). Quantidade
    pode ser NEGATIVA (posição vendida em opções — dado real da amostra).
    `data_entrega`/`protocolo_enet` vêm do arquivo individual (a ENTREGA do
    formulário = quando o mercado soube; point-in-time §15 do sinal; o
    protocolo confiável é o numProtocolo do link, nunca Protocolo_Entrega).
    """

    __tablename__ = "insider_moves"
    __table_args__ = (
        UniqueConstraint("company_id", "data_referencia", "versao", "hash_linha"),
        Index("ix_insider_moves_company_id_data_referencia", "company_id", "data_referencia"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    data_referencia: Mapped[date] = mapped_column(Date)
    versao: Mapped[int]
    data_entrega: Mapped[date | None] = mapped_column(Date)
    protocolo_enet: Mapped[int | None] = mapped_column(BigInteger)
    tipo_cargo: Mapped[str]
    tipo_movimentacao: Mapped[str]
    tipo_operacao: Mapped[str | None]
    tipo_ativo: Mapped[str | None]
    caracteristica: Mapped[str | None]
    intermediario: Mapped[str | None]
    data_movimentacao: Mapped[date | None] = mapped_column(Date)
    quantidade: Mapped[Decimal] = mapped_column(Numeric(24, 4))
    preco_unitario: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    volume: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    hash_linha: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Price(Base):
    """Cotação diária ajustada (pós-§17, trabalho P1 — preço-validador).

    Série de MERCADO, não derivado de LLM. DESVIO REGISTRADO do "nada é
    deletado": `fechamento_ajustado` é ATUALIZÁVEL por upsert — um provento
    reajusta a série INTEIRA retroativamente na fonte; guardar cada versão
    seria versionar o provedor, não o mundo. `fechamento` cru fica intocado.
    `company_id` NULL = benchmark (^BVSP). `fonte` deixa trocar Yahoo pela
    brapi paga (§4.3) sem migração.
    """

    __tablename__ = "prices"
    __table_args__ = (
        UniqueConstraint("simbolo", "data", "fonte"),
        Index("ix_prices_company_id_data", "company_id", "data"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    simbolo: Mapped[str]
    data: Mapped[date] = mapped_column(Date)
    fechamento: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    fechamento_ajustado: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    volume: Mapped[int | None] = mapped_column(BigInteger)
    fonte: Mapped[str]
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PipelineRun(Base):
    """Registro de execução de job de pipeline (§18: todo job, sem exceção).

    `detalhe` (Etapa 11.3, desvio §12.2 registrado): parâmetros do run que
    guardas de idempotência precisam reler — ex.: o briefing grava
    {"briefing_data": "AAAA-MM-DD", "enviados": n} e a guarda é pela DATA DO
    BRIEFING, nunca pelo relógio de parede do run (bug real do e2e).
    """

    __tablename__ = "pipeline_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    job: Mapped[str]
    iniciado: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    terminado: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str]
    docs_processados: Mapped[int]
    erros: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    custo_llm: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    detalhe: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
