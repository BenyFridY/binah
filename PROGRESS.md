# PROGRESS — Agente Analista B3

> Estado vivo do desenvolvimento. Ler no início de toda sessão; atualizar ao final de toda entrega.
> A especificação completa de cada etapa está no `analista.md` §17.

**Etapa atual:** Etapa 3 concluída (2026-07-07). Pendentes de decisão do Beny: **backfill completo dos PDFs** (~33,9k docs, projeção real 24,3 GB, ~10h com pausa 0,5s — rodar com `uv run python -m ingestion.download_pdfs`, sem `--limite`) e **início da Etapa 4 ou 5** — nada disso começa sem pedido explícito. Cadastro no Download Múltiplo (tarefa 1 da Semana 1) segue em aberto, por e-mail a suporteexterno@cvm.gov.br.

## Etapas de construção (§17)

| # | Etapa | Status | Concluída em | Notas |
|---|-------|--------|--------------|-------|
| 0 | Fundação (repo, uv, ruff+mypy, pytest, docker-compose, Alembic, CI, .env) | ✅ concluída | 2026-07-07 | 11 testes verdes (1 de integração), ruff+mypy limpos, CI verde no GitHub |
| 1 | Cadastro do universo (companies + aliases, IBrX-100) | ✅ concluída | 2026-07-07 | 96 empresas / 223 aliases carregados; 30 testes verdes (5 integração); `uv run python -m ingestion.carga_universo` |
| 2 | Ingestão metadados IPE | ✅ concluída | 2026-07-07 | 33.975 docs (2023-2026, 96 empresas), 1.962 vínculos de versão; 48 testes verdes (11 integração); `uv run python -m ingestion.carga_ipe` |
| 3 | Download de PDFs | ✅ concluída | 2026-07-07 | rad direto (caminho A §4.2) → `data/raw/` + sha256 + DLQ; lote e2e de 100 PDFs reais 100% ok; 59 testes verdes (17 integração); `uv run python -m ingestion.download_pdfs`. Backfill completo aguarda OK do Beny |
| 4 | Financials estruturados (CSVs ITR/DFP) | ⬜ não iniciada | — | Regras §15: escala, ordem, consolidado, 4T |
| 5 | Parsing (PyMuPDF4LLM → Docling) | ⬜ não iniciada | — | |
| 6 | Extração v0 (Fato Relevante end-to-end) | ⬜ não iniciada | — | Mini golden de 5 docs |
| 7 | Áudio + transcrição (5 empresas-teste) | ⬜ não iniciada | — | |
| 8 | Score de tom v0 (rubrica ancorada) | ⬜ não iniciada | — | |
| 9 | Sinais longitudinais (baseline, drift, promessas, diff FRE) | ⬜ não iniciada | — | |
| 10 | Alertas + revisão humana | ⬜ não iniciada | — | |
| 11 | App dossiê + briefing (FastAPI + React) | ⬜ não iniciada | — | |

## Tarefas da Semana 1 (Apêndice A — bloqueadores técnicos)

- [ ] 1. Solicitar cadastro no Download Múltiplo da CVM (Suporte Externo — grátis) — **solicitado em 2026-07-07** (e-mail do Beny a suporteexterno@cvm.gov.br); primeira resposta foi genérica (apontou os portais públicos, sem processar o cadastro); follow-up enviado pedindo o cadastro específico OU confirmação expressa de que o serviço foi descontinuado — qualquer das duas respostas fecha a tarefa (o pipeline já opera pelo caminho A: dados abertos + rad, validado na Etapa 3)
- [x] 2. Testar download em lote de 50 PDFs via `Link_Download` (rad.cvm.gov.br) — feito em 2026-07-07 na Etapa 3: 200 requests reais (2 lotes de 50, duas vezes), 0 falhas, sem sinal de rate limit com pausa 0,5s; 100% PDFs válidos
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
- 2026-07-07 — **(Etapa 2) Achados de dado real do IPE**: 87 pares de linhas byte a byte idênticas em 2026 — deduplicadas; `Data_Referencia` com anos-lixo digitados (3026/3036) — parseiam como data válida; `Assunto` pode ser multivalorado com separador `|`; versões somem do arquivo regenerado (v2 da Petrobras) — o banco acumula tudo, nada é deletado.
- 2026-07-07 — **(Etapa 2, CORREÇÃO do §15.11) `Protocolo_Entrega` NÃO é único — a identidade de documento é o `numProtocolo` do link (`protocolo_enet`)**. Beny pediu revisão dos achados ("pesquise melhor... precisa ter certeza"); a investigação nos **24 anos publicados (2003-2026, 737k linhas)** provou: (a) centenas de colisões reais/ano em 2015-2025 — o mesmo protocolo em dois documentos distintos (pico: 655 em 2019); prova física: dois PDFs diferentes baixados e conferidos por hash sob o mesmo protocolo do BB; (b) o campo **não existe antes de 2015** (100% vazio em 2003-2014 — pular linha sem protocolo apagaria o histórico); (c) `numProtocolo` do `Link_Download`: presente em 100% das linhas desde 2003, **zero colisões**; (d) o dicionário oficial da CVM nunca prometeu unicidade do protocolo (e confirma `Data_Entrega` como `date`, sem hora). Migração `d2c67d16cbdf`: `protocolo_enet` UNIQUE (backfill a partir do link), `protocolo_cvm` vira metadado anulável. **Re-backfill recuperou 118 documentos** antes descartados silenciosamente (4 Fatos Relevantes, incl. Itaú "Projeções 2023"; comunicados Petrobras/Braskem). O `analista.md` §15.11 ainda precisa ser corrigido pelo Beny (ou autorizar a edição).
- 2026-07-07 — **(Estratégia de fontes, conversa com Beny)** "o edge não é ficar 200% na CVM": CVM segue como *catálogo* (registro legal, point-in-time, homogêneo); o sinal diferenciado já vem de fontes não-CVM no plano (§4.4: MZ/MZiQ, sites de RI, YouTube — Etapas 7-8). Research de sell-side: risco legal (conteúdo proprietário) + é opinião de terceiro; possível camada futura de "divergência vs consenso" (ideia fase 2, não fonte do pipeline). Nota p/ Etapa 3: `rad.cvm.gov.br` bloqueia `curl` mas aceita `httpx` com User-Agent de navegador; content-type mente (`text/html` servindo PDF).
- 2026-07-07 — **(Etapa 2) Infra**: registro em `pipeline_runs` extraído para `ingestion/pipeline.py` (`registrar_execucao`, reusado pela carga do universo); download com retry/backoff (3 tentativas, 1s/2s; 404 = ano inexistente → pulado). Job incremental = rodar o CLI sem flags (baixa ano corrente + anterior, os únicos que a CVM atualiza semanalmente); a carga NUNCA toca `status`/`raw_path`/`sha256` (progresso do pipeline é intocável). Agendamento/cron fica para o deploy.

- 2026-07-07 — **(Etapa 3) Caminho de download = rad direto (A do §4.2)**, decisão do Beny: o `Link_Download` funciona hoje; o cadastro no Download Múltiplo (caminho B) corre em paralelo — **e-mail a suporteexterno@cvm.gov.br** (razão social/nome, CNPJ/CPF, endereço, contato, motivo; a CVM devolve login/senha por e-mail; o gov.br não tem fluxo online para isso, só e-mail/0800-944-3535). Caminho B entra como plano B institucional quando chegar.
- 2026-07-07 — **(Etapa 3) Storage local** (decisão do Beny): PDFs em `data/raw/` (fora do git) com chave `ipe/{ano}/{protocolo_enet}.{ext}` — a MESMA chave que valerá no bucket (R2/B2) no deploy; migrar = copiar arquivos, banco intocado. `Settings.raw_storage_dir`.
- 2026-07-07 — **(Etapa 3) DLQ genérica** (`dlq`: §18 exige, §12.2 não definia shape): uma carta por (job, referencia), falha recorrente acumula `tentativas` via upsert, sucesso posterior preenche `resolvido_em` — nada é deletado. Falha de um documento não derruba o job (vira carta e o lote segue); a extração da Etapa 6 reutiliza a tabela. Migração `64bf7ec5b744`.
- 2026-07-07 — **(Etapa 3) Achados reais do rad**: content-type MENTE (`text/html` servindo `%PDF`) → classificação por magic bytes, nunca por header; protocolo inexistente devolve **HTTP 200 com página HTML de erro** (não 404!) → tratada como falha, nunca sucesso silencioso (fixtures reais das duas coisas em `tests/fixtures/`); bloqueia cliente sem User-Agent de navegador; conteúdo não-PDF é preservado como `.bin` e contado como anomalia. Retry compartilhado extraído para `ingestion/http.py`.
- 2026-07-07 — **(Etapa 3) Números do lote e2e (tarefa 2 da Semana 1)**: 100 docs baixados (2×50), 100% PDF válido, 0 falhas em 200 requests no dia; média 750 KB, mediana 253 KB (máx. 14 MB em Assembleia/Comunicado); **projeção 24,3 GB para os 33.975 docs**; ~1,1 s/doc com pausa 0,5s → backfill completo ≈ 10h. Ordem de download: mais recentes primeiro.
- 2026-07-07 — **(Etapa 3) Suíte isolada em banco `<nome>_test`** — bug real descoberto no e2e: as fixtures de integração truncavam o banco REAL e, com a Etapa 3, deixavam documentos 'baixados' órfãos (a carga preserva progresso por design e não conserta). Fixture `url_banco_teste` cria o banco de teste e aponta `DATABASE_URL` do ambiente (prioridade sobre `.env`, vale para o Alembic); rodar `pytest` não toca mais o banco real (provado: suíte inteira + contagens intactas). Estado órfão do banco real foi limpo (14 docs resetados para 'descoberto').

## Notas / pendências

- ✅ (resolvida 2026-07-07) Localização do repo: movido para `C:\dev\analista`; git inicializado e push feito para `BenyFridY/analista` (privado).
- ✅ (resolvida 2026-07-07) `target_metadata` do Alembic aponta para `core.models.Base.metadata` desde a Etapa 1.
- ✅ (resolvida 2026-07-07, Etapa 3) Os testes de integração rodavam contra o banco real e o truncavam/poluíam — agora a suíte usa um banco separado `<nome>_test` (fixture `url_banco_teste` no conftest); rodar `pytest` não exige mais recarga nenhuma.
- O endpoint da carteira IBrX-100 é o backend do site da B3 (não documentado como API). Se quebrar, alternativa: CSV manual da carteira teórica no site.
