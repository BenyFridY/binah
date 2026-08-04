"""DTOs de resposta da API do dossiê (§16.1) — o contrato que o pytest congela.

Frontend (web/) espelha estes shapes em src/tipos.ts; mudar aqui é mudar o
contrato — os testes de tests/test_api_*.py existem para acusar.
"""

from pydantic import BaseModel


class Saude(BaseModel):
    ok: bool
    versoes: dict[str, str]
    # cobertura real por fonte (contada do banco): empresas, com_documentos,
    # com_balancos, com_calls — a UI responde "temos tudo?" com estes números
    cobertura: dict[str, int]
    # recência global da base (caso DIRR3: cargas paradas = dossiê velho sem
    # avisar): última data de documentos e de preços, ISO ou None sem dado
    base_ate: dict[str, str | None] = {}


class EmpresaResumo(BaseModel):
    codigo_cvm: int
    nome_pregao: str
    setor: str | None
    situacao: str
    tickers: list[str]  # papéis negociados na B3 (company_aliases tipo=ticker)
    na_carteira: bool
    tem_calls: bool  # cobertura profunda (tom/promessas) existe para esta empresa


class TickerPreco(BaseModel):
    simbolo: str
    fechamento: float | None  # último fechamento carregado (Yahoo); None = sem série
    data: str | None  # AAAA-MM-DD do fechamento


class Cabecalho(BaseModel):
    codigo_cvm: int
    nome_pregao: str
    setor: str | None
    situacao: str
    tickers: list[TickerPreco]
    ultima_atualizacao: dict[str, str | None]  # por fonte (documentos, fre, tom, red_flags)
    contagens: dict[str, int]
    disclaimer: str


class PontoSerie(BaseModel):
    transcript_id: int
    periodo: str
    event_type: str
    speaker: str
    cargo: str | None
    confianca: int
    hedging: int
    evasao: int
    especificidade: int
    incerto: bool
    degradado: bool
    origem: str | None  # propria | mz | ri | ipe (§4.4.4)
    idioma: str | None


class Marcador(BaseModel):
    tipo: str  # troca_speaker | troca_fonte | drift_confirmado
    periodo: str | None
    descricao: str
    recente: bool = False  # dentro da janela de recência do placar (gap-3-2)


class SerieTom(BaseModel):
    serie: list[PontoSerie]
    marcadores: list[Marcador]
    quarentenas: int  # transcripts sem período derivável — visíveis, nunca mudos
    estado: str  # ok | em_formacao | degradado (§7.7)


class DimensaoDetalhe(BaseModel):
    nota: int
    justificativa: str
    trecho: str
    timestamp_inicio_seg: float


class DetalheTom(BaseModel):
    speaker: str
    link: str | None
    dimensoes: dict[str, DimensaoDetalhe]


class Evidencia(BaseModel):
    trecho: str | None
    link: str | None
    pagina: int | None
    timestamp_inicio_seg: float | None


class StatusPeriodo(BaseModel):
    periodo: str
    status: str
    valor: str | None


class ConfrontoPromessa(BaseModel):
    """Prometido x entregue (P3.3): veredito determinístico sobre o alvo estruturado."""

    status: str  # cumprida | estourada | no_prazo | venceu_sem_dado | nao_confrontavel
    alvo: str | None  # o prometido em uma linha humana; None quando não mapeável
    realizado: float | None
    unidade: str | None
    periodo: str | None
    metodo: str | None
    motivo: str | None


class Promessa(BaseModel):
    metrica: str
    texto_original: str
    prazo_declarado: str | None
    periodo_origem: str
    status_atual: str
    dormente: bool  # sem menção nos últimos 4 trimestres da própria empresa
    vencida: bool  # horizonte declarado já passou — guidance encerrada, não é promessa viva
    prazo_fim: str | None  # AAAA-MM-DD do fim do horizonte (declarado ou estimado)
    historico: list[StatusPeriodo]
    evidencia: Evidencia
    confronto: ConfrontoPromessa | None = None  # só quando o alvo foi estruturado (P3.3)


class RedFlagItem(BaseModel):
    tipo: str
    severidade: str
    quando: str  # data_abertura ISO ou, sem data, o período de abertura
    resumo: str | None  # manchete curada (ex.: "Fator de risco novo: Endividamento")
    trecho: str | None  # evidência literal — fica secundária ao resumo
    link: str | None
    ativa: bool
    recente: bool  # abriu no último ano — evento antigo não é pendência atual


class DocumentoItem(BaseModel):
    data_entrega: str
    categoria: str
    tipo: str | None
    assunto: str | None
    versao: int
    substituido: bool
    link: str


class PaginaDocumentos(BaseModel):
    total: int
    pagina: int
    itens: list[DocumentoItem]


class InsiderMes(BaseModel):
    mes: str  # AAAA-MM-01
    cargo: str
    comprado: float
    vendido: float
    saldo_inicial: float | None
    pct_saldo_vendido: float | None
    data_entrega: str | None
    relevante: bool  # régua v0: >= 20% do saldo no mês (≈P90 real)
    # saldo do formulário não concilia com nenhum vizinho (caso DIRR3):
    # o % fica em branco e a tabela diz o porquê
    saldo_suspeito: bool = False


class AchadoDizerFazer(BaseModel):
    trimestre: str
    mes: str
    cargo: str
    pct_saldo_vendido: float
    confianca_media: float  # tom da call do MESMO trimestre (régua vigente)
    recente: bool = False  # dentro da janela de recência do placar (gap-3-2)


class InsidersResposta(BaseModel):
    meses: list[InsiderMes]
    dizer_fazer: list[AchadoDizerFazer]


class PontoAluguel(BaseModel):
    data: str  # AAAA-MM-DD
    saldo_quantidade: float
    saldo_brl: float | None


class SerieAluguel(BaseModel):
    ticker: str
    pontos: list[PontoAluguel]  # linha 'Total' da B3, em ordem de data
    saldo_atual_brl: float | None
    variacao_pct: float | None  # último vs primeiro da janela disponível
    days_to_cover: float | None  # saldo / volume diário mediano (21 pregões)


class AluguelResposta(BaseModel):
    series: list[SerieAluguel]
    nota: str


class PontoDebenture(BaseModel):
    data: str  # AAAA-MM-DD
    taxa: float  # taxa indicativa ANBIMA (% a.a.)


class SerieDebenture(BaseModel):
    codigo: str
    indice: str  # texto real da ANBIMA ("DI + 1,6%", "IPCA + 3,9%")
    familia: str  # "DI+" | "IPCA+" | "PREFIXADO" | "%DI" | "OUTRO"
    vencimento: str | None  # AAAA-MM-DD
    pontos: list[PontoDebenture]  # só dias com taxa indicativa
    taxa_atual: float | None
    variacao_bps: float | None  # última - primeira da janela disponível
    percentual_pu_par: float | None  # <100 = mercado descontando o papel


class DebenturesResposta(BaseModel):
    series: list[SerieDebenture]  # maior variação absoluta primeiro
    nota: str


class IndicadorNumero(BaseModel):
    chave: str
    rotulo: str
    valor: float | None  # None = n/d (motivo_nd explica)
    unidade: str  # "R$" | "R$/ação" | "%" | "x" | "ações"
    periodo: str | None
    metodo: str | None  # None = oficial direto da CVM; senão, a derivação
    motivo_nd: str | None


class PontoNumero(BaseModel):
    periodo: str  # "2025T4"
    valor: float


class SerieNumeros(BaseModel):
    metrica: str
    rotulo: str
    unidade: str
    pontos: list[PontoNumero]


class NumerosResposta(BaseModel):
    indicadores: list[IndicadorNumero]  # em ordem de exibição
    series: list[SerieNumeros]  # últimos trimestres, p/ sparklines
    nota: str  # explicador global: fonte oficial + aviso sobre derivados


class DescontoPlacar(BaseModel):
    # tom_drift|promessa_abandonada|guidance_estourada|red_flag|insider_venda|fato_relevante
    tipo: str
    descricao: str
    quando: str
    pontos: int  # negativo — o placar é 100 + soma


class PilarCobertura(BaseModel):
    pilar: str  # insider | fato_relevante | mudanca_fator_risco | tom | promessa | guidance
    avaliavel: bool  # havia dado para este pilar descontar? (ausência não é saúde)
    motivo: str | None  # por que não é avaliável — dito, nunca mudo
    # caso DIRR3: "avaliável" não diz IDADE — a última observação da FONTE
    # (evento/entrega, nunca ingestão), ISO; None sem dado ou fora do dossiê
    ultima_observacao: str | None = None


class PlacarResposta(BaseModel):
    valor: int  # 0..100; 100 = nada fora do padrão nos últimos 12 meses
    descontos: list[DescontoPlacar]
    cobertura: list[PilarCobertura]  # quais pilares eram avaliáveis para esta empresa
    nota: str


class PlacarResumo(BaseModel):
    codigo_cvm: int
    valor: int
    # api-3/web-3: 100-por-falta-de-dado tem que ser distinguível de
    # 100-impecável já no ranking (0-6 pilares sem dado ingerido/avaliável)
    pilares_sem_dado: int = 0


class EventoBriefing(BaseModel):
    codigo_cvm: int
    nome_empresa: str
    categoria: str  # alerta | documento | red_flag
    linha: str
    link: str


class BriefingPreview(BaseModel):
    data: str  # dia D (a janela coberta é o dia D-1 em America/Sao_Paulo)
    carteira: str
    eventos: list[EventoBriefing]  # vazio = o job não enviaria e-mail
