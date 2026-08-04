// matchers do jest-dom (toBeInTheDocument, toHaveTextContent, …) no vitest
import "@testing-library/jest-dom/vitest";
// sem globals do vitest, o RTL não registra o cleanup sozinho — sem isto o DOM
// de um teste vaza no seguinte e getByText acha elementos duplicados
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(cleanup);

// jsdom não implementa ResizeObserver; o ResponsiveContainer do recharts exige
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as never;
