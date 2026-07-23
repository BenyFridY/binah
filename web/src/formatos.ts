// Formatos pt-BR — a régua única do produto: números já saem com vírgula via
// toLocaleString; datas ISO cruas ("2024-03-15") não podem chegar na tela.

export function fmtData(iso: string): string {
  const [ano, mes, dia] = iso.slice(0, 10).split("-");
  return `${dia}/${mes}/${ano}`;
}

export function fmtMesAno(iso: string): string {
  const [ano, mes] = iso.slice(0, 7).split("-");
  return `${mes}/${ano}`;
}

// "quando" pode ser data ISO ou período ("2023T4", "2023") — só data reformata
export function fmtDataOuPeriodo(quando: string): string {
  return /^\d{4}-\d{2}-\d{2}/.test(quando) ? fmtData(quando) : quando;
}

export function fmtPct(fracao: number, casas = 1): string {
  return `${(fracao * 100).toLocaleString("pt-BR", { maximumFractionDigits: casas })}%`;
}
