import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceDot,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  buscar,
  type AluguelResposta,
  type DebenturesResposta,
  type Cabecalho,
  type ConfrontoPromessa,
  type DetalheTom,
  type IndicadorNumero,
  type InsidersResposta,
  type NumerosResposta,
  type PaginaDocumentos,
  type PlacarResposta,
  type Promessa,
  type RedFlagItem,
  type SerieTom,
} from "../api";
import { anosDeDocumentos } from "../anosDocumentos";
import { fmtData, fmtDataOuPeriodo, fmtMesAno, fmtPct } from "../formatos";
import { DIMENSOES_CORES, VIZ } from "../tokens";

// Paleta categórica validada contra a superfície escura (tokens.ts): ordem fixa;
// a identidade da série mora no ponto colorido ao lado do título, não no texto.
const DIMENSOES = [
  { chave: "confianca", rotulo: "confiança", direcao: "cair é piorar", cor: DIMENSOES_CORES.confianca },
  { chave: "hedging", rotulo: "hedging", direcao: "subir é piorar", cor: DIMENSOES_CORES.hedging },
  { chave: "evasao", rotulo: "evasão", direcao: "subir é piorar", cor: DIMENSOES_CORES.evasao },
  { chave: "especificidade", rotulo: "especificidade", direcao: "cair é piorar", cor: DIMENSOES_CORES.especificidade },
] as const;

const FONTES = [
  { chave: "documentos", rotulo: "documentos CVM" },
  { chave: "fre", rotulo: "formulário de referência" },
  { chave: "tom", rotulo: "calls de resultado" },
  { chave: "red_flags", rotulo: "red flags" },
  { chave: "precos", rotulo: "preços (B3)" },
  { chave: "insider", rotulo: "insiders (CVM 44)" },
] as const;

// caso DIRR3: "avaliável" não diz idade — acima destes limites, o dado velho
// se declara (call é trimestral: 1 tri + folga; insider é mensal + entrega;
// FRE é anual)
const LIMITE_DIAS_PILAR: Record<string, number> = {
  tom: 120,
  promessa: 120,
  guidance: 120,
  insider: 60,
  fato_relevante: 60,
  mudanca_fator_risco: 400,
};

function diasDesde(iso: string): number {
  return Math.floor((Date.now() - new Date(`${iso.slice(0, 10)}T12:00:00`).getTime()) / 86_400_000);
}

// abas do dossiê: a página deixou de ser um rolo — cada leitura tem seu lugar
const ABAS = [
  { id: "visao", rotulo: "visão geral" },
  { id: "numeros", rotulo: "números" },
  { id: "tom", rotulo: "tom das calls" },
  { id: "promessas", rotulo: "promessas" },
  { id: "eventos", rotulo: "eventos" },
  { id: "documentos", rotulo: "documentos" },
] as const;
type AbaId = (typeof ABAS)[number]["id"];

// heros de números: destaque + par de apoio (rótulo curto)
const HEROS: { chave: string; sub?: { chave: string; rotulo: string } }[] = [
  { chave: "receita_ltm", sub: { chave: "receita_yoy", rotulo: "a/a" } },
  { chave: "ebitda_ltm", sub: { chave: "margem_ebitda_ltm", rotulo: "margem" } },
  { chave: "lucro_liquido_ltm", sub: { chave: "lpa_ltm", rotulo: "LPA" } },
  { chave: "roe", sub: { chave: "margem_liquida_ltm", rotulo: "margem líq." } },
  { chave: "net_debt_ebitda", sub: { chave: "divida_liquida", rotulo: "dívida líq." } },
  { chave: "p_l", sub: { chave: "p_vp", rotulo: "P/VP" } },
  { chave: "ev_ebitda", sub: { chave: "market_cap", rotulo: "valor de mercado" } },
  { chave: "dividend_yield", sub: { chave: "payout", rotulo: "payout" } },
  { chave: "fcf_yield", sub: { chave: "fcf_ltm", rotulo: "FCF 12m" } },
];

function fmtNumero(ind: IndicadorNumero | undefined, comSinal = false): string {
  if (!ind || ind.valor == null) return "n/d";
  const v = ind.valor;
  const sinal = comSinal && v > 0 ? "+" : "";
  if (ind.unidade === "R$") {
    const abs = Math.abs(v);
    if (abs >= 1e9)
      return `R$ ${(v / 1e9).toLocaleString("pt-BR", { maximumFractionDigits: 2 })} bi`;
    if (abs >= 1e6)
      return `R$ ${(v / 1e6).toLocaleString("pt-BR", { maximumFractionDigits: 0 })} mi`;
    return `R$ ${v.toLocaleString("pt-BR", { maximumFractionDigits: 0 })}`;
  }
  if (ind.unidade === "%")
    return `${sinal}${v.toLocaleString("pt-BR", { maximumFractionDigits: 1 })}%`;
  if (ind.unidade === "x")
    return `${v.toLocaleString("pt-BR", { maximumFractionDigits: 2 })}x`;
  if (ind.unidade === "R$/ação")
    return `R$ ${v.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  if (ind.unidade === "ações")
    return `${(v / 1e6).toLocaleString("pt-BR", { maximumFractionDigits: 0 })} mi`;
  return v.toLocaleString("pt-BR");
}

function fmtPonto(valor: number, unidade: string): string {
  if (unidade === "%") return `${valor.toLocaleString("pt-BR", { maximumFractionDigits: 1 })}%`;
  const abs = Math.abs(valor);
  if (abs >= 1e9) return `R$ ${(valor / 1e9).toLocaleString("pt-BR", { maximumFractionDigits: 2 })} bi`;
  if (abs >= 1e6) return `R$ ${(valor / 1e6).toLocaleString("pt-BR", { maximumFractionDigits: 0 })} mi`;
  return valor.toLocaleString("pt-BR");
}

// prometido × entregue (P3.3): realizado na unidade do alvo estruturado
function fmtRealizado(valor: number, unidade: string | null): string {
  const num = valor.toLocaleString("pt-BR", { maximumFractionDigits: 2 });
  if (unidade === "pct") return `${num}%`;
  if (unidade === "brl_milhoes") return `R$ ${num} mi`;
  if (unidade === "x") return `${num}x`;
  return num;
}

const CHIP_CONFRONTO: Record<string, { classe: string; rotulo: string }> = {
  cumprida: { classe: "completa", rotulo: "cumpriu" },
  estourada: { classe: "media", rotulo: "estourou" },
  no_prazo: { classe: "neutro", rotulo: "no prazo" },
  venceu_sem_dado: { classe: "baixa", rotulo: "venceu sem dado" },
};

// enums NUNCA chegam crus na tela — todo valor de domínio tem rótulo humano
const ESTADO_SERIE: Record<string, string> = {
  ok: "série ok",
  em_formacao: "em formação",
  degradado: "degradada",
};
const STATUS_PROMESSA: Record<string, string> = {
  abandonada_silenciosamente: "abandonada",
  pendente: "pendente",
  reafirmada: "reafirmada",
  revisada: "revisada",
  cumprida: "cumprida",
};
const SEVERIDADE_HUMANA: Record<string, string> = {
  alta: "alta",
  media_alta: "média-alta",
  media: "média",
  baixa: "baixa",
};

const ROTULO_PILAR: Record<string, string> = {
  tom: "tom das calls",
  promessa: "promessas",
  guidance: "guidance vs realizado",
  insider: "insiders (CVM 44)",
  fato_relevante: "fatos relevantes",
  mudanca_fator_risco: "fatores de risco (FRE)",
};

function renderConfronto(c: ConfrontoPromessa | null) {
  if (!c) {
    return (
      <span
        className="nota"
        title="alvo ainda não estruturado — a fala não trouxe número verificável"
      >
        sem alvo
      </span>
    );
  }
  if (c.status === "nao_confrontavel" || !c.alvo) {
    return <span className="nota" title={c.motivo ?? undefined}>—</span>;
  }
  const chip = CHIP_CONFRONTO[c.status] ?? {
    classe: "neutro",
    rotulo: c.status.replaceAll("_", " "),
  };
  return (
    <span title={c.metodo ?? c.motivo ?? undefined}>
      <span className={`chip ${chip.classe}`}>{chip.rotulo}</span>{" "}
      <span className="nota">
        {c.alvo}
        {c.realizado != null && <> → entregue {fmtRealizado(c.realizado, c.unidade)}</>}
      </span>
    </span>
  );
}

export function Dossie() {
  const { codigoCvm } = useParams();
  const [cab, setCab] = useState<Cabecalho | null>(null);
  const [tom, setTom] = useState<SerieTom | null>(null);
  const [promessas, setPromessas] = useState<Promessa[]>([]);
  const [flags, setFlags] = useState<RedFlagItem[]>([]);
  const [insiders, setInsiders] = useState<InsidersResposta | null>(null);
  const [aluguel, setAluguel] = useState<AluguelResposta | null>(null);
  const [deb, setDeb] = useState<DebenturesResposta | null>(null);
  const [nums, setNums] = useState<NumerosResposta | null>(null);
  const [placar, setPlacar] = useState<PlacarResposta | null>(null);
  const [docs, setDocs] = useState<PaginaDocumentos | null>(null);
  const [filtroDoc, setFiltroDoc] = useState({ categoria: "", q: "", ano: "", pagina: 1 });
  const [filtroFlag, setFiltroFlag] = useState("recentes");
  const [verAdormecidas, setVerAdormecidas] = useState(false);
  const [verEncerradas, setVerEncerradas] = useState(false);
  const [speaker, setSpeaker] = useState<string>("");
  const [detalhe, setDetalhe] = useState<DetalheTom | null>(null);
  const [erro, setErro] = useState(false);
  const [aba, setAba] = useState<AbaId>(() => {
    const hash = window.location.hash.replace("#", "");
    return ABAS.some((a) => a.id === hash) ? (hash as AbaId) : "visao";
  });

  function trocarAba(id: AbaId) {
    setAba(id);
    window.history.replaceState(null, "", `#${id}`);
  }

  // deep-link vivo: mudar o #hash com a página aberta (link colado, voltar/avançar)
  // também troca a aba — sem isto só o hash do primeiro load contava
  useEffect(() => {
    const aoMudarHash = () => {
      const hash = window.location.hash.replace("#", "");
      if (ABAS.some((a) => a.id === hash)) setAba(hash as AbaId);
    };
    window.addEventListener("hashchange", aoMudarHash);
    return () => window.removeEventListener("hashchange", aoMudarHash);
  }, []);

  useEffect(() => {
    if (!codigoCvm) return;
    // web-1: o cabeçalho gateia a página; se o fetch falha (deep-link inválido,
    // 404/500, rede) sem .catch, `cab` fica null e a tela trava em "carregando…"
    // para sempre. Falha do cabeçalho vira estado de erro recuperável; as demais
    // seções degradam em silêncio (nunca unhandled rejection).
    setErro(false);
    const silenciar = () => {};
    void buscar<Cabecalho>(`/api/empresas/${codigoCvm}/dossie`)
      .then(setCab)
      .catch(() => setErro(true));
    void buscar<SerieTom>(`/api/empresas/${codigoCvm}/tom`).then(setTom).catch(silenciar);
    void buscar<Promessa[]>(`/api/empresas/${codigoCvm}/promessas`)
      .then(setPromessas)
      .catch(silenciar);
    void buscar<RedFlagItem[]>(`/api/empresas/${codigoCvm}/red-flags`)
      .then(setFlags)
      .catch(silenciar);
    void buscar<InsidersResposta>(`/api/empresas/${codigoCvm}/insiders`)
      .then(setInsiders)
      .catch(silenciar);
    void buscar<AluguelResposta>(`/api/empresas/${codigoCvm}/aluguel`)
      .then(setAluguel)
      .catch(silenciar);
    void buscar<DebenturesResposta>(`/api/empresas/${codigoCvm}/debentures`)
      .then(setDeb)
      .catch(silenciar);
    void buscar<NumerosResposta>(`/api/empresas/${codigoCvm}/numeros`)
      .then(setNums)
      .catch(silenciar);
    void buscar<PlacarResposta>(`/api/empresas/${codigoCvm}/placar`)
      .then(setPlacar)
      .catch(silenciar);
  }, [codigoCvm]);
  useEffect(() => {
    if (!codigoCvm) return;
    const parametros = new URLSearchParams();
    if (filtroDoc.categoria) parametros.set("categoria", filtroDoc.categoria);
    if (filtroDoc.q) parametros.set("q", filtroDoc.q);
    if (filtroDoc.ano) {
      parametros.set("de", `${filtroDoc.ano}-01-01`);
      parametros.set("ate", `${filtroDoc.ano}-12-31`);
    }
    parametros.set("pagina", String(filtroDoc.pagina));
    void buscar<PaginaDocumentos>(`/api/empresas/${codigoCvm}/documentos?${parametros.toString()}`)
      .then(setDocs)
      .catch(() => {});
  }, [codigoCvm, filtroDoc]);

  const speakers = useMemo(
    () => [...new Set((tom?.serie ?? []).map((p) => p.speaker))].sort(),
    [tom],
  );
  const speakerAtivo = speaker || speakers[0] || "";
  const dados = useMemo(
    () => (tom?.serie ?? []).filter((p) => p.speaker === speakerAtivo),
    [tom, speakerAtivo],
  );
  const degradada = dados.length > 0 && dados.every((p) => p.degradado);
  const drifts = (tom?.marcadores ?? []).filter((m) => m.tipo === "drift_confirmado");
  const trocas = (tom?.marcadores ?? []).filter((m) => m.tipo === "troca_speaker");
  const abandonadas = promessas.filter((p) => p.status_atual === "abandonada_silenciosamente");
  const flagsRecentes = flags.filter((f) => f.ativa && f.recente);
  // gap-3-2: o painel "atenção agora" alinha à recência do placar (calculada no
  // servidor) — só drift/venda recente e promessa abandonada ainda VIVA. As
  // variáveis acima (gráfico de tom, contagem do cabeçalho) seguem completas.
  const driftsAtencao = drifts.filter((m) => m.recente);
  const abandonadasAtencao = abandonadas.filter((p) => !p.dormente && !p.vencida);
  const dizerFazerAtencao = (insiders?.dizer_fazer ?? []).filter((a) => a.recente);
  const ultimaMencao = (p: Promessa) =>
    p.historico.length > 0 ? p.historico[p.historico.length - 1].periodo : p.periodo_origem;
  const porMencao = (lista: Promessa[]) =>
    [...lista].sort((a, b) => ultimaMencao(b).localeCompare(ultimaMencao(a)));
  const vivas = porMencao(promessas.filter((p) => !p.dormente && !p.vencida));
  const encerradas = porMencao(promessas.filter((p) => !p.dormente && p.vencida));
  const adormecidas = porMencao(promessas.filter((p) => p.dormente));
  const anosFlags = [...new Set(flags.map((f) => f.quando.slice(0, 4)))].sort().reverse();
  const flagsVisiveis = [
    ...(filtroFlag === "recentes"
      ? flags.filter((f) => f.recente)
      : filtroFlag === "todas"
        ? flags
        : flags.filter((f) => f.quando.slice(0, 4) === filtroFlag)),
  ].sort((a, b) => b.quando.localeCompare(a.quando));
  const anosDocs = anosDeDocumentos(new Date().getFullYear());
  const numeroPorChave = useMemo(() => {
    const mapa = new Map<string, IndicadorNumero>();
    for (const item of nums?.indicadores ?? []) mapa.set(item.chave, item);
    return mapa;
  }, [nums]);
  const temNumeros = (nums?.indicadores ?? []).some((i) => i.valor != null);

  function renderHero({ chave, sub }: (typeof HEROS)[number]) {
    const ind = numeroPorChave.get(chave);
    if (!ind) return null;
    const apoio = sub ? numeroPorChave.get(sub.chave) : undefined;
    const dica = [ind.periodo, ind.metodo ?? "oficial CVM", ind.motivo_nd]
      .filter(Boolean)
      .join(" · ");
    return (
      <div key={chave} className="hero" title={dica}>
        <div className={`valor ${ind.valor == null ? "vazio" : ""}`}>
          {fmtNumero(ind, chave.endsWith("_yoy"))}
          {ind.metodo && <span className="deriv">≈</span>}
        </div>
        <div className="rotulo">{ind.rotulo}</div>
        {apoio && apoio.valor != null && (
          <div className="sub">
            {sub!.rotulo} {fmtNumero(apoio, sub!.chave.endsWith("_yoy"))}
          </div>
        )}
      </div>
    );
  }

  function abrirDetalhe(transcriptId: number, quem: string) {
    if (!codigoCvm) return;
    void buscar<DetalheTom>(
      `/api/empresas/${codigoCvm}/tom/${transcriptId}/speakers/${encodeURIComponent(quem)}`,
    )
      .then(setDetalhe)
      .catch(() => setDetalhe(null));
  }

  if (erro)
    return (
      <main className="pagina">
        <Link className="volta" to="/">
          ← carteira
        </Link>
        <p className="nota">
          Este dossiê não pôde ser carregado. Confira o código da empresa ou recarregue a
          página; se persistir, avise o operador.
        </p>
      </main>
    );
  if (!cab) return <main className="pagina">carregando…</main>;
  const fontes = FONTES.map((f) => {
    const data = cab.ultima_atualizacao[f.chave];
    return `${f.rotulo} ${data ? `(até ${fmtData(data)})` : "(sem dados)"}`;
  }).join(" · ");
  return (
    <main className="pagina">
      <header className="cabecalho">
        <Link className="volta" to="/">
          ← carteira
        </Link>
        <div className="eyebrow">
          dossiê · {cab.setor ?? "setor n/d"} · situação {cab.situacao.toLowerCase()}
        </div>
        <h1>{cab.nome_pregao}</h1>
        {cab.tickers.length > 0 && (
          <div className="tickers">
            {cab.tickers.map((t) => (
              <span key={t.simbolo} className="ticker-chip" title={t.data ? `fechamento de ${t.data}` : "sem série de preço carregada"}>
                <strong>{t.simbolo}</strong>
                {t.fechamento != null && (
                  <>
                    {" "}R${" "}
                    {t.fechamento.toLocaleString("pt-BR", {
                      minimumFractionDigits: 2,
                      maximumFractionDigits: 2,
                    })}
                  </>
                )}
              </span>
            ))}
          </div>
        )}
        <p className="explica">
          Tudo que a Binah leu sobre esta empresa — cada achado com link para a fonte.
        </p>
        <details className="como-ler">
          <summary>fontes acompanhadas</summary>
          <p className="nota">{fontes}</p>
        </details>
        <div className="fatos">
          <div className="fato">
            <div
              className={`valor placar-num ${placar && placar.valor < 70 ? "quente" : ""} ${
                placar && placar.valor >= 70 && placar.valor < 90 ? "morno" : ""
              }`}
            >
              {placar ? placar.valor : "—"}
            </div>
            <div className="rotulo">placar Binah (12m)</div>
          </div>
          <div className="fato">
            <div className={`valor ${(cab.contagens.red_flags_recentes ?? 0) > 0 ? "quente" : ""}`}>
              {cab.contagens.red_flags_recentes}
            </div>
            <div className="rotulo">red flags recentes (12m)</div>
          </div>
          <div className="fato">
            <div className={`valor ${abandonadas.length > 0 ? "quente" : ""}`}>
              {abandonadas.length}
            </div>
            <div className="rotulo">promessas sumidas</div>
          </div>
          <div className="fato">
            <div className="valor">{cab.contagens.promessas_vivas}</div>
            <div className="rotulo">promessas vivas</div>
          </div>
          <div className="fato">
            <div className="valor">{cab.contagens.documentos}</div>
            <div className="rotulo">documentos CVM</div>
          </div>
        </div>
        {placar && (
          <details className="placar-detalhe">
            <summary>
              {placar.valor === 100
                ? placar.cobertura.some((p) => !p.avaliavel)
                  ? `placar 100 nos pilares cobertos — ${
                      placar.cobertura.filter((p) => !p.avaliavel).length
                    } sem dado`
                  : "placar 100 — nada fora do padrão nos últimos 12 meses"
                : `como o placar chegou a ${placar.valor} (${placar.descontos.length} desconto${
                    placar.descontos.length > 1 ? "s" : ""
                  })`}
            </summary>
            {placar.descontos.map((d, i) => (
              <div key={i} className="desconto">
                <span className="pontos">{d.pontos}</span> {d.descricao}
              </div>
            ))}
            {placar.cobertura.some((p) => !p.avaliavel) && (
              <p className="cobertura-nota">
                sem cobertura de{" "}
                {placar.cobertura
                  .filter((p) => !p.avaliavel)
                  .map((p) => ROTULO_PILAR[p.pilar] ?? p.pilar)
                  .join(", ")}{" "}
                — um 100 aqui é ausência de dado, não atestado de saúde.
              </p>
            )}
            {placar.cobertura.some((p) => p.ultima_observacao) && (
              <p className="cobertura-nota">
                {placar.cobertura
                  .filter((p) => p.ultima_observacao)
                  .map((p) => {
                    const idade = diasDesde(p.ultima_observacao ?? "");
                    const velho = idade > (LIMITE_DIAS_PILAR[p.pilar] ?? 60);
                    return (
                      <span key={p.pilar} className="pilar-recencia">
                        {ROTULO_PILAR[p.pilar] ?? p.pilar} até{" "}
                        {fmtData(p.ultima_observacao ?? "")}
                        {velho && <span className="chip recencia">há {idade} dias</span>}
                      </span>
                    );
                  })}
              </p>
            )}
            <p className="nota">{placar.nota}</p>
          </details>
        )}
      </header>

      <nav className="abas" aria-label="seções do dossiê">
        {ABAS.map((a) => (
          <button
            key={a.id}
            className={`aba ${aba === a.id ? "ativa" : ""}`}
            onClick={() => trocarAba(a.id)}
          >
            {a.rotulo}
            {a.id === "promessas" && cab.contagens.promessas_vivas > 0 && (
              <span className="aba-badge">{cab.contagens.promessas_vivas}</span>
            )}
            {a.id === "eventos" && flagsRecentes.length > 0 && (
              <span className="aba-badge quente">{flagsRecentes.length}</span>
            )}
          </button>
        ))}
      </nav>

      {aba === "visao" && (
      <section className="secao">
        <div className="eyebrow">leitura automática</div>
        <h2>O que merece atenção agora</h2>
        <p className="explica">
          Só aparece aqui o que fugiu do padrão desta empresa — lista vazia é bom sinal.
        </p>
        {driftsAtencao.map((m, i) => (
          <div key={`d${i}`} className="achado critico">
            <strong>Tom piorou de forma consistente</strong> ({m.periodo}) — {m.descricao}
          </div>
        ))}
        {trocas.map((m, i) => (
          <div key={`t${i}`} className="achado alerta">
            <strong>Troca de porta-voz</strong> ({m.periodo}) — {m.descricao}
          </div>
        ))}
        {abandonadasAtencao.map((p) => (
          <div key={p.metrica} className="achado critico">
            <strong>Promessa sumiu sem explicação</strong> — “{p.texto_original}” (citada
            desde {p.periodo_origem})
          </div>
        ))}
        {dizerFazerAtencao.map((a, i) => (
          <div key={`i${i}`} className="achado critico">
            <strong>Dizer vs fazer</strong> — {a.cargo.toLowerCase()} vendeu{" "}
            {fmtPct(a.pct_saldo_vendido, 0)} da posição durante o {a.trimestre}; na call
            sobre o {a.trimestre}, depois do fecho, manteve tom confiante (
            {a.confianca_media.toLocaleString("pt-BR", { maximumFractionDigits: 1 })}/5).
          </div>
        ))}
        {flagsRecentes.length > 0 && (
          <div className="achado alerta">
            <strong>
              {flagsRecentes.length} red flag{flagsRecentes.length > 1 ? "s" : ""} no último
              ano
            </strong>{" "}
            — detalhes na seção de red flags, abaixo.
          </div>
        )}
        {driftsAtencao.length === 0 &&
          trocas.length === 0 &&
          abandonadasAtencao.length === 0 &&
          flagsRecentes.length === 0 &&
          dizerFazerAtencao.length === 0 && (
            <p className="achado">
              <span className="ok">Nada fora do padrão nos últimos 12 meses.</span>
            </p>
          )}
        {nums && temNumeros && (
          <>
            <div className="eyebrow mt-3">números-chave</div>
            <div className="heros">{HEROS.slice(0, 6).map(renderHero)}</div>
            <p className="mb-0">
              <button className="link" onClick={() => trocarAba("numeros")}>
                ver os {nums.indicadores.length} indicadores e as séries →
              </button>
            </p>
          </>
        )}
      </section>
      )}

      {aba === "numeros" && (
      <section className="secao">
        <div className="eyebrow">números</div>
        <h2>Os números da empresa</h2>
        <p className="explica">
          Direto dos ITR/DFP oficiais da CVM, com o preço da ação por cima. “n/d” sempre
          vem com o motivo — nunca um número inventado.
        </p>
        <details className="como-ler">
          <summary>como ler</summary>
          <p className="nota">
            Passe o mouse em qualquer número para ver o período e como ele foi calculado.
            O sobrescrito ≈ marca valor derivado (método no tooltip e na tabela completa);
            o resto é oficial, linha a linha da CVM.
          </p>
        </details>
        {!nums ? (
          <p className="nota">carregando números…</p>
        ) : !temNumeros ? (
          <p className="nota">
            Sem demonstrações estruturadas para esta empresa — a cobertura de números
            depende dos ITR/DFP no plano de contas padrão da CVM.
          </p>
        ) : (
          <>
            <div className="heros">{HEROS.map(renderHero)}</div>
            {(nums.series.length ?? 0) > 0 && (
              <div className="grade-numeros">
                {nums.series.map((s) => {
                  const ultimo = s.pontos[s.pontos.length - 1];
                  return (
                    <div key={s.metrica} className="painel-tom">
                      <h3>
                        {s.rotulo}{" "}
                        <span className="direcao">
                          · {ultimo.periodo}: {fmtPonto(ultimo.valor, s.unidade)}
                        </span>
                      </h3>
                      <ResponsiveContainer width="100%" height={84}>
                        <LineChart data={s.pontos} margin={{ top: 8, right: 12, bottom: 0, left: 12 }}>
                          <XAxis dataKey="periodo" hide />
                          <YAxis hide domain={["auto", "auto"]} />
                          <Tooltip
                            formatter={(v) => [fmtPonto(Number(v), s.unidade), s.rotulo]}
                            labelFormatter={(p) => String(p)}
                          />
                          <Line
                            dataKey="valor"
                            stroke={VIZ.serie}
                            strokeWidth={2}
                            dot={false}
                            activeDot={{ r: 5 }}
                            isAnimationActive={false}
                          />
                          <ReferenceDot
                            x={ultimo.periodo}
                            y={ultimo.valor}
                            r={4}
                            fill={VIZ.sinal}
                            stroke={VIZ.anelSinal}
                            strokeWidth={1.5}
                          />
                        </LineChart>
                      </ResponsiveContainer>
                    </div>
                  );
                })}
              </div>
            )}
            <details className="tabela-numeros">
              <summary>
                todos os {nums.indicadores.length} indicadores — com período e método
              </summary>
              <div className="tabela-rolagem"><table className="lista">
                <thead>
                  <tr>
                    <th>indicador</th>
                    <th>valor</th>
                    <th>período</th>
                    <th>como foi calculado</th>
                  </tr>
                </thead>
                <tbody>
                  {nums.indicadores.map((i) => (
                    <tr key={i.chave} className={i.valor == null ? "apagada" : undefined}>
                      <td>{i.rotulo}</td>
                      <td className="num">
                        {fmtNumero(i, i.chave.endsWith("_yoy"))}
                      </td>
                      <td className="nota nowrap">
                        {i.periodo ?? "—"}
                      </td>
                      <td className="nota">
                        {i.valor == null ? (i.motivo_nd ?? "") : (i.metodo ?? "oficial CVM")}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            </details>
            <p className="nota mt-2">
              {nums.nota}
            </p>
          </>
        )}
      </section>
      )}

      {aba === "tom" && (
      <section className="secao">
        <div className="eyebrow">tom das calls</div>
        <h2>Como o management fala, trimestre a trimestre</h2>
        <p className="explica">
          Nota de 1 a 5 por porta-voz em quatro dimensões — o que importa é a tendência,
          não a nota de um trimestre. Clique num ponto para ler a citação que a justificou.
        </p>
        <details className="como-ler">
          <summary>como ler</summary>
          <p className="nota">
            <strong>Confiança</strong> é convicção no que afirma; <strong>hedging</strong>{" "}
            é linguagem condicional (“talvez”, “esperamos”); <strong>evasão</strong> é
            desviar da pergunta; <strong>especificidade</strong> é número e prazo concretos
            vs. generalidades. A linha tracejada vermelha marca piora confirmada pela régua
            estatística.
          </p>
        </details>
        {tom && tom.serie.length === 0 ? (
          <p className="nota">
            Esta empresa ainda não tem calls analisadas — o dossiê cobre documentos,
            balanços e red flags.
          </p>
        ) : (
          <>
            <p className="nota">
              porta-voz:{" "}
              <select value={speakerAtivo} onChange={(e) => setSpeaker(e.target.value)}>
                {speakers.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>{" "}
              · série{" "}
              <span className="chip neutro">
                {ESTADO_SERIE[tom?.estado ?? ""] ?? tom?.estado}
              </span>
              {cab.ultima_atualizacao.tom && (
                <> · última call analisada: {fmtData(cab.ultima_atualizacao.tom)}</>
              )}
              {tom && tom.quarentenas > 0 && (
                <> · {tom.quarentenas} call(s) sem período identificável</>
              )}
              {degradada && (
                <> · atenção: fonte degradada (transcrição oficial/tradução, não o áudio)</>
              )}
            </p>
            <div className="grade-tom">
              {DIMENSOES.map((d) => (
                <div key={d.chave} className="painel-tom">
                  <h3>
                    <span className="serie-ponto" style={{ background: d.cor }} />
                    {d.rotulo} <span className="direcao">· {d.direcao}</span>
                  </h3>
                  <ResponsiveContainer width="100%" height={130}>
                    <LineChart
                      data={dados}
                      onClick={(e) => {
                        const ponto = e?.activePayload?.[0]?.payload as
                          | { transcript_id: number; speaker: string }
                          | undefined;
                        if (ponto) abrirDetalhe(ponto.transcript_id, ponto.speaker);
                      }}
                    >
                      <CartesianGrid stroke={VIZ.grade} vertical={false} />
                      <XAxis
                        dataKey="periodo"
                        tick={{ fontSize: 10, fill: VIZ.tick }}
                        tickLine={false}
                      />
                      <YAxis
                        domain={[1, 5]}
                        ticks={[1, 3, 5]}
                        width={18}
                        tick={{ fontSize: 10, fill: VIZ.tick }}
                        tickLine={false}
                        axisLine={false}
                      />
                      <Tooltip />
                      <Line
                        dataKey={d.chave}
                        name={d.rotulo}
                        stroke={d.cor}
                        strokeWidth={2}
                        dot={{ r: 4, fill: d.cor, strokeWidth: 0 }}
                        activeDot={{ r: 6 }}
                        isAnimationActive={false}
                      />
                      {drifts
                        .filter(
                          (m) =>
                            m.descricao.includes(d.rotulo.split(" ")[0]) &&
                            dados.some((p) => p.periodo === m.periodo),
                        )
                        .map((m, i) => (
                          <ReferenceLine
                            key={i}
                            x={m.periodo ?? undefined}
                            stroke={VIZ.drift}
                            strokeDasharray="4 3"
                          />
                        ))}
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              ))}
            </div>
          </>
        )}
        {detalhe && (
          <div className="evidencia-detalhe">
            <p>
              <strong>{detalhe.speaker}</strong>{" "}
              {detalhe.link && (
                <a href={detalhe.link} target="_blank" rel="noopener noreferrer">
                  abrir fonte original
                </a>
              )}{" "}
              <button onClick={() => setDetalhe(null)}>fechar</button>
            </p>
            {Object.entries(detalhe.dimensoes).map(([dim, d]) => (
              <p key={dim}>
                <strong>{dim}</strong> (nota {d.nota}, {Math.round(d.timestamp_inicio_seg)}s)
                <blockquote>“{d.trecho}”</blockquote>
                <span className="nota">{d.justificativa}</span>
              </p>
            ))}
          </div>
        )}
      </section>
      )}

      {aba === "promessas" && (
      <section className="secao">
        <div className="eyebrow">promessas</div>
        <h2>O que o management prometeu — e o que aconteceu</h2>
        <p className="explica">
          Compromissos assumidos em call e o rastro deles — incluindo o confronto
          “prometido × entregue” contra os números oficiais, quando a promessa tem alvo.
        </p>
        <details className="como-ler">
          <summary>como ler</summary>
          <p className="nota">
            <strong>Abandonada</strong> = a empresa parou de mencionar sem explicar
            (historicamente, mau sinal). <strong>Encerrada</strong> = o prazo declarado
            já passou; a guidance saiu do ar (o tema pode seguir na pauta, mas o guide
            daquele ano fechou). <strong>Adormecida</strong> = sem menção nos últimos 4
            trimestres. Encerradas e adormecidas ficam escondidas por padrão. No “prometido × entregue”,
            o veredito é 100% aritmético sobre as demonstrações CVM — promessa sem alvo
            verificável fica de fora com o motivo no tooltip. A evidência abre a fonte
            onde a promessa foi feita.
          </p>
        </details>
        {promessas.length === 0 ? (
          <p className="nota">
            Nenhuma promessa rastreada — esta empresa ainda não tem calls analisadas.
          </p>
        ) : (
          <>
            <div className="tabela-rolagem"><table className="lista">
              <thead>
                <tr>
                  <th>métrica</th>
                  <th>promessa</th>
                  <th>feita em</th>
                  <th>status</th>
                  <th>prometido × entregue</th>
                  <th>evidência</th>
                </tr>
              </thead>
              <tbody>
                {[
                  ...vivas,
                  ...(verEncerradas ? encerradas : []),
                  ...(verAdormecidas ? adormecidas : []),
                ].map((p) => (
                  <tr
                    key={p.metrica}
                    className={p.dormente || p.vencida ? "apagada" : undefined}
                  >
                    <td>{p.metrica}</td>
                    <td>“{p.texto_original}”</td>
                    <td>{p.periodo_origem}</td>
                    <td>
                      {p.vencida ? (
                        <span
                          className="chip baixa"
                          title={p.prazo_fim ? `prazo encerrado em ${fmtData(p.prazo_fim)}` : undefined}
                        >
                          encerrada{p.prazo_fim ? ` · ${p.prazo_fim.slice(0, 4)}` : ""}
                        </span>
                      ) : (
                        <span
                          className={`chip ${p.status_atual === "abandonada_silenciosamente" ? "alta" : "neutro"}`}
                        >
                          {STATUS_PROMESSA[p.status_atual] ?? p.status_atual.replaceAll("_", " ")}
                        </span>
                      )}{" "}
                      {p.dormente && <span className="chip baixa">adormecida</span>}{" "}
                      <span className="nota">
                        {p.historico.map((h) => h.periodo).join(" → ")}
                      </span>
                    </td>
                    <td>{renderConfronto(p.confronto)}</td>
                    <td>
                      {p.evidencia.link && (
                        <a href={p.evidencia.link} target="_blank" rel="noopener noreferrer">
                          fonte
                        </a>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table></div>
            {(encerradas.length > 0 || adormecidas.length > 0) && (
              <p>
                {encerradas.length > 0 && (
                  <>
                    <button onClick={() => setVerEncerradas(!verEncerradas)}>
                      {verEncerradas
                        ? "esconder encerradas"
                        : `mostrar ${encerradas.length} encerrada${encerradas.length > 1 ? "s" : ""} (prazo vencido)`}
                    </button>{" "}
                  </>
                )}
                {adormecidas.length > 0 && (
                  <button onClick={() => setVerAdormecidas(!verAdormecidas)}>
                    {verAdormecidas
                      ? "esconder adormecidas"
                      : `mostrar ${adormecidas.length} adormecida${adormecidas.length > 1 ? "s" : ""}`}
                  </button>
                )}
              </p>
            )}
          </>
        )}
      </section>
      )}

      {aba === "eventos" && (
      <>
      <section className="secao">
        <div className="eyebrow">eventos objetivos</div>
        <h2>Red flags</h2>
        <p className="explica">
          Fatos verificáveis que pedem atenção — por padrão, só o último ano; o histórico
          fica no filtro.
        </p>
        <details className="como-ler">
          <summary>como ler</summary>
          <p className="nota">
            Troca de auditor, reapresentação de balanço, fator de risco novo no FRE,
            saída de executivo. Uma flag de 2022 foi um evento daquela época, não uma
            pendência de hoje. Cada flag tem link para o documento de origem.
          </p>
        </details>
        {flags.length === 0 ? (
          <p className="nota">Nenhuma red flag registrada para esta empresa.</p>
        ) : (
          <>
            <p>
              mostrar:{" "}
              <select value={filtroFlag} onChange={(e) => setFiltroFlag(e.target.value)}>
                <option value="recentes">último ano</option>
                <option value="todas">todas ({flags.length})</option>
                {anosFlags.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </p>
            {flagsVisiveis.length === 0 && (
              <p className="nota">Nenhuma red flag no último ano — o histórico fica no filtro.</p>
            )}
            {flagsVisiveis.map((f, i) => (
              <div key={i} className={`achado ${f.ativa && f.recente ? "critico" : ""}`}>
                <span className={`chip ${f.severidade}`}>
                  {SEVERIDADE_HUMANA[f.severidade] ?? f.severidade}
                </span>{" "}
                <strong>{f.resumo ?? f.tipo.replaceAll("_", " ")}</strong> ·{" "}
                {fmtDataOuPeriodo(f.quando)}
                {!f.ativa && " · resolvida"}
                {f.ativa && !f.recente && " · histórica"}
                {f.trecho && (
                  <details className="como-ler">
                    <summary>evidência</summary>
                    <p className="nota">
                      “{f.trecho.slice(0, 300)}”{" "}
                      {f.link && (
                        <a href={f.link} target="_blank" rel="noopener noreferrer">
                          abrir fonte ↗
                        </a>
                      )}
                    </p>
                  </details>
                )}
                {!f.trecho && f.link && (
                  <>
                    {" "}
                    <a href={f.link} target="_blank" rel="noopener noreferrer">
                      fonte ↗
                    </a>
                  </>
                )}
              </div>
            ))}
          </>
        )}
      </section>

      <section className="secao">
        <div className="eyebrow">cvm 44 · dizer vs fazer</div>
        <h2>O que os insiders fizeram</h2>
        <p className="explica">
          Compras e vendas mensais da diretoria, conselhos e controlador nas próprias
          ações (Resolução 44).
        </p>
        <details className="como-ler">
          <summary>como ler</summary>
          <p className="nota">
            <strong>Relevante</strong> = o grupo vendeu 20% ou mais da posição no mês
            (topo da distribuição histórica da B3). O cruzamento que importa: management
            vendeu a própria posição no trimestre e, na call sobre esse trimestre
            (realizada depois do fecho), soou confiante.
          </p>
        </details>
        {(insiders?.meses ?? []).filter((m) => m.comprado > 0 || m.vendido > 0).length ===
        0 ? (
          <p className="nota">Nenhuma movimentação de insiders registrada no período.</p>
        ) : (
          <div className="tabela-rolagem"><table className="lista">
            <thead>
              <tr>
                <th>mês</th>
                <th>grupo</th>
                <th>comprado</th>
                <th>vendido</th>
                <th>% do saldo</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {(insiders?.meses ?? [])
                .filter((m) => m.comprado > 0 || m.vendido > 0)
                .map((m, i) => (
                  <tr key={i}>
                    <td className="num">{fmtMesAno(m.mes)}</td>
                    <td>{m.cargo.replace(" ou Vinculado", "")}</td>
                    <td>{m.comprado > 0 ? m.comprado.toLocaleString("pt-BR") : "—"}</td>
                    <td>{m.vendido > 0 ? m.vendido.toLocaleString("pt-BR") : "—"}</td>
                    <td>
                      {m.pct_saldo_vendido != null ? (
                        fmtPct(m.pct_saldo_vendido, 1)
                      ) : m.saldo_suspeito ? (
                        <span
                          className="nota-inline"
                          title="o saldo declarado no formulário não fecha com os meses vizinhos — sem base confiável para calcular o percentual"
                        >
                          saldo inconsistente na fonte
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>{m.relevante && <span className="chip alta">relevante</span>}</td>
                  </tr>
                ))}
            </tbody>
          </table></div>
        )}
      </section>

      <section className="secao">
        <div className="eyebrow">b3 · aluguel de ações</div>
        <h2>Quanto do papel está alugado (short em aberto)</h2>
        <p className="explica">
          Estoque de empréstimo de ativos em aberto na B3 — o teto do short no papel,
          dia a dia.
        </p>
        <details className="como-ler">
          <summary>como ler</summary>
          <p className="nota">
            Aluguel subindo = mais gente apostando contra (ou fazendo hedge).{" "}
            <strong>Days-to-cover</strong> = quantos pregões de volume mediano seriam
            necessários para recomprar tudo — quanto maior, mais apertado o short. A B3
            publica só ~21 dias retroativos; a série cresce daqui para frente.
          </p>
        </details>
        {!aluguel || aluguel.series.length === 0 ? (
          <p className="nota">
            Sem posições de aluguel carregadas para esta empresa — a série começa a
            existir com a carga diária da B3.
          </p>
        ) : (
          <>
            <div className="grade-tom">
              {aluguel.series.map((s) => {
                const ultimo = s.pontos[s.pontos.length - 1];
                return (
                  <div key={s.ticker} className="painel-tom">
                    <h3>
                      {s.ticker}{" "}
                      <span className="direcao">
                        · {s.saldo_atual_brl != null &&
                          fmtPonto(s.saldo_atual_brl, "R$")}{" "}
                        em aberto
                        {s.variacao_pct != null && (
                          <>
                            {" "}· {s.variacao_pct > 0 ? "+" : ""}
                            {s.variacao_pct.toLocaleString("pt-BR")}% na janela
                          </>
                        )}
                        {s.days_to_cover != null && (
                          <> · {s.days_to_cover.toLocaleString("pt-BR")} pregões p/ cobrir</>
                        )}
                      </span>
                    </h3>
                    <ResponsiveContainer width="100%" height={84}>
                      <LineChart
                        data={s.pontos.map((p) => ({ ...p, rotulo: p.data.slice(5) }))}
                        margin={{ top: 8, right: 12, bottom: 0, left: 12 }}
                      >
                        <XAxis dataKey="rotulo" hide />
                        <YAxis hide domain={["auto", "auto"]} />
                        <Tooltip
                          formatter={(v) => [
                            `${(Number(v) / 1e6).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} mi ações`,
                            "em aberto",
                          ]}
                          labelFormatter={(r) => String(r)}
                        />
                        <Line
                          dataKey="saldo_quantidade"
                          stroke={VIZ.serie}
                          strokeWidth={2}
                          dot={false}
                          activeDot={{ r: 5 }}
                          isAnimationActive={false}
                        />
                        <ReferenceDot
                          x={ultimo.data.slice(5)}
                          y={ultimo.saldo_quantidade}
                          r={4}
                          fill={VIZ.sinal}
                          stroke={VIZ.anelSinal}
                          strokeWidth={1.5}
                        />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                );
              })}
            </div>
            <p className="nota mt-2">
              {aluguel.nota}
            </p>
          </>
        )}
      </section>

      <section className="secao">
        <div className="eyebrow">anbima · crédito</div>
        <h2>O que o crédito cobra da empresa (debêntures)</h2>
        <p className="explica">
          Taxa dos papéis de dívida da empresa no mercado secundário — o crédito costuma
          sentir o stress antes da ação.
        </p>
        <details className="como-ler">
          <summary>como ler</summary>
          <p className="nota">
            Em papéis <strong>DI +</strong>, a taxa é o spread de crédito puro: abrindo ={" "}
            mercado cobrando mais pelo risco. Em <strong>IPCA +</strong>, é taxa real (move
            também com o juro longo). <strong>% do par</strong> bem abaixo de 100 = papel
            negociando com desconto. Papéis ordenados pela maior variação na janela.
          </p>
        </details>
        {!deb || deb.series.length === 0 ? (
          <p className="nota">
            Sem debêntures desta empresa no secundário ANBIMA — nem toda companhia emite
            dívida listada.
          </p>
        ) : (
          <>
            <div className="grade-tom">
              {deb.series.slice(0, 8).map((s) => {
                const ultimo = s.pontos[s.pontos.length - 1];
                const abriu = s.variacao_bps != null && s.variacao_bps >= 25;
                return (
                  <div key={s.codigo} className="painel-tom">
                    <h3>
                      {s.codigo}{" "}
                      <span className="direcao">
                        · {s.indice}
                        {s.vencimento && <> · vence {s.vencimento.slice(0, 4)}</>}
                        {s.taxa_atual != null && (
                          <>
                            {" "}· {s.taxa_atual.toLocaleString("pt-BR", { maximumFractionDigits: 2 })}
                            {s.familia === "%DI" ? "% do DI" : "%"}
                          </>
                        )}
                        {s.variacao_bps != null && (
                          <span className={abriu ? "chip alta chip-apos" : "chip neutro chip-apos"}>
                            {s.variacao_bps > 0 ? "+" : ""}
                            {s.familia === "%DI"
                              ? `${(s.variacao_bps / 100).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} p.p. do DI`
                              : `${s.variacao_bps.toLocaleString("pt-BR")} bps`}
                          </span>
                        )}
                        {s.percentual_pu_par != null && s.percentual_pu_par < 95 && (
                          <span className="chip alta chip-apos">
                            {s.percentual_pu_par.toLocaleString("pt-BR", { maximumFractionDigits: 1 })}% do par
                          </span>
                        )}
                      </span>
                    </h3>
                    {s.pontos.length >= 2 && ultimo && (
                      <ResponsiveContainer width="100%" height={64}>
                        <LineChart
                          data={s.pontos.map((p) => ({ ...p, rotulo: p.data.slice(5) }))}
                          margin={{ top: 8, right: 12, bottom: 0, left: 12 }}
                        >
                          <XAxis dataKey="rotulo" hide />
                          <YAxis hide domain={["auto", "auto"]} />
                          <Tooltip
                            formatter={(v) => [
                              `${Number(v).toLocaleString("pt-BR", { maximumFractionDigits: 4 })}%`,
                              "taxa indicativa",
                            ]}
                            labelFormatter={(r) => String(r)}
                          />
                          <Line
                            dataKey="taxa"
                            stroke={VIZ.serie}
                            strokeWidth={2}
                            dot={false}
                            activeDot={{ r: 5 }}
                            isAnimationActive={false}
                          />
                          <ReferenceDot
                            x={ultimo.data.slice(5)}
                            y={ultimo.taxa}
                            r={4}
                            fill={VIZ.sinal}
                            stroke={VIZ.anelSinal}
                            strokeWidth={1.5}
                          />
                        </LineChart>
                      </ResponsiveContainer>
                    )}
                  </div>
                );
              })}
            </div>
            {deb.series.length > 8 && (
              <p className="nota mt-1">
                Mostrando os 8 papéis com maior variação — a empresa tem {deb.series.length}{" "}
                debêntures no secundário.
              </p>
            )}
            <p className="nota mt-2">
              {deb.nota}
            </p>
          </>
        )}
      </section>
      </>
      )}

      {aba === "documentos" && (
      <section className="secao">
        <div className="eyebrow">arquivo CVM</div>
        <h2>Documentos protocolados {docs ? `(${docs.total})` : ""}</h2>
        <p className="explica">
          Tudo que a empresa entregou à CVM, pesquisável. <strong>Reapresentado</strong>{" "}
          marca documento substituído por versão nova — vale perguntar por quê.
        </p>
        <p>
          <select
            value={filtroDoc.categoria}
            onChange={(e) => setFiltroDoc({ ...filtroDoc, categoria: e.target.value, pagina: 1 })}
          >
            <option value="">todas as categorias</option>
            {["Fato Relevante", "Comunicado ao Mercado", "Aviso aos Acionistas", "FRE"].map(
              (c) => (
                <option key={c}>{c}</option>
              ),
            )}
          </select>{" "}
          <select
            value={filtroDoc.ano}
            onChange={(e) => setFiltroDoc({ ...filtroDoc, ano: e.target.value, pagina: 1 })}
          >
            <option value="">todos os anos</option>
            {anosDocs.map((a) => (
              <option key={a}>{a}</option>
            ))}
          </select>{" "}
          <input
            placeholder="buscar no assunto…"
            value={filtroDoc.q}
            onChange={(e) => setFiltroDoc({ ...filtroDoc, q: e.target.value, pagina: 1 })}
          />
        </p>
        <div className="tabela-rolagem"><table className="lista">
          <tbody>
            {(docs?.itens ?? []).map((d, i) => (
              <tr key={i}>
                <td className="nowrap">{fmtDataOuPeriodo(d.data_entrega)}</td>
                <td className="nota nowrap">
                  {d.categoria}
                </td>
                <td>
                  {d.assunto ?? d.tipo ?? ""}{" "}
                  {d.substituido && <span className="chip alta">reapresentado</span>}
                </td>
                <td>
                  <a href={d.link} target="_blank" rel="noopener noreferrer">
                    abrir
                  </a>
                </td>
              </tr>
            ))}
          </tbody>
        </table></div>
        {docs && docs.total > 50 && (
          <p>
            <button
              disabled={filtroDoc.pagina <= 1}
              onClick={() => setFiltroDoc({ ...filtroDoc, pagina: filtroDoc.pagina - 1 })}
            >
              anterior
            </button>{" "}
            página {docs.pagina} de {Math.ceil(docs.total / 50)}{" "}
            <button
              disabled={filtroDoc.pagina >= Math.ceil(docs.total / 50)}
              onClick={() => setFiltroDoc({ ...filtroDoc, pagina: filtroDoc.pagina + 1 })}
            >
              próxima
            </button>
          </p>
        )}
      </section>
      )}

      <footer className="rodape">{cab.disclaimer}</footer>
    </main>
  );
}
