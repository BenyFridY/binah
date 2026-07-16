import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  buscar,
  mutar,
  type CarteiraResumo,
  type EmpresaResumo,
  type PosicaoResumo,
} from "../api";

export function Carteira() {
  const [carteira, setCarteira] = useState<CarteiraResumo | null>(null);
  const [posicoes, setPosicoes] = useState<PosicaoResumo[]>([]);
  const [empresas, setEmpresas] = useState<EmpresaResumo[]>([]);
  const [novo, setNovo] = useState("");

  async function carregar() {
    const carteiras = await buscar<CarteiraResumo[]>("/api/carteiras");
    if (carteiras.length === 0) return;
    setCarteira(carteiras[0]);
    setPosicoes(await buscar<PosicaoResumo[]>(`/api/carteiras/${carteiras[0].id}/posicoes`));
    setEmpresas(await buscar<EmpresaResumo[]>("/api/empresas"));
  }
  useEffect(() => {
    void carregar();
  }, []);

  if (!carteira)
    return (
      <main className="pagina">
        <p className="nota">
          Rode o seed do piloto: <code>uv run python -m api.seed_piloto</code>
        </p>
      </main>
    );

  const fora = empresas.filter((e) => !posicoes.some((p) => p.codigo_cvm === e.codigo_cvm));
  return (
    <main className="pagina">
      <div className="topo">
        <span style={{ fontSize: "0.85rem", color: "#b7d3f6" }}>Analista B3 — piloto</span>
        <h1>Carteira “{carteira.nome}”</h1>
        <div className="meta">
          <strong>{posicoes.length}</strong> posições acompanhadas · clique na empresa para
          abrir o dossiê
        </div>
      </div>

      <section className="bloco">
        <h2>Posições</h2>
        <table className="lista">
          <thead>
            <tr>
              <th>empresa</th>
              <th>código CVM</th>
              <th>desde</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {posicoes.map((p) => (
              <tr key={p.codigo_cvm}>
                <td>
                  <Link to={`/empresas/${p.codigo_cvm}`}>
                    <strong>{p.nome_pregao}</strong>
                  </Link>
                </td>
                <td>{p.codigo_cvm}</td>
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
            ))}
          </tbody>
        </table>
        <p>
          <select value={novo} onChange={(e) => setNovo(e.target.value)}>
            <option value="">adicionar empresa…</option>
            {fora.map((e) => (
              <option key={e.codigo_cvm} value={e.codigo_cvm}>
                {e.nome_pregao}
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
