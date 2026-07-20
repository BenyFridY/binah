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

  it("com carteira vazia (sem erro), aí sim manda rodar o seed", async () => {
    vi.mocked(buscar).mockImplementation((caminho: string) => {
      if (caminho === "/api/carteiras") return Promise.resolve([] as never);
      return Promise.resolve({ ok: true, versoes: {}, cobertura: {} } as never);
    });
    renderizar();
    expect(await screen.findByText(/seed_piloto/)).toBeInTheDocument();
  });
});
