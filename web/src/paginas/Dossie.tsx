import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  buscar,
  type Cabecalho,
  type DetalheTom,
  type PaginaDocumentos,
  type Promessa,
  type RedFlagItem,
  type SerieTom,
} from "../api";

// Paleta categórica validada (dataviz: ordem fixa; contraste coberto por rótulos).
const DIMENSOES = [
  { chave: "confianca", rotulo: "confiança", direcao: "cair é piorar", cor: "#2a78d6" },
  { chave: "hedging", rotulo: "hedging", direcao: "subir é piorar", cor: "#008300" },
  { chave: "evasao", rotulo: "evasão", direcao: "subir é piorar", cor: "#e87ba4" },
  { chave: "especificidade", rotulo: "especificidade", direcao: "cair é piorar", cor: "#eda100" },
] as const;

export function Dossie() {
  const { codigoCvm } = useParams();
  const [cab, setCab] = useState<Cabecalho | null>(null);
  const [tom, setTom] = useState<SerieTom | null>(null);
  const [promessas, setPromessas] = useState<Promessa[]>([]);
  const [flags, setFlags] = useState<RedFlagItem[]>([]);
  const [docs, setDocs] = useState<PaginaDocumentos | null>(null);
  const [filtroDoc, setFiltroDoc] = useState({ categoria: "", q: "", pagina: 1 });
  const [speaker, setSpeaker] = useState<string>("");
  const [detalhe, setDetalhe] = useState<DetalheTom | null>(null);

  useEffect(() => {
    if (!codigoCvm) return;
    void buscar<Cabecalho>(`/api/empresas/${codigoCvm}/dossie`).then(setCab);
    void buscar<SerieTom>(`/api/empresas/${codigoCvm}/tom`).then(setTom);
    void buscar<Promessa[]>(`/api/empresas/${codigoCvm}/promessas`).then(setPromessas);
    void buscar<RedFlagItem[]>(`/api/empresas/${codigoCvm}/red-flags`).then(setFlags);
  }, [codigoCvm]);
  useEffect(() => {
    if (!codigoCvm) return;
    const parametros = new URLSearchParams();
    if (filtroDoc.categoria) parametros.set("categoria", filtroDoc.categoria);
    if (filtroDoc.q) parametros.set("q", filtroDoc.q);
    parametros.set("pagina", String(filtroDoc.pagina));
    void buscar<PaginaDocumentos>(
      `/api/empresas/${codigoCvm}/documentos?${parametros.toString()}`,
    ).then(setDocs);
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
  const flagsAtivas = flags.filter((f) => f.ativa);

  function abrirDetalhe(transcriptId: number, quem: string) {
    if (!codigoCvm) return;
    void buscar<DetalheTom>(
      `/api/empresas/${codigoCvm}/tom/${transcriptId}/speakers/${encodeURIComponent(quem)}`,
    )
      .then(setDetalhe)
      .catch(() => setDetalhe(null));
  }

  if (!cab) return <main className="pagina">carregando…</main>;
  return (
    <main className="pagina">
      <div className="topo">
        <Link to="/">← carteira</Link>
        <h1>{cab.nome_pregao}</h1>
        <div className="meta">
          {cab.setor ?? "setor n/d"} · situação {cab.situacao} · atualizado em{" "}
          {cab.ultima_atualizacao.documentos?.slice(0, 10) ?? "—"}
        </div>
        <div className="tiles">
          <div className={`tile ${flagsAtivas.length > 0 ? "quente" : ""}`}>
            <div className="numero">{cab.contagens.red_flags_ativas}</div>
            <div className="rotulo">red flags ativas</div>
          </div>
          <div className={`tile ${abandonadas.length > 0 ? "quente" : ""}`}>
            <div className="numero">{abandonadas.length}</div>
            <div className="rotulo">promessas sumidas</div>
          </div>
          <div className="tile">
            <div className="numero">{cab.contagens.promessas_vigentes}</div>
            <div className="rotulo">promessas acompanhadas</div>
          </div>
          <div className="tile">
            <div className="numero">{cab.contagens.documentos}</div>
            <div className="rotulo">documentos</div>
          </div>
        </div>
      </div>

      <section className="bloco">
        <h2>Resultado — o que importa agora</h2>
        {drifts.map((m, i) => (
          <div key={`d${i}`} className="cartao critico">
            <span className="icone">⚠</span>
            <span>
              <strong>Tom piorou de forma consistente</strong> ({m.periodo}) — {m.descricao}
            </span>
          </div>
        ))}
        {trocas.map((m, i) => (
          <div key={`t${i}`} className="cartao alerta">
            <span className="icone">👤</span>
            <span>
              <strong>Troca de porta-voz</strong> ({m.periodo}) — {m.descricao}
            </span>
          </div>
        ))}
        {abandonadas.map((p) => (
          <div key={p.metrica} className="cartao critico">
            <span className="icone">🔇</span>
            <span>
              <strong>Promessa sumiu sem explicação</strong> — “{p.texto_original}” (citada
              desde {p.periodo_origem})
            </span>
          </div>
        ))}
        {flagsAtivas.length > 0 && (
          <div className="cartao alerta">
            <span className="icone">🚩</span>
            <span>
              <strong>{flagsAtivas.length} red flag(s) ativa(s)</strong> — detalhes abaixo
            </span>
          </div>
        )}
        {drifts.length === 0 && trocas.length === 0 && flagsAtivas.length === 0 && (
          <p className="cartao">
            <span className="ok">✓ Nada fora do padrão detectado até aqui.</span>
          </p>
        )}
      </section>

      <section className="bloco">
        <h2>Linha do tempo de tom</h2>
        {tom && tom.serie.length === 0 ? (
          <p className="nota">Sem cobertura de calls neste piloto (§7.7).</p>
        ) : (
          <>
            <p className="nota">
              Notas de 1 a 5 por call, um gráfico por dimensão · porta-voz:{" "}
              <select value={speakerAtivo} onChange={(e) => setSpeaker(e.target.value)}>
                {speakers.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>{" "}
              · série <span className="chip neutro">{tom?.estado}</span>
              {tom && tom.quarentenas > 0 && (
                <> · {tom.quarentenas} call(s) sem período identificável</>
              )}
              {degradada && <> · ⚠ fonte degradada (transcrição oficial/tradução)</>}
            </p>
            <div className="grade-tom">
              {DIMENSOES.map((d) => (
                <div key={d.chave} className="painel-tom">
                  <h3 style={{ color: d.cor }}>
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
                      <CartesianGrid stroke="#eef1f5" vertical={false} />
                      <XAxis dataKey="periodo" tick={{ fontSize: 10, fill: "#8a94a1" }} tickLine={false} />
                      <YAxis
                        domain={[1, 5]}
                        ticks={[1, 3, 5]}
                        width={18}
                        tick={{ fontSize: 10, fill: "#8a94a1" }}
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
                            stroke="#b00020"
                            strokeDasharray="4 3"
                          />
                        ))}
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              ))}
            </div>
            <p className="nota">
              linha tracejada vermelha = piora confirmada pela régua · clique num ponto para
              abrir a citação exata da call
            </p>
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

      <section className="bloco">
        <h2>Promessas do management</h2>
        {promessas.length === 0 ? (
          <p className="nota">Nenhuma promessa rastreada.</p>
        ) : (
          <table className="lista">
            <thead>
              <tr>
                <th>métrica</th>
                <th>promessa</th>
                <th>origem</th>
                <th>status</th>
                <th>evidência</th>
              </tr>
            </thead>
            <tbody>
              {promessas.map((p) => (
                <tr key={p.metrica}>
                  <td>{p.metrica}</td>
                  <td>“{p.texto_original}”</td>
                  <td>{p.periodo_origem}</td>
                  <td>
                    <span
                      className={`chip ${p.status_atual === "abandonada_silenciosamente" ? "alta" : "neutro"}`}
                    >
                      {p.status_atual.replace("_silenciosamente", "")}
                    </span>{" "}
                    <span className="nota">
                      {p.historico.map((h) => h.periodo).join(" → ")}
                    </span>
                  </td>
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
          </table>
        )}
      </section>

      <section className="bloco">
        <h2>Red flags</h2>
        {flags.length === 0 ? (
          <p className="nota">Nenhuma red flag.</p>
        ) : (
          flags.map((f, i) => (
            <div key={i} className={`cartao ${f.ativa ? "critico" : ""}`}>
              <span>
                <span className={`chip ${f.severidade}`}>{f.severidade}</span>{" "}
                <strong>{f.tipo.replaceAll("_", " ")}</strong> · {f.quando}
                {!f.ativa && " · resolvida"}
                <br />
                {f.trecho && <em className="nota">“{f.trecho.slice(0, 220)}”</em>}{" "}
                {f.link && (
                  <a href={f.link} target="_blank" rel="noopener noreferrer">
                    fonte
                  </a>
                )}
              </span>
            </div>
          ))
        )}
      </section>

      <section className="bloco">
        <h2>Documentos {docs ? `(${docs.total})` : ""}</h2>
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
          <input
            placeholder="buscar no assunto…"
            value={filtroDoc.q}
            onChange={(e) => setFiltroDoc({ ...filtroDoc, q: e.target.value, pagina: 1 })}
          />
        </p>
        <table className="lista">
          <tbody>
            {(docs?.itens ?? []).map((d, i) => (
              <tr key={i}>
                <td style={{ whiteSpace: "nowrap" }}>{d.data_entrega}</td>
                <td>
                  <span className="chip neutro">{d.categoria}</span>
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
        </table>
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

      <footer className="rodape">{cab.disclaimer}</footer>
    </main>
  );
}
