import { describe, expect, it } from "vitest";
import { fmtData, fmtDataOuPeriodo, fmtMesAno, fmtPct } from "./formatos";

describe("formatos pt-BR", () => {
  it("datas ISO viram DD/MM/AAAA (o padrão único do produto)", () => {
    expect(fmtData("2024-03-15")).toBe("15/03/2024");
    expect(fmtData("2024-03-15T00:00:00-03:00")).toBe("15/03/2024");
  });

  it("mês de referência (insiders) vira MM/AAAA", () => {
    expect(fmtMesAno("2024-03-01")).toBe("03/2024");
  });

  it("quando pode ser data OU período, só a data é reformatada", () => {
    expect(fmtDataOuPeriodo("2024-03-15")).toBe("15/03/2024");
    expect(fmtDataOuPeriodo("2023T4")).toBe("2023T4");
    expect(fmtDataOuPeriodo("2023")).toBe("2023");
  });

  it("percentual com vírgula decimal (mata o 12.3% convivendo com 12,3%)", () => {
    expect(fmtPct(0.213, 1)).toBe("21,3%");
    expect(fmtPct(0.21, 0)).toBe("21%");
  });
});
