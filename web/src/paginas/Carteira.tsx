import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  buscar,
  mutar,
  type CarteiraResumo,
  type EmpresaResumo,
  type PlacarResumo,
  type PosicaoResumo,
  type Saude,
} from "../api";

export function Carteira() {
  const [carteira, setCarteira] = useState<CarteiraResumo | null>(null);
  const [posicoes, setPosicoes] = useState<PosicaoResumo[]>([]);
  const [empresas, setEmpresas] = useState<EmpresaResumo[]>([]);
  const [placares, setPlacares] = useState<Map<number, number>>(new Map());
  const [saude, setSaude] = useState<Saude | null>(null);
  const [novo, setNovo] = useState("");
  const [ordenarPorPlacar, setOrdenarPorPlacar] = useState(false);
  const [erro, setErro] = useState(false);

  async function carregar() {
    // web-2: distingue "API fora do ar" de "carteira vazia" — sem o try/catch, uma
    // falha de fetch caía no mesmo estado de carteira-vazia e mandava re-seedar um
    // banco já populado.
    try {
      setSaude(await buscar<Saude>("/api/saude"));
      const carteiras = await buscar<CarteiraResumo[]>("/api/carteiras");
      if (carteiras.length === 0) return;
      setCarteira(carteiras[0]);
      setPosicoes(await buscar<PosicaoResumo[]>(`/api/carteiras/${carteiras[0].id}/posicoes`));
      setEmpresas(await buscar<EmpresaResumo[]>("/api/empresas"));
      void buscar<PlacarResumo[]>("/api/placares").then((lista) =>
        setPlacares(new Map(lista.map((p) => [p.codigo_cvm, p.valor]))),
      );
    } catch {
      setErro(true);
    }
  }
  useEffect(() => {
    void carregar();
  }, []);

  if (erro)
    return (
      <main className="pagina">
        <p className="nota">
          Não consegui falar com o servidor. Verifique se a API está no ar
          (<code>uv run python -m api.app</code>) e recarregue.
        </p>
      </main>
    );

  if (!carteira)
    return (
      <main className="pagina">
        <p className="nota">
          Rode o seed do piloto: <code>uv run python -m api.seed_piloto</code>
        </p>
      </main>
    );

  const porCodigo = new Map(empresas.map((e) => [e.codigo_cvm, e]));
  const fora = empresas.filter((e) => !posicoes.some((p) => p.codigo_cvm === e.codigo_cvm));
  const cob = saude?.cobertura ?? {};
  return (
    <main className="pagina">
      <header className="cabecalho">
        <div className="eyebrow" style={{ marginTop: "0.4rem" }}>
          análise de disclosure B3 · piloto
        </div>
        <h1>Cobertura contínua da sua carteira</h1>
        <p className="explica">
          A Binah lê tudo que cada empresa publica e mantém um dossiê por empresa. Quando
          o comportamento muda, o achado passa por revisão humana e chega no seu e-mail.
        </p>
      </header>

      <section className="secao">
        <div className="eyebrow">como usar</div>
        <h2>Três portas, uma rotina</h2>
        <ol className="passos">
          <li>
            <strong>Monte a carteira</strong> abaixo — só as empresas dela entram no seu
            radar diário.
          </li>
          <li>
            <strong>Abra o dossiê</strong> de qualquer posição para investigar: tom das
            calls trimestre a trimestre, promessas do management, red flags e todos os
            documentos, sempre com link para a fonte original.
          </li>
          <li>
            <strong>Receba os alertas por e-mail</strong> — cada um passa antes pela{" "}
            <a href="http://127.0.0.1:8010">fila de revisão</a>. Se não chegou nada, é
            porque nada mudou: silêncio é sinal, não defeito.
          </li>
        </ol>
      </section>

      <section className="secao">
        <div className="eyebrow">cobertura hoje</div>
        <h2>O que já está no banco</h2>
        <div className="fatos">
          <div className="fato">
            <div className="valor">{cob.empresas ?? "—"}</div>
            <div className="rotulo">empresas no universo</div>
          </div>
          <div className="fato">
            <div className="valor">{cob.com_documentos ?? "—"}</div>
            <div className="rotulo">com documentos CVM</div>
          </div>
          <div className="fato">
            <div className="valor">{cob.com_balancos ?? "—"}</div>
            <div className="rotulo">com balanços (ITR/DFP)</div>
          </div>
          <div className="fato">
            <div className="valor">{cob.com_calls ?? "—"}</div>
            <div className="rotulo">com calls analisadas</div>
          </div>
        </div>
        <p className="explica">
          Documentos e balanços cobrem o universo inteiro. A análise profunda — tom de
          call, promessas, extração por LLM — roda hoje nas empresas marcadas com
          “análise completa” na tabela abaixo; expandir para as demais é rodar o
          backfill (decisão de custo de API, não de código).
        </p>
      </section>

      <section className="secao">
        <div className="eyebrow">carteira “{carteira.nome}”</div>
        <h2>{posicoes.length} posições acompanhadas</h2>
        <p className="explica">
          Clique na empresa para abrir o dossiê; clique em “placar” para ordenar e ver
          quem pede atenção primeiro.
        </p>
        <details className="como-ler">
          <summary>como ler o placar</summary>
          <p className="nota">
            O placar Binah começa em 100 e desconta o que fugiu do padrão nos últimos 12
            meses — a composição de cada placar (achado a achado) está no topo do dossiê.
          </p>
        </details>
        <table className="lista">
          <thead>
            <tr>
              <th>empresa</th>
              <th
                className="ordenavel"
                title="ordenar do menor para o maior"
                onClick={() => setOrdenarPorPlacar(!ordenarPorPlacar)}
              >
                placar {ordenarPorPlacar ? "▲" : "↕"}
              </th>
              <th>cobertura</th>
              <th>na carteira desde</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {(ordenarPorPlacar
              ? [...posicoes].sort(
                  (a, b) =>
                    (placares.get(a.codigo_cvm) ?? 100) - (placares.get(b.codigo_cvm) ?? 100),
                )
              : posicoes
            ).map((p) => {
              const info = porCodigo.get(p.codigo_cvm);
              const valor = placares.get(p.codigo_cvm);
              return (
                <tr key={p.codigo_cvm}>
                  <td>
                    <Link to={`/empresas/${p.codigo_cvm}`}>
                      <strong>{p.nome_pregao}</strong>
                    </Link>
                    {info && info.tickers.length > 0 && (
                      <span className="nota" style={{ marginLeft: "0.5rem" }}>
                        {info.tickers.join(" · ")}
                      </span>
                    )}
                  </td>
                  <td>
                    <span
                      className={`placar-num ${valor != null && valor < 70 ? "quente" : ""} ${
                        valor != null && valor >= 70 && valor < 90 ? "morno" : ""
                      }`}
                      style={{ fontWeight: 650, fontVariantNumeric: "tabular-nums" }}
                    >
                      {valor ?? "—"}
                    </span>
                  </td>
                  <td>
                    {info?.tem_calls ? (
                      <span className="chip completa">análise completa</span>
                    ) : (
                      <span className="chip neutro">docs + balanços</span>
                    )}
                  </td>
                  <td>{p.adicionado_em.slice(0, 10)}</td>
                  <td>
                    <button
                      onClick={async () => {
                        await mutar(
                          `/api/carteiras/${carteira.id}/posicoes/${p.codigo_cvm}`,
                          "DELETE",
                        );
                        void carregar();
                      }}
                    >
                      remover
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <p>
          <select value={novo} onChange={(e) => setNovo(e.target.value)}>
            <option value="">adicionar empresa…</option>
            {fora.map((e) => (
              <option key={e.codigo_cvm} value={e.codigo_cvm}>
                {e.nome_pregao}
                {e.tickers.length > 0 ? ` (${e.tickers.join(", ")})` : ""}
                {e.tem_calls ? " · análise completa" : ""}
              </option>
            ))}
          </select>{" "}
          <button
            className="primario"
            disabled={!novo}
            onClick={async () => {
              await mutar(`/api/carteiras/${carteira.id}/posicoes`, "POST", {
                codigo_cvm: Number(novo),
              });
              setNovo("");
              void carregar();
            }}
          >
            adicionar
          </button>
        </p>
      </section>
    </main>
  );
}
