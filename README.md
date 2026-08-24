<p align="center">
  <img src="docs/capa.png" alt="Binah — análise de disclosure · B3" width="920" />
</p>

<p align="center">
  <strong>A Binah lê tudo que cada empresa listada na B3 publica — fatos relevantes, balanços,<br />
  formulários de referência, transcrições de calls — mantém um dossiê longitudinal por empresa<br />
  e avisa quando o comportamento do management muda.</strong>
</p>

<p align="center">
  <a href="#o-que-ela-entrega">📊 O que ela entrega</a> ·
  <a href="#como-funciona">⚙️ Como funciona</a> ·
  <a href="#rodando-local">🚀 Rodando local</a> ·
  <a href="#fontes-e-limites">📚 Fontes e limites</a>
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3987e5?logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-api-199e70?logo=fastapi&logoColor=white" />
  <img alt="React + TypeScript" src="https://img.shields.io/badge/React%20%2B%20TS-front-5c9aea?logo=react&logoColor=white" />
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-point--in--time-4a6a8f?logo=postgresql&logoColor=white" />
  <img alt="testes" src="https://img.shields.io/badge/testes-456%20%2B%2016-eda100" />
</p>

> **🇬🇧 TL;DR** — Binah is an analyst agent for companies listed on B3 (Brazil's stock exchange). It reads everything a company publishes — filings, earnings-call transcripts, IR material (**~34k documents, ~800k pages, 99.997% text extraction**) — keeps a longitudinal dossier per company, and alerts when management behavior changes: tone drift, quietly abandoned guidance, red flags. LLMs do structured extraction; deterministic code does every comparison — **the LLM never does work that code does better**. Quality is enforced by golden datasets and eval gates in CI. Stack: Python 3.12 · PostgreSQL · FastAPI · React. Docs below are in Portuguese — happy to walk through it in English: giberof18@gmail.com

---

![Carteira — cobertura contínua](docs/capturas/carteira.png)

## O que ela entrega

- **Dossiê longitudinal por empresa** — tudo que a Binah já leu, cada achado com link para a fonte original:
  - **Tom das calls**: nota 1–5 por porta-voz em quatro dimensões (confiança, hedging, evasão, especificidade), com rubrica ancorada e citação que justifica cada nota. Drift só é sinal com dois eventos consecutivos contra a base histórica do próprio porta-voz.
  - **Promessas × entregas**: o guidance dito nas calls vira alvo estruturado e é confrontado **deterministicamente** com o realizado dos balanços — prometido × entregue, sem opinião no meio.
  - **Red flags**: saída de executivo fora de ciclo, mudança de fator de risco no FRE, venda relevante de insider (CVM 44), atraso de documento — taxonomia fechada, nada inventado.
  - **Contexto de mercado**: aluguel/short (B3) e spread de crédito (Anbima) como insumos de leitura, não de score — o estudo de evento mostrou que não predizem.
- **Placar por empresa** com pesos calibrados por **estudo de evento em dado real** (retorno anormal acumulado vs. índice, janelas +1..+20/+60): cada desconto tem evidência medida, e a cobertura é honesta — pilar sem dado se declara, não finge estar limpo.
- **Alertas por e-mail com revisão humana** — cada achado passa por um revisor antes de chegar à gestora. Silêncio é sinal, não defeito.

![Dossiê — visão geral](docs/capturas/dossie-visao.png)

## Como funciona

```
ingestion → parsing → extraction → signals → alerts · api · web
                          (Postgres no centro; tudo point-in-time)
```

- **Ingestão** — CSVs e PDFs da CVM (IPE, ITR/DFP, FRE, VLMO), aluguel de ações da B3, debêntures da Anbima. Todo job é idempotente, registrado em `pipeline_runs`, com retry/backoff e fila de cartas mortas (DLQ) — nada falha em silêncio.
- **Parsing** — pymupdf4llm para o grosso do corpus + Docling/OCR roteado por perda medida (não por palpite). Corpus real: ~34 mil documentos, ~800 mil páginas, 99,997% com texto.
- **Extração LLM** — Claude com structured outputs, dupla passada com divergência auditada por código, custo contabilizado por documento. Princípio inegociável: **o LLM nunca faz trabalho que código faz melhor** — diffs, hashes, contas e confrontos são determinísticos.
- **Sinais point-in-time** — a data de entrega na CVM é a verdade temporal; nenhum sinal enxerga o futuro (sem look-ahead), o que permite backtest honesto.
- **Qualidade é o produto** — golden dataset com gate de eval no CI (mudança de prompt/modelo só entra se os evals passam), TDD com fixtures reais baixadas da CVM (nunca dado sintético que "parece" o formato), mypy estrito, migrações só via Alembic, nada é deletado — status e histórico sempre.

## Stack

Python 3.12 · [uv](https://docs.astral.sh/uv/) · SQLAlchemy + Alembic · PostgreSQL · FastAPI · React (Vite + TypeScript) · Recharts · pytest / ruff / mypy · Claude API (Anthropic)

## Rodando local

```bash
docker compose up -d postgres      # banco
uv run alembic upgrade head        # schema
uv run pytest                      # suíte (fixtures reais, sem rede)
uv run python -m api.app           # app em http://127.0.0.1:8000
```

O front é servido pelo próprio FastAPI (build em `web/`: `npm install && npm run build`). As telas nascem vazias — quem as popula são os jobs de pipeline (`ingestion/`, `extraction/`, `signals/`), que baixam apenas dado público.

## Fontes e limites

Todos os dados vêm de fontes públicas: CVM (dados abertos e RAD), B3 e Anbima. Este material é analítico e **não constitui recomendação de investimento**.

---

*Binah (בינה) — "entendimento": a capacidade de distinguir uma coisa da outra.*
