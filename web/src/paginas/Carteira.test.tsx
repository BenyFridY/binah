import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({ buscar: vi.fn(), mutar: vi.fn() }));
import { buscar } from "../api";
import { Carteira } from "./Carteira";

function renderizar() {
  render(
    <MemoryRouter>
      <Carteira />
    </MemoryRouter>,
  );
}

describe("Carteira", () => {
  beforeEach(() => vi.resetAllMocks());

  it("com a API fora do ar, avisa 'servidor' — não manda rodar o seed (web-2)", async () => {
    vi.mocked(buscar).mockRejectedValue(new Error("500 em /api/saude"));
    renderizar();
    expect(await screen.findByText(/servidor/i)).toBeInTheDocument();
    expect(screen.queryByText(/seed_piloto/)).not.toBeInTheDocument();
  });

  it("com carteira vazia (sem erro), o aviso é de produto; o comando fica com o operador", async () => {
    vi.mocked(buscar).mockImplementation((caminho: string) => {
      if (caminho === "/api/carteiras") return Promise.resolve([] as never);
      return Promise.resolve({ ok: true, versoes: {}, cobertura: {} } as never);
    });
    renderizar();
    // o comando existe, mas dentro de <details> "para o operador" — a gestora
    // lê um texto de produto, não uma instrução de shell
    expect(await screen.findByText(/seed_piloto/)).toBeInTheDocument();
    expect(screen.getByText(/para o operador/i)).toBeInTheDocument();
  });

  it("placar 100 sem dado ganha chip 'poucos dados' no ranking (web-3/api-3)", async () => {
    const porPath: Record<string, unknown> = {
      "/api/saude": { ok: true, versoes: {}, cobertura: {} },
      "/api/carteiras": [{ id: 1, nome: "piloto" }],
      "/api/carteiras/1/posicoes": [
        { codigo_cvm: 9512, nome_pregao: "COBERTA SA", adicionado_em: "2026-07-01" },
        { codigo_cvm: 14311, nome_pregao: "VAZIA SA", adicionado_em: "2026-07-02" },
      ],
      "/api/empresas": [
        { codigo_cvm: 9512, nome_pregao: "COBERTA SA", tickers: [], tem_calls: true },
        { codigo_cvm: 14311, nome_pregao: "VAZIA SA", tickers: [], tem_calls: false },
      ],
      "/api/placares": [
        { codigo_cvm: 9512, valor: 92, pilares_sem_dado: 1 },
        { codigo_cvm: 14311, valor: 100, pilares_sem_dado: 6 },
      ],
    };
    vi.mocked(buscar).mockImplementation((caminho: string) =>
      Promise.resolve(porPath[caminho] as never),
    );
    renderizar();
    expect(await screen.findByText(/VAZIA SA/)).toBeInTheDocument();
    // a empresa sem dado não pode parecer 100-impecável
    expect(screen.getByText(/poucos dados/i)).toBeInTheDocument();
    // datas do produto em DD/MM/AAAA, não ISO
    expect(screen.getByText("01/07/2026")).toBeInTheDocument();
    expect(screen.queryByText("2026-07-01")).not.toBeInTheDocument();
  });

  it("base parada avisa 'desatualizada' com a data; base fresca não (caso DIRR3)", async () => {
    const porPath: Record<string, unknown> = {
      "/api/saude": {
        ok: true,
        versoes: {},
        cobertura: {},
        base_ate: { documentos: "2026-07-03", precos: "2026-07-16" },
      },
      "/api/carteiras": [{ id: 1, nome: "piloto" }],
      "/api/carteiras/1/posicoes": [],
      "/api/empresas": [],
      "/api/placares": [],
    };
    vi.mocked(buscar).mockImplementation((caminho: string) =>
      Promise.resolve((porPath[caminho] ?? []) as never),
    );
    renderizar();
    // a data mais recente da base, em DD/MM/AAAA, e o aviso de idade
    expect(await screen.findByText(/base até 16\/07\/2026/)).toBeInTheDocument();
    expect(screen.getByText(/desatualizada/i)).toBeInTheDocument();
    expect(screen.getByText(/rodar_cargas/)).toBeInTheDocument();
  });

  it("base fresca mostra a data sem alarme", async () => {
    const hoje = new Date().toISOString().slice(0, 10);
    const porPath: Record<string, unknown> = {
      "/api/saude": {
        ok: true,
        versoes: {},
        cobertura: {},
        base_ate: { documentos: hoje, precos: hoje },
      },
      "/api/carteiras": [{ id: 1, nome: "piloto" }],
      "/api/carteiras/1/posicoes": [],
      "/api/empresas": [],
      "/api/placares": [],
    };
    vi.mocked(buscar).mockImplementation((caminho: string) =>
      Promise.resolve((porPath[caminho] ?? []) as never),
    );
    renderizar();
    expect(await screen.findByText(/base até/)).toBeInTheDocument();
    expect(screen.queryByText(/desatualizada/i)).not.toBeInTheDocument();
  });
});
