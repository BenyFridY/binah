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
    return <main style={{ maxWidth: 900, margin: "2rem auto" }}>Rode o seed do piloto: <code>uv run python -m api.seed_piloto</code></main>;

  const fora = empresas.filter((e) => !posicoes.some((p) => p.codigo_cvm === e.codigo_cvm));
  return (
    <main style={{ maxWidth: 900, margin: "2rem auto", padding: "0 1rem" }}>
      <h1>Carteira “{carteira.nome}” — {posicoes.length} posições</h1>
      <table cellPadding={6} style={{ borderCollapse: "collapse", width: "100%" }}>
        <thead>
          <tr style={{ textAlign: "left", borderBottom: "2px solid #ccc" }}>
            <th>Empresa</th><th>Código CVM</th><th>Desde</th><th></th>
          </tr>
        </thead>
        <tbody>
          {posicoes.map((p) => (
            <tr key={p.codigo_cvm} style={{ borderBottom: "1px solid #eee" }}>
              <td><Link to={`/empresas/${p.codigo_cvm}`}>{p.nome_pregao}</Link></td>
              <td>{p.codigo_cvm}</td>
              <td>{p.adicionado_em.slice(0, 10)}</td>
              <td>
                <button
                  onClick={async () => {
                    await mutar(`/api/carteiras/${carteira.id}/posicoes/${p.codigo_cvm}`, "DELETE");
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
            <option key={e.codigo_cvm} value={e.codigo_cvm}>{e.nome_pregao}</option>
          ))}
        </select>{" "}
        <button
          disabled={!novo}
          onClick={async () => {
            await mutar(`/api/carteiras/${carteira.id}/posicoes`, "POST", { codigo_cvm: Number(novo) });
            setNovo("");
            void carregar();
          }}
        >
          adicionar
        </button>
      </p>
    </main>
  );
}
