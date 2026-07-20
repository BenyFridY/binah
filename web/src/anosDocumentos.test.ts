import { describe, expect, it } from "vitest";

import { anosDeDocumentos } from "./anosDocumentos";

describe("anosDeDocumentos", () => {
  it("inclui 2022 (piso do escopo) e o ano atual (web-4)", () => {
    // antes: Array.from({length: anoAtual - 2022}) excluía justamente o 2022
    expect(anosDeDocumentos(2026)).toEqual(["2026", "2025", "2024", "2023", "2022"]);
  });

  it("no próprio 2022 devolve só 2022", () => {
    expect(anosDeDocumentos(2022)).toEqual(["2022"]);
  });
});
