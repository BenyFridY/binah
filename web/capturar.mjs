// Captura das telas do Binah (tema grafite-first) — verificação visual do Bloco C.
// Uso: node capturar.mjs <dirSaida>   (a API precisa estar no ar em 127.0.0.1:8000)
import { chromium } from "playwright";

const destino = process.argv[2] ?? "capturas";
const base = "http://127.0.0.1:8000";
const telas = [
  ["carteira", `${base}/`],
  ["dossie-visao", `${base}/empresas/21350#visao`],
  ["dossie-numeros", `${base}/empresas/21350#numeros`],
  ["dossie-tom", `${base}/empresas/21350#tom`],
  ["dossie-promessas", `${base}/empresas/21350#promessas`],
  ["dossie-eventos", `${base}/empresas/21350#eventos`],
  ["dossie-documentos", `${base}/empresas/21350#documentos`],
];

const navegador = await chromium.launch();
const pagina = await navegador.newPage({ viewport: { width: 1280, height: 900 } });
for (const [nome, url] of telas) {
  await pagina.goto(url, { waitUntil: "networkidle" });
  await pagina.waitForTimeout(600); // gráficos do recharts terminarem de medir
  // abre os <details> (fontes acompanhadas, como o placar chegou a N) —
  // é onde vivem as datas de recência por pilar
  await pagina.$$eval("details", (ds) => ds.forEach((d) => (d.open = true)));
  await pagina.waitForTimeout(200);
  await pagina.screenshot({ path: `${destino}/${nome}.png`, fullPage: true });
  console.log(`ok ${nome}`);
}
await navegador.close();
