# PROGRESS — Agente Analista B3

> Estado vivo do desenvolvimento. Ler no início de toda sessão; atualizar ao final de toda entrega.
> A especificação completa de cada etapa está no `analista.md` §17.

**Etapa atual:** Etapa 0 concluída (2026-07-07). Próxima: **Etapa 1 (Cadastro do universo)** — iniciar somente com pedido explícito do Beny.

## Etapas de construção (§17)

| # | Etapa | Status | Concluída em | Notas |
|---|-------|--------|--------------|-------|
| 0 | Fundação (repo, uv, ruff+mypy, pytest, docker-compose, Alembic, CI, .env) | ✅ concluída | 2026-07-07 | 11 testes verdes (1 de integração), ruff+mypy limpos, CI verde no GitHub |
| 1 | Cadastro do universo (companies + aliases, IBrX-100) | ⬜ não iniciada | — | |
| 2 | Ingestão metadados IPE | ⬜ não iniciada | — | Ler §15 antes |
| 3 | Download de PDFs | ⬜ não iniciada | — | Depende do cadastro Download Múltiplo CVM |
| 4 | Financials estruturados (CSVs ITR/DFP) | ⬜ não iniciada | — | Regras §15: escala, ordem, consolidado, 4T |
| 5 | Parsing (PyMuPDF4LLM → Docling) | ⬜ não iniciada | — | |
| 6 | Extração v0 (Fato Relevante end-to-end) | ⬜ não iniciada | — | Mini golden de 5 docs |
| 7 | Áudio + transcrição (5 empresas-teste) | ⬜ não iniciada | — | |
| 8 | Score de tom v0 (rubrica ancorada) | ⬜ não iniciada | — | |
| 9 | Sinais longitudinais (baseline, drift, promessas, diff FRE) | ⬜ não iniciada | — | |
| 10 | Alertas + revisão humana | ⬜ não iniciada | — | |
| 11 | App dossiê + briefing (FastAPI + React) | ⬜ não iniciada | — | |

## Tarefas da Semana 1 (Apêndice A — bloqueadores técnicos)

- [ ] 1. Solicitar cadastro no Download Múltiplo da CVM (Suporte Externo — grátis)
- [ ] 2. Testar download em lote de 50 PDFs via `Link_Download` (rad.cvm.gov.br) — estabilidade e rate limit
- [ ] 3. Baixar e explorar CSVs de ITR/DFP de 5 empresas — conferir números vs releases
- [ ] 4. Localizar áudio de calls de 10 empresas (2023-2025) — medir taxa de disponibilidade da cascata
- [ ] 5. Transcrever 2 calls (API) + extração de teste com schema Pydantic
- [ ] 5b. Diff de qualidade: nossa transcrição vs transcrição oficial MZ das mesmas 2 calls
- [ ] 6. Escolher 2-3 casos históricos da demo retroativa (Light + outros) com desenho anti look-ahead
- [ ] 7. Iniciar golden dataset: anotar 5 documentos à mão + rascunhar rubrica de tom com âncoras

## Decisões tomadas em sessão

*(registrar aqui decisões que surgirem durante o desenvolvimento e que não estão no analista.md — data + decisão + motivo)*

- 2026-07-07 — Estrutura de trabalho criada: CLAUDE.md (metodologia), PROGRESS.md (este arquivo), skill `/etapa`, permissões em `.claude/settings.json`.
- 2026-07-07 — **Repo movido do OneDrive para `C:\dev\analista`** (`.git`/`.venv` em pasta sincronizada causam conflitos). Backup passa a ser o GitHub: repo privado `BenyFridY/analista`. Reabrir o Claude Code na pasta nova; a cópia no OneDrive fica intocada até o Beny remover.
- 2026-07-07 — Python pinado em 3.13 (`requires-python >=3.12`); build hatchling com os 8 pacotes do monorepo §18 (`web/` só na Etapa 11).
- 2026-07-07 — Postgres **17-alpine**; compose real em `infra/docker-compose.yml` com wrapper `compose.yaml` na raiz (`include:`) para o comando canônico `docker compose up -d postgres` funcionar da raiz.
- 2026-07-07 — **Porta local do Postgres = 5433** (um Postgres nativo do Windows ocupa a 5432); parametrizada via `POSTGRES_PORT`/`DATABASE_URL` no `.env`. CI usa 5432 normalmente.
- 2026-07-07 — CI GitHub Actions: `uv sync --locked` → ruff check/format → mypy → pytest com Postgres 17 service container (`actions/checkout@v7`, `astral-sh/setup-uv@v8`). Evals entram no CI quando o golden dataset existir (§7.1).
- 2026-07-07 — Teste de paridade garante que todo campo novo do `Settings` apareça no `.env.example`.

## Notas / pendências

- ✅ (resolvida 2026-07-07) Localização do repo: movido para `C:\dev\analista`; git inicializado e push feito para `BenyFridY/analista` (privado).
- Migrações futuras: apontar `target_metadata` em `alembic/env.py` para o metadata dos modelos do `core` quando eles nascerem (Etapa 1).
