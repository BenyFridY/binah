// Espelho tipado dos DTOs de api/esquemas.py — o contrato congelado no pytest.

export interface Saude {
  ok: boolean;
  versoes: Record<string, string>;
  cobertura: Record<string, number>;
  base_ate: Record<string, string | null>; // recência global: documentos, precos
}
export interface EmpresaResumo {
  codigo_cvm: number;
  nome_pregao: string;
  setor: string | null;
  situacao: string;
  tickers: string[];
  na_carteira: boolean;
  tem_calls: boolean;
}
export interface Cabecalho {
  codigo_cvm: number;
  nome_pregao: string;
  setor: string | null;
  situacao: string;
  tickers: TickerPreco[];
  ultima_atualizacao: Record<string, string | null>;
  contagens: Record<string, number>;
  disclaimer: string;
}
export interface PontoSerie {
  transcript_id: number;
  periodo: string;
  event_type: string;
  speaker: string;
  cargo: string | null;
  confianca: number;
  hedging: number;
  evasao: number;
  especificidade: number;
  incerto: boolean;
  degradado: boolean;
  origem: string | null;
  idioma: string | null;
}
export interface Marcador {
  tipo: string;
  periodo: string | null;
  descricao: string;
  recente: boolean;
}
export interface SerieTom {
  serie: PontoSerie[];
  marcadores: Marcador[];
  quarentenas: number;
  estado: string;
}
export interface DimensaoDetalhe {
  nota: number;
  justificativa: string;
  trecho: string;
  timestamp_inicio_seg: number;
}
export interface DetalheTom {
  speaker: string;
  link: string | null;
  dimensoes: Record<string, DimensaoDetalhe>;
}
export interface Evidencia {
  trecho: string | null;
  link: string | null;
  pagina: number | null;
  timestamp_inicio_seg: number | null;
}
export interface StatusPeriodo {
  periodo: string;
  status: string;
  valor: string | null;
}
export interface TickerPreco {
  simbolo: string;
  fechamento: number | null;
  data: string | null;
}
export interface PontoAluguel {
  data: string;
  saldo_quantidade: number;
  saldo_brl: number | null;
}
export interface SerieAluguel {
  ticker: string;
  pontos: PontoAluguel[];
  saldo_atual_brl: number | null;
  variacao_pct: number | null;
  days_to_cover: number | null;
}
export interface AluguelResposta {
  series: SerieAluguel[];
  nota: string;
}
export interface PontoDebenture {
  data: string;
  taxa: number;
}
export interface SerieDebenture {
  codigo: string;
  indice: string;
  familia: string; // "DI+" | "IPCA+" | "PREFIXADO" | "%DI" | "OUTRO"
  vencimento: string | null;
  pontos: PontoDebenture[];
  taxa_atual: number | null;
  variacao_bps: number | null;
  percentual_pu_par: number | null;
}
export interface DebenturesResposta {
  series: SerieDebenture[];
  nota: string;
}
export interface ConfrontoPromessa {
  status: string; // cumprida | estourada | no_prazo | venceu_sem_dado | nao_confrontavel
  alvo: string | null;
  realizado: number | null;
  unidade: string | null;
  periodo: string | null;
  metodo: string | null;
  motivo: string | null;
}
export interface Promessa {
  metrica: string;
  texto_original: string;
  prazo_declarado: string | null;
  periodo_origem: string;
  status_atual: string;
  dormente: boolean;
  vencida: boolean;
  prazo_fim: string | null;
  historico: StatusPeriodo[];
  evidencia: Evidencia;
  confronto: ConfrontoPromessa | null;
}
export interface RedFlagItem {
  tipo: string;
  severidade: string;
  quando: string;
  resumo: string | null;
  trecho: string | null;
  link: string | null;
  ativa: boolean;
  recente: boolean;
}
export interface DocumentoItem {
  data_entrega: string;
  categoria: string;
  tipo: string | null;
  assunto: string | null;
  versao: number;
  substituido: boolean;
  link: string;
}
export interface PaginaDocumentos {
  total: number;
  pagina: number;
  itens: DocumentoItem[];
}
export interface InsiderMes {
  saldo_suspeito: boolean; // saldo do formulário não concilia — % fica em branco
  mes: string;
  cargo: string;
  comprado: number;
  vendido: number;
  saldo_inicial: number | null;
  pct_saldo_vendido: number | null;
  data_entrega: string | null;
  relevante: boolean;
}
export interface AchadoDizerFazer {
  trimestre: string;
  mes: string;
  cargo: string;
  pct_saldo_vendido: number;
  confianca_media: number;
  recente: boolean;
}
export interface InsidersResposta {
  meses: InsiderMes[];
  dizer_fazer: AchadoDizerFazer[];
}
export interface IndicadorNumero {
  chave: string;
  rotulo: string;
  valor: number | null;
  unidade: string;
  periodo: string | null;
  metodo: string | null;
  motivo_nd: string | null;
}
export interface PontoNumero {
  periodo: string;
  valor: number;
}
export interface SerieNumeros {
  metrica: string;
  rotulo: string;
  unidade: string;
  pontos: PontoNumero[];
}
export interface NumerosResposta {
  indicadores: IndicadorNumero[];
  series: SerieNumeros[];
  nota: string;
}
export interface DescontoPlacar {
  tipo: string;
  descricao: string;
  quando: string;
  pontos: number;
}
export interface PilarCobertura {
  pilar: string; // insider | fato_relevante | mudanca_fator_risco | tom | promessa | guidance
  avaliavel: boolean;
  motivo: string | null;
  ultima_observacao: string | null; // data da fonte (evento/entrega), nunca da ingestão
}
export interface PlacarResposta {
  valor: number;
  descontos: DescontoPlacar[];
  cobertura: PilarCobertura[];
  nota: string;
}
export interface PlacarResumo {
  codigo_cvm: number;
  valor: number;
  pilares_sem_dado: number; // 0-6 — 100 sem dado não é 100 impecável (web-3)
}
export interface CarteiraResumo {
  id: number;
  nome: string;
  org_id: number;
}
export interface PosicaoResumo {
  codigo_cvm: number;
  nome_pregao: string;
  adicionado_em: string;
}

export async function buscar<T>(caminho: string): Promise<T> {
  const resposta = await fetch(caminho);
  if (!resposta.ok) throw new Error(`${resposta.status} em ${caminho}`);
  return (await resposta.json()) as T;
}

export async function mutar<T>(caminho: string, metodo: string, corpo?: unknown): Promise<T> {
  const resposta = await fetch(caminho, {
    method: metodo,
    headers: corpo ? { "Content-Type": "application/json" } : undefined,
    body: corpo ? JSON.stringify(corpo) : undefined,
  });
  if (!resposta.ok) throw new Error(`${resposta.status} em ${caminho}`);
  return (await resposta.json()) as T;
}
