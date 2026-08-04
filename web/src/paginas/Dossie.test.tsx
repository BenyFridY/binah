import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({ buscar: vi.fn() }));
import { buscar } from "../api";
import { Dossie } from "./Dossie";

function renderizar() {
  render(
    <MemoryRouter initialEntries={["/empresas/9512"]}>
      <Routes>
        <Route path="/empresas/:codigoCvm" element={<Dossie />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("Dossie", () => {
  beforeEach(() => vi.resetAllMocks());

  it("não trava em 'carregando' quando o cabeçalho falha (web-1)", async () => {
    vi.mocked(buscar).mockRejectedValue(new Error("404 em /dossie"));
    renderizar();
    // mostra um estado de erro recuperável, não o spinner infinito
    expect(await screen.findByText(/não|erro|indisponível/i)).toBeInTheDocument();
    expect(screen.queryByText(/^carregando/i)).not.toBeInTheDocument();
  });

  it("'atenção agora' só mostra sinais recentes e promessas vivas (gap-3-2)", async () => {
    const cab = {
      codigo_cvm: 9512,
      nome_pregao: "TESTE SA",
      setor: null,
      situacao: "ATIVO",
      tickers: [],
      ultima_atualizacao: {},
      contagens: { red_flags_recentes: 0, promessas_vivas: 1, documentos: 0 },
      disclaimer: "",
    };
    const tom = {
      serie: [],
      quarentenas: 0,
      estado: "ok",
      marcadores: [
        { tipo: "drift_confirmado", periodo: "2022T1", descricao: "DRIFT VELHO", recente: false },
        { tipo: "drift_confirmado", periodo: "2026T1", descricao: "DRIFT NOVO", recente: true },
      ],
    };
    const promessa = (metrica: string, dormente: boolean, vencida: boolean) => ({
      metrica,
      texto_original: `promessa ${metrica}`,
      prazo_declarado: null,
      periodo_origem: "2024T1",
      status_atual: "abandonada_silenciosamente",
      dormente,
      vencida,
      prazo_fim: null,
      historico: [],
      evidencia: { trecho: null, link: null, pagina: null, timestamp_inicio_seg: null },
      confronto: null,
    });
    const porPath: Record<string, unknown> = {
      dossie: cab,
      tom,
      promessas: [promessa("VIVA", false, false), promessa("DORMENTE", true, false)],
      "red-flags": [],
      insiders: { meses: [], dizer_fazer: [] },
      aluguel: { series: [], nota: "" },
      debentures: { series: [], nota: "" },
      numeros: { indicadores: [], series: [], nota: "" },
      placar: { valor: 100, descontos: [], cobertura: [], nota: "" },
      documentos: { total: 0, pagina: 1, itens: [] },
    };
    vi.mocked(buscar).mockImplementation((caminho: string) => {
      const chave = caminho.split("?")[0].split("/").pop() ?? "";
      return Promise.resolve((porPath[chave] ?? {}) as never);
    });

    renderizar();
    // o drift recente aparece; o de 2022 não é "atenção agora"
    expect(await screen.findByText(/DRIFT NOVO/)).toBeInTheDocument();
    expect(screen.queryByText(/DRIFT VELHO/)).not.toBeInTheDocument();
    // a promessa abandonada VIVA aparece; a dormente não
    expect(screen.getByText(/promessa VIVA/)).toBeInTheDocument();
    expect(screen.queryByText(/promessa DORMENTE/)).not.toBeInTheDocument();
  });

  it("dizer vs fazer conta a ordem temporal real, sem 'enquanto vendia' (honestidade-2)", async () => {
    // A venda ocorre DURANTE o trimestre T; a call sobre T acontece DEPOIS do
    // fecho (0-2 tri) — o copy não pode insinuar simultaneidade de relógio.
    const porPath: Record<string, unknown> = {
      dossie: {
        codigo_cvm: 9512,
        nome_pregao: "TESTE SA",
        setor: null,
        situacao: "ATIVO",
        tickers: [],
        ultima_atualizacao: {},
        contagens: { red_flags_recentes: 0, promessas_vivas: 0, documentos: 0 },
        disclaimer: "",
      },
      tom: { serie: [], quarentenas: 0, estado: "ok", marcadores: [] },
      promessas: [],
      "red-flags": [],
      insiders: {
        meses: [],
        dizer_fazer: [
          {
            trimestre: "2026T1",
            cargo: "Diretor ou Vinculado",
            pct_saldo_vendido: 0.21,
            confianca_media: 4.5,
            recente: true,
          },
        ],
      },
      aluguel: { series: [], nota: "" },
      debentures: { series: [], nota: "" },
      numeros: { indicadores: [], series: [], nota: "" },
      placar: { valor: 100, descontos: [], cobertura: [], nota: "" },
      documentos: { total: 0, pagina: 1, itens: [] },
    };
    vi.mocked(buscar).mockImplementation((caminho: string) => {
      const chave = caminho.split("?")[0].split("/").pop() ?? "";
      return Promise.resolve((porPath[chave] ?? {}) as never);
    });

    renderizar();
    const card = await screen.findByText(/Dizer vs fazer/);
    expect(card.closest("div")).toHaveTextContent(/vendeu 21%.*durante o 2026T1/);
    expect(card.closest("div")).toHaveTextContent(/call sobre o 2026T1.*depois/);
    expect(screen.queryByText(/enquanto vend/i)).not.toBeInTheDocument();
  });

  it("badge da aba promessas usa a contagem do SERVIDOR e datas saem em DD/MM/AAAA (web-5)", async () => {
    const porPath: Record<string, unknown> = {
      dossie: {
        codigo_cvm: 9512,
        nome_pregao: "TESTE SA",
        setor: null,
        situacao: "ATIVO",
        tickers: [],
        ultima_atualizacao: { documentos: "2026-03-15" },
        contagens: { red_flags_recentes: 0, promessas_vivas: 3, documentos: 1 },
        disclaimer: "",
      },
      tom: { serie: [], quarentenas: 0, estado: "ok", marcadores: [] },
      // o cliente só recebeu 1 promessa (paginação/filtro futuro não pode
      // divergir do cabeçalho): o badge tem que mostrar o 3 do servidor
      promessas: [
        {
          metrica: "margem",
          texto_original: "p",
          prazo_declarado: null,
          periodo_origem: "2026T1",
          status_atual: "abandonada_silenciosamente",
          dormente: false,
          vencida: false,
          prazo_fim: null,
          historico: [],
          evidencia: { trecho: null, link: null, pagina: null, timestamp_inicio_seg: null },
          confronto: null,
        },
      ],
      "red-flags": [],
      insiders: { meses: [], dizer_fazer: [] },
      aluguel: { series: [], nota: "" },
      debentures: { series: [], nota: "" },
      numeros: { indicadores: [], series: [], nota: "" },
      placar: { valor: 100, descontos: [], cobertura: [], nota: "" },
      documentos: { total: 0, pagina: 1, itens: [] },
    };
    vi.mocked(buscar).mockImplementation((caminho: string) => {
      const chave = caminho.split("?")[0].split("/").pop() ?? "";
      return Promise.resolve((porPath[chave] ?? {}) as never);
    });

    renderizar();
    await screen.findByText(/TESTE SA/);
    const abaPromessas = screen.getByRole("button", { name: /promessas/i });
    expect(abaPromessas).toHaveTextContent("3"); // servidor, não o length local
    // status humano, sem enum manipulado na view; data BR nas fontes
    expect(screen.getByText(/até 15\/03\/2026/)).toBeInTheDocument();
  });

  it("recência por pilar: 'até DD/MM/AAAA' + idade quando o dado está velho (caso DIRR3)", async () => {
    // call de 11/03 num dossiê aberto meses depois: a idade tem que aparecer;
    // o pilar com dado fresco não ganha alerta de idade
    const fresco = new Date(Date.now() - 5 * 86_400_000).toISOString().slice(0, 10);
    const porPath: Record<string, unknown> = {
      dossie: {
        codigo_cvm: 9512,
        nome_pregao: "TESTE SA",
        setor: null,
        situacao: "ATIVO",
        tickers: [],
        ultima_atualizacao: { tom: "2026-03-11", precos: fresco },
        contagens: { red_flags_recentes: 0, promessas_vivas: 0, documentos: 0 },
        disclaimer: "",
      },
      tom: {
        serie: [
          {
            transcript_id: 1,
            periodo: "2026T1",
            event_type: "tri",
            speaker: "Paulo Sousa",
            confianca: 4,
            hedging: 2,
            evasao: 2,
            especificidade: 4,
            incerto: false,
            degradado: false,
          },
        ],
        quarentenas: 0,
        estado: "ok",
        marcadores: [],
      },
      promessas: [],
      "red-flags": [],
      insiders: { meses: [], dizer_fazer: [] },
      aluguel: { series: [], nota: "" },
      debentures: { series: [], nota: "" },
      numeros: { indicadores: [], series: [], nota: "" },
      placar: {
        valor: 100,
        descontos: [],
        cobertura: [
          { pilar: "tom", avaliavel: true, motivo: null, ultima_observacao: "2026-03-11" },
          { pilar: "insider", avaliavel: true, motivo: null, ultima_observacao: fresco },
        ],
        nota: "",
      },
      documentos: { total: 0, pagina: 1, itens: [] },
    };
    vi.mocked(buscar).mockImplementation((caminho: string) => {
      const chave = caminho.split("?")[0].split("/").pop() ?? "";
      return Promise.resolve((porPath[chave] ?? {}) as never);
    });

    renderizar();
    await screen.findByText(/TESTE SA/);
    // detalhe do placar: a data da FONTE por pilar, com rótulo humano
    expect(screen.getByText(/tom das calls até 11\/03\/2026/)).toBeInTheDocument();
    // só o pilar velho ganha a idade (call de março, meses atrás)
    expect(screen.getAllByText(/há \d+ dias/)).toHaveLength(1);
    // aba tom diz a data da última call analisada
    fireEvent.click(screen.getByRole("button", { name: /tom das calls/i }));
    expect(await screen.findByText(/última call analisada: 11\/03\/2026/)).toBeInTheDocument();
  });
});
