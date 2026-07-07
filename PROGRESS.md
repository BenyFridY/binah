# PROGRESS — Agente Analista B3

> Estado vivo do desenvolvimento. Ler no início de toda sessão; atualizar ao final de toda entrega.
> A especificação completa de cada etapa está no `analista.md` §17.

**Etapa atual:** Etapa 2 concluída (2026-07-07). Próxima: **Etapa 3 (Download de PDFs)** — iniciar somente com pedido explícito do Beny. Depende do cadastro no Download Múltiplo da CVM (tarefa 1 da Semana 1); reler §15 antes.

## Etapas de construção (§17)

| # | Etapa | Status | Concluída em | Notas |
|---|-------|--------|--------------|-------|
| 0 | Fundação (repo, uv, ruff+mypy, pytest, docker-compose, Alembic, CI, .env) | ✅ concluída | 2026-07-07 | 11 testes verdes (1 de integração), ruff+mypy limpos, CI verde no GitHub |
| 1 | Cadastro do universo (companies + aliases, IBrX-100) | ✅ concluída | 2026-07-07 | 96 empresas / 223 aliases carregados; 30 testes verdes (5 integração); `uv run python -m ingestion.carga_universo` |
| 2 | Ingestão metadados IPE | ✅ concluída | 2026-07-07 | 33.857 docs (2023-2026, 96 empresas), 1.953 vínculos de versão; 46 testes verdes (10 integração); `uv run python -m ingestion.carga_ipe` |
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
- 2026-07-07 — **(Etapa 1) `pipeline_runs` antecipada** para esta etapa por decisão do Beny (§18 "todo job registrado — sem exceção"); retry/backoff e DLQ continuam nas Etapas 2-3. `corporate_events` adiada: tem FK para `documents`, que só nasce na Etapa 2.
- 2026-07-07 — **(Etapa 1) Ponte ticker→código CVM**: carteira IBrX-100 (endpoint do site da B3, índice `IBXX`) → FCA valor mobiliário (ticker↔CNPJ) → cadastro CVM (CNPJ→código). O campo `Codigo_Negociacao` do FCA é **autodeclarado e tem lixo real** (BTG "000000", CSN "4030", CSN Mineração "25585", Marfrig "ADR") → validação por regex de formato + fallback determinístico via busca de listadas da B3 com match exato de radical. Hoje: 95/99 papéis via FCA, 4/99 via fallback; 96 empresas após dedupe de classes (PETR3/PETR4 etc.).
- 2026-07-07 — **(Etapa 1) Achados de dado real**: portal da CVM publica só a última versão de cada FCA (validado em 2025 e 2026 — sem seleção por `Versao`; mescla anual por CNPJ, ano mais recente vence); cadastro tem 107 empresas duplicadas (registro BALCÃO + BOLSA) — dedupe prefere a linha BOLSA; CNPJ da B3 vem sem zeros à esquerda — normalização com `zfill(14)`; CNPJ armazenado sempre como 14 dígitos.
- 2026-07-07 — **(Etapa 1) Convenções**: universo = só IBrX-100 (não as ~2,7k do cadastro); URLs das fontes são constantes de `ingestion/universo.py` (não são segredo — `Settings` intocado); colunas de curadoria (`ri_url`, `ri_platform`, `youtube_channel`) nunca são tocadas pela carga; fixtures reais marcadas como binárias no `.gitattributes` (bytes ISO-8859-1/CRLF preservados).

- 2026-07-07 — **(Etapa 2) Categorias IPE default** (decisão do Beny): as 8 do produto — Fato Relevante, Comunicado ao Mercado, Aviso aos Acionistas, Assembleia, Reunião da Administração, Dados Econômico-Financeiros, Comunicação sobre Transação entre Partes Relacionadas, Informações de Companhias em RJ/Extrajudicial. Config em `Settings.ipe_categorias_relevantes` (§15.9); 55 categorias existem no arquivo real.
- 2026-07-07 — **(Etapa 2) `documents.data_entrega` com precisão DIÁRIA** (decisão do Beny): o CSV do IPE traz só a data, sem hora (validado em 2023-2026; o §15.8 não vale para o IPE). Armazenado TIMESTAMPTZ à meia-noite America/Sao_Paulo; enriquecível na Etapa 3 sem migração. Backtests devem comparar por dia.
- 2026-07-07 — **(Etapa 2) Vínculo de versões conservador e recomputado**: o IPE **não tem chave de identidade de documento** (verificado: colunas, `Protocolo_Entrega` e `numProtocolo`/`numSequencia` do link são únicos por linha nos 4 anos). Agrupamento por (empresa, categoria, tipo, espécie, data_referência, assunto); vínculo `substituido_por_id` só em cadeias inequívocas (1 protocolo por versão; lacunas reais tipo v1→v3→v4 são válidas); grupo ambíguo (115 colisões reais/ano) fica NULL e é contado em `pipeline_runs.erros`. Recomputação sobre o banco inteiro a cada carga: cadeias cross-year se fecham e grupos que viram ambíguos são desligados (autocorretivo). Vincular errado esconderia documento real — pior falha; duplicata sem vínculo é visível e barata.
- 2026-07-07 — **(Etapa 2) Achados de dado real do IPE**: 392 linhas/ano sem protocolo (todas "Relatório Proventos") — puladas e contadas; 86 pares de linhas byte a byte idênticas — deduplicadas; 3 protocolos de 2023 reaparecem no arquivo de 2024 — dedupe entre arquivos (primeiro da lista vence); `Data_Referencia` com anos-lixo digitados (3026/3036) — parseiam como data válida; `Assunto` pode ser multivalorado com separador `|`; versões somem do arquivo regenerado (v2 da Petrobras) — o banco acumula tudo, nada é deletado.
- 2026-07-07 — **(Etapa 2) Infra**: registro em `pipeline_runs` extraído para `ingestion/pipeline.py` (`registrar_execucao`, reusado pela carga do universo); download com retry/backoff (3 tentativas, 1s/2s; 404 = ano inexistente → pulado). Job incremental = rodar o CLI sem flags (baixa ano corrente + anterior, os únicos que a CVM atualiza semanalmente); a carga NUNCA toca `status`/`raw_path`/`sha256` (progresso do pipeline é intocável). Agendamento/cron fica para o deploy.

## Notas / pendências

- ✅ (resolvida 2026-07-07) Localização do repo: movido para `C:\dev\analista`; git inicializado e push feito para `BenyFridY/analista` (privado).
- ✅ (resolvida 2026-07-07) `target_metadata` do Alembic aponta para `core.models.Base.metadata` desde a Etapa 1.
- Os testes de integração **truncam** `documents`/`companies`/`company_aliases`/`pipeline_runs` no banco local — depois de rodar a suíte, re-rodar `uv run python -m ingestion.carga_universo` e `uv run python -m ingestion.carga_ipe --anos 2023 2024 2025 2026` (ou separar um banco de teste; avaliar na Etapa 3).
- O endpoint da carteira IBrX-100 é o backend do site da B3 (não documentado como API). Se quebrar, alternativa: CSV manual da carteira teórica no site.
