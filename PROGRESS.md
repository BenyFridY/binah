# PROGRESS — Agente Analista B3

> Estado vivo do desenvolvimento. Ler no início de toda sessão; atualizar ao final de toda entrega.
> A especificação completa de cada etapa está no `analista.md` §17.

**Etapa atual:** nenhuma iniciada — próximo passo é a **Etapa 0 (Fundação)**.

## Etapas de construção (§17)

| # | Etapa | Status | Concluída em | Notas |
|---|-------|--------|--------------|-------|
| 0 | Fundação (repo, uv, ruff+mypy, pytest, docker-compose, Alembic, CI, .env) | ⬜ não iniciada | — | Decidir localização do repo (ver notas abaixo) |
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

## Notas / pendências

- ⚠️ A pasta atual está dentro do **OneDrive**. Antes da Etapa 0, decidir se o repositório de código fica aqui ou se move para fora do OneDrive (ex.: `C:\dev\analista`) — venv, `.git` e artefatos de build dentro de pasta sincronizada causam conflitos de sync e lentidão.
- Repo git ainda não inicializado (faz parte da Etapa 0).
