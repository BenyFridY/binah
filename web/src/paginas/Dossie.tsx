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

// Paleta categórica validada (dataviz: ordem fixa, nunca ciclada; WARN de
// contraste coberto por legenda + rótulos visíveis).
const DIMENSOES = [
  { chave: "confianca", rotulo: "confiança", cor: "#2a78d6" },
  { chave: "hedging", rotulo: "hedging", cor: "#008300" },
  { chave: "evasao", rotulo: "evasão", cor: "#e87ba4" },
  { chave: "especificidade", rotulo: "especificidade", cor: "#eda100" },
] as const;

const secao: React.CSSProperties = { margin: "2rem 0" };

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

  if (!cab) return <main style={{ maxWidth: 960, margin: "2rem auto" }}>carregando…</main>;
  return (
    <main style={{ maxWidth: 960, margin: "2rem auto", padding: "0 1rem" }}>
      <p><Link to="/">← carteira</Link></p>
      <h1>{cab.nome_pregao}</h1>
      <p style={{ color: "#555" }}>
        {cab.setor ?? "setor n/d"} · situação: {cab.situacao} · red flags ativas:{" "}
        {cab.contagens.red_flags_ativas} · promessas vigentes: {cab.contagens.promessas_vigentes}
        <br />
        última atualização — documentos: {cab.ultima_atualizacao.documentos?.slice(0, 10) ?? "—"} ·
        FRE: {cab.ultima_atualizacao.fre?.slice(0, 10) ?? "—"} · tom:{" "}
        {cab.ultima_atualizacao.tom?.slice(0, 10) ?? "—"}
      </p>

      <section style={secao}>
        <h2>Resultado — o que importa agora</h2>
        {(tom?.marcadores ?? []).filter((m) => m.tipo === "drift_confirmado").map((m, i) => (
          <div key={i} style={{ borderLeft: "4px solid #b00020", background: "#fdf3f3", padding: "0.6rem 0.9rem", margin: "0.4rem 0" }}>
            ⚠ <strong>Tom piorou de forma consistente</strong> ({m.periodo}): {m.descricao}
          </div>
        ))}
        {(tom?.marcadores ?? []).filter((m) => m.tipo === "troca_speaker").map((m, i) => (
          <div key={i} style={{ borderLeft: "4px solid #eda100", background: "#fdf9ee", padding: "0.6rem 0.9rem", margin: "0.4rem 0" }}>
            👤 <strong>Troca de porta-voz</strong> ({m.periodo}): {m.descricao}
          </div>
        ))}
        {promessas.filter((p) => p.status_atual === "abandonada_silenciosamente").map((p) => (
          <div key={p.metrica} style={{ borderLeft: "4px solid #b00020", background: "#fdf3f3", padding: "0.6rem 0.9rem", margin: "0.4rem 0" }}>
            🔇 <strong>Promessa sumiu sem explicação</strong>: “{p.texto_original}” (citada desde {p.periodo_origem})
          </div>
        ))}
        {flags.filter((f) => f.ativa).length > 0 && (
          <div style={{ borderLeft: "4px solid #d2691e", background: "#fdf6ef", padding: "0.6rem 0.9rem", margin: "0.4rem 0" }}>
            🚩 <strong>{flags.filter((f) => f.ativa).length} red flag(s) ativa(s)</strong> — detalhes na seção Red flags abaixo
          </div>
        )}
        {(tom?.marcadores ?? []).length === 0 && flags.filter((f) => f.ativa).length === 0 && (
          <p style={{ color: "#008300" }}>✓ Nada fora do padrão detectado até aqui.</p>
        )}
      </section>

      <section style={secao}>
        <h2>Linha do tempo de tom</h2>
        <p style={{ color: "#555", fontSize: "0.85rem" }}>
          Notas de 1 a 5 por call, um gráfico por dimensão. <strong>Confiança e
          especificidade: cair é piorar. Hedging (linguagem condicional) e evasão:
          subir é piorar.</strong> Linha tracejada = piora confirmada pela régua.
        </p>
        {tom && tom.serie.length === 0 ? (
          <p style={{ color: "#777" }}>Sem cobertura de calls neste piloto (§7.7).</p>
        ) : (
          <>
            <p>
              porta-voz:{" "}
              <select value={speakerAtivo} onChange={(e) => setSpeaker(e.target.value)}>
                {speakers.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>{" "}
              · estado da série: {tom?.estado}
              {tom && tom.quarentenas > 0 ? ` · ${tom.quarentenas} call(s) em quarentena de período` : ""}
              {degradada ? " · ⚠ fonte degradada (transcrição oficial/tradução)" : ""}
            </p>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "1rem" }}>
              {DIMENSOES.map((d) => (
                <div key={d.chave}>
                  <strong style={{ color: d.cor }}>{d.rotulo}</strong>
                  <ResponsiveContainer width="100%" height={140}>
                    <LineChart
                      data={dados}
                      onClick={(e) => {
                        const ponto = e?.activePayload?.[0]?.payload as
                          | { transcript_id: number; speaker: string }
                          | undefined;
                        if (ponto && codigoCvm)
                          void buscar<DetalheTom>(
                            `/api/empresas/${codigoCvm}/tom/${ponto.transcript_id}/speakers/${encodeURIComponent(ponto.speaker)}`,
                          ).then(setDetalhe).catch(() => setDetalhe(null));
                      }}
                    >
                      <CartesianGrid stroke="#f0f0f0" />
                      <XAxis dataKey="periodo" tick={{ fontSize: 10 }} />
                      <YAxis domain={[1, 5]} ticks={[1, 3, 5]} width={20} tick={{ fontSize: 10 }} />
                      <Tooltip />
                      <Line
                        dataKey={d.chave}
                        name={d.rotulo}
                        stroke={d.cor}
                        strokeWidth={2}
                        dot={{ r: 4, fill: d.cor }}
                        isAnimationActive={false}
                      />
                      {(tom?.marcadores ?? [])
                        .filter(
                          (m) =>
                            m.tipo === "drift_confirmado" &&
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
            <p style={{ color: "#555", fontSize: "0.85rem" }}>
              clique num ponto para abrir a citação exata da call
            </p>
          </>
        )}
        {detalhe && (
          <div style={{ border: "1px solid #ccc", borderRadius: 6, padding: "1rem" }}>
            <strong>{detalhe.speaker}</strong>{" "}
            {detalhe.link && (
              <a href={detalhe.link} target="_blank" rel="noopener noreferrer">abrir fonte</a>
            )}{" "}
            <button onClick={() => setDetalhe(null)}>fechar</button>
            {Object.entries(detalhe.dimensoes).map(([dim, d]) => (
              <p key={dim}>
                <strong>{dim}</strong> (nota {d.nota}, {Math.round(d.timestamp_inicio_seg)}s):{" "}
                <em>“{d.trecho}”</em> — {d.justificativa}
              </p>
            ))}
          </div>
        )}
      </section>

      <section style={secao}>
        <h2>Promessas</h2>
        {promessas.length === 0 ? (
          <p style={{ color: "#777" }}>Nenhuma promessa rastreada.</p>
        ) : (
          <table cellPadding={6} style={{ borderCollapse: "collapse", width: "100%" }}>
            <thead>
              <tr style={{ textAlign: "left", borderBottom: "2px solid #ccc" }}>
                <th>métrica</th><th>promessa</th><th>origem</th><th>status</th><th>evidência</th>
              </tr>
            </thead>
            <tbody>
              {promessas.map((p) => (
                <tr key={p.metrica} style={{ borderBottom: "1px solid #eee" }}>
                  <td>{p.metrica}</td>
                  <td>“{p.texto_original}”</td>
                  <td>{p.periodo_origem}</td>
                  <td>{p.status_atual}{" "}
                    <span style={{ color: "#777", fontSize: "0.8rem" }}>
                      ({p.historico.map((h) => `${h.periodo}:${h.status.slice(0, 4)}`).join(" ")})
                    </span>
                  </td>
                  <td>{p.evidencia.link && <a href={p.evidencia.link} target="_blank" rel="noopener noreferrer">fonte</a>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section style={secao}>
        <h2>Red flags</h2>
        {flags.length === 0 ? (
          <p style={{ color: "#777" }}>Nenhuma red flag.</p>
        ) : (
          flags.map((f, i) => (
            <div key={i} style={{ borderLeft: `4px solid ${f.ativa ? "#b00020" : "#999"}`, padding: "0.4rem 0.8rem", margin: "0.4rem 0", background: "#fafafa" }}>
              <strong>{f.tipo}</strong> · {f.severidade} · {f.quando} {f.ativa ? "" : "· resolvida"}
              <br />
              {f.trecho && <em>“{f.trecho.slice(0, 220)}”</em>}{" "}
              {f.link && <a href={f.link} target="_blank" rel="noopener noreferrer">fonte</a>}
            </div>
          ))
        )}
      </section>

      <section style={secao}>
        <h2>Documentos {docs ? `(${docs.total})` : ""}</h2>
        <p>
          <select
            value={filtroDoc.categoria}
            onChange={(e) => setFiltroDoc({ ...filtroDoc, categoria: e.target.value, pagina: 1 })}
          >
            <option value="">todas as categorias</option>
            {["Fato Relevante", "Comunicado ao Mercado", "Aviso aos Acionistas", "FRE"].map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>{" "}
          <input
            placeholder="buscar no assunto…"
            value={filtroDoc.q}
            onChange={(e) => setFiltroDoc({ ...filtroDoc, q: e.target.value, pagina: 1 })}
          />
        </p>
        <table cellPadding={5} style={{ borderCollapse: "collapse", width: "100%", fontSize: "0.9rem" }}>
          <tbody>
            {(docs?.itens ?? []).map((d, i) => (
              <tr key={i} style={{ borderBottom: "1px solid #eee" }}>
                <td style={{ whiteSpace: "nowrap" }}>{d.data_entrega}</td>
                <td>{d.categoria}</td>
                <td>{d.assunto ?? d.tipo ?? ""} {d.substituido && <span style={{ color: "#b00020" }}>(reapresentado)</span>}</td>
                <td><a href={d.link} target="_blank" rel="noopener noreferrer">abrir</a></td>
              </tr>
            ))}
          </tbody>
        </table>
        {docs && docs.total > 50 && (
          <p>
            <button disabled={filtroDoc.pagina <= 1} onClick={() => setFiltroDoc({ ...filtroDoc, pagina: filtroDoc.pagina - 1 })}>anterior</button>{" "}
            página {docs.pagina} de {Math.ceil(docs.total / 50)}{" "}
            <button disabled={filtroDoc.pagina >= Math.ceil(docs.total / 50)} onClick={() => setFiltroDoc({ ...filtroDoc, pagina: filtroDoc.pagina + 1 })}>próxima</button>
          </p>
        )}
      </section>

      <footer style={{ borderTop: "1px solid #ddd", padding: "1rem 0", color: "#777", fontSize: "0.85rem" }}>
        {cab.disclaimer}
      </footer>
    </main>
  );
}
