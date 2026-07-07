# Agente Analista B3

Agente de IA que cobre empresas listadas da B3 como um analista de buy-side: lê tudo que cada empresa publica (CVM, RI, calls), mantém dossiê longitudinal por empresa e alerta gestoras proativamente sobre drift de tom, promessas abandonadas e red flags.

## Fontes da verdade

- **`analista.md`** — documento de produto e especificação de implementação (v4.0). É a autoridade final: modelo de dados (§12), taxonomias fechadas (§13), schemas de extração (§14), armadilhas do dado CVM (§15), entregas (§16), ordem de construção (§17), convenções (§18), DoD (§19). Em conflito entre qualquer coisa e o `analista.md`, o `analista.md` ganha — e se ele parecer errado ou ambíguo, perguntar ao Beny **antes** de codar.
- **`PROGRESS.md`** — estado atual do desenvolvimento: etapa em andamento, o que já foi entregue, decisões de sessão. Ler no início de toda sessão de trabalho; atualizar ao final de toda entrega.

## Metodologia de trabalho (inegociável)

Este projeto avança devagar, com verificação a cada passo. A camada de qualidade É o produto (§7).

1. **Uma etapa por vez.** Seguir a ordem da tabela §17. Nunca começar a etapa N+1 sem a etapa N com testes verdes, lint/typecheck limpos e `PROGRESS.md` atualizado.
2. **Plano antes de código.** Toda etapa (ou mudança não trivial) começa com um plano curto aprovado pelo Beny: escopo exato, quais testes provam a entrega, o que fica de fora. Usar plan mode para etapas inteiras. O comando `/etapa` encapsula esse fluxo.
3. **Teste primeiro (TDD).** Escrever o teste que falha antes da implementação, mostrá-lo falhando, implementar o mínimo para passar, refatorar verde. Testes de dado externo usam **fixtures reais** (CSV/PDF/trechos baixados da CVM) — nunca dados inventados que "parecem" o formato da CVM.
4. **Passos pequenos.** Cada ciclo entrega algo rodável e testado. Tarefa que não cabe num ciclo é quebrada antes de começar.
5. **"Pronto" tem definição:** `uv run pytest` verde + `uv run ruff check .` limpo + `uv run mypy .` limpo, com output mostrado. Sem isso o status é "em andamento", nunca "pronto".
6. **Nada de suposição sobre dado externo.** Formato de CSV da CVM, estrutura de site de RI, comportamento de endpoint: validar com amostra real antes de escrever parser. Ler §15 do `analista.md` ANTES de qualquer código de ingestão.
7. **LLM nunca faz trabalho que código faz melhor** (§14). Diffs, hashes, contas e regras determinísticas ficam em código; o LLM classifica e extrai.
8. **Prompts e schemas passam por eval.** Quando o golden dataset existir (§7.1), nenhuma mudança de prompt/modelo/schema entra sem os evals passarem.

## Convenções de engenharia (resumo do §18)

- Python 3.12+, gerenciado com `uv`; ruff (lint + format); mypy estrito; pytest
- Monorepo: `ingestion/ · parsing/ · extraction/ · signals/ · alerts/ · api/ · web/ · evals/ · infra/` + pacote `core/` (modelos SQLAlchemy + Pydantic compartilhados)
- Migrações só via Alembic — nunca DDL manual
- Config via pydantic-settings; segredos NUNCA no repo (`.env` no `.gitignore` desde o commit 1)
- Todo job de pipeline: idempotente, registrado em `pipeline_runs`, retry com backoff, DLQ — sem exceção
- Commits convencionais (`feat:`, `fix:`, `test:`, `chore:` …), pequenos e frequentes
- Timestamps em UTC (exibição em America/Sao_Paulo); `Data_Entrega` da CVM é a verdade point-in-time; `versao_pipeline` em toda linha derivada de LLM; nada é deletado — status e histórico sempre

## Comandos (válidos a partir da Etapa 0)

- Testes: `uv run pytest`
- Lint: `uv run ruff check .` · Formato: `uv run ruff format .`
- Tipos: `uv run mypy .`
- Banco local: `docker compose up -d postgres`
- Migração: `uv run alembic upgrade head`
