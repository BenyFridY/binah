// Anos oferecidos no filtro de documentos: de 2022 (piso do escopo) até o ano
// atual, do mais novo ao mais antigo. (web-4: o range antigo com length =
// anoAtual - 2022 excluía justamente o 2022.)
export function anosDeDocumentos(anoAtual: number): string[] {
  const anos: string[] = [];
  for (let ano = anoAtual; ano >= 2022; ano--) anos.push(String(ano));
  return anos;
}
