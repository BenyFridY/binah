// Cores de DATAVIZ do tema grafite-first — alinhadas aos tokens do estilo.css.
// Paleta categórica validada contra a superfície dos painéis (#171a21) pelo
// validador six-checks (2026-07-22): ordem fixa, CVD-safe, todas >= 3:1.
// O âmbar é cor de SINAL (ponto do último tri, filete da marca) — nunca série.

export const VIZ = {
  serie: "#3987e5", // série única (sparklines de números/aluguel/crédito)
  sinal: "#eda100", // âmbar — ReferenceDot do último ponto
  anelSinal: "#171a21", // anel do ReferenceDot = superfície do painel
  grade: "#262b35",
  tick: "#78818f",
  drift: "#f26d6d", // ReferenceLine de drift confirmado
} as const;

// dimensões do tom — ordem de exibição fixa (a validação é da sequência)
export const DIMENSOES_CORES = {
  confianca: "#3987e5",
  hedging: "#d95926",
  evasao: "#9085e9",
  especificidade: "#199e70",
} as const;
