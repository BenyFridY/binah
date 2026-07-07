---
name: etapa
description: Executa uma etapa do plano de construção (§17 do analista.md) com o fluxo disciplinado do projeto - ler spec, planejar em plan mode, testes primeiro, implementar, verificar, atualizar PROGRESS.md. Use ao iniciar ou retomar qualquer etapa (ex. "/etapa 2") ou quando o usuário pedir para continuar o desenvolvimento.
---

# Fluxo de etapa — Agente Analista B3

Executar a etapa indicada em $ARGUMENTS. Se $ARGUMENTS estiver vazio, usar a etapa atual apontada no `PROGRESS.md`.

Este fluxo existe porque o projeto avança devagar e com verificação em cada passo. Não pular fases nem executá-las fora de ordem.

## 1. Contexto (sempre, mesmo em sessão retomada)

- Ler `PROGRESS.md`. Confirmar que a etapa anterior está concluída (status verde). Se não estiver, **parar e reportar** — não começar etapa nova sobre base incompleta.
- Ler no `analista.md` a linha da etapa na tabela §17 **e** as seções que ela referencia (modelo de dados §12, taxonomias §13, schemas §14, entregas §16).
- Se a etapa envolve ingestão ou parsing de dado CVM: ler §15 (armadilhas) integralmente antes de planejar.

## 2. Plano

- Entrar em plan mode e propor um plano curto:
  - escopo exato da etapa (o que entra, o que explicitamente fica de fora),
  - lista dos testes que provarão a entrega (nomes e o que cada um verifica),
  - fixtures reais necessárias (qual documento/CSV baixar da CVM para usar nos testes),
  - riscos e pontos de dúvida na spec.
- Só sair do plan mode com aprovação explícita do Beny. Dúvida de spec não se resolve por suposição — pergunta-se.

## 3. TDD

- Escrever primeiro os testes e mostrá-los **falhando** (red).
- Implementar o mínimo para passar (green). Refatorar com testes verdes.
- Dado externo (CVM, RI, áudio) sempre via fixture real gravada em `tests/fixtures/` — nunca dado sintético inventado.

## 4. Verificação

- Rodar e mostrar o output de: `uv run pytest` · `uv run ruff check .` · `uv run mypy .`
- Se a etapa tem comportamento observável (script, job, API), exercitar de ponta a ponta uma vez e mostrar o resultado real.
- Qualquer falha: corrigir antes de reportar. Nunca declarar "pronto" com verificação pendente.

## 5. Fechamento

- Atualizar `PROGRESS.md`: status da etapa, o que foi entregue, decisões tomadas na sessão (com data).
- Propor commit convencional (`feat:`, `test:`, `chore:` …) com diff resumido.
- **Não iniciar a etapa seguinte** sem pedido explícito do Beny.
