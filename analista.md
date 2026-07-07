# Agente Analista B3 — Documento de Produto

**Versão:** 3.0 · Julho 2026
**Status:** Definição de MVP — pré-validação com clientes
**Mudanças vs v1.0:** MVP focado exclusivamente na lente Equity (crédito vira fase 2); seção de fontes de dados e stack técnica expandida com pesquisa de julho/2026 (APIs, frameworks, custos); cronograma recalibrado.
**Mudanças v2.1:** seção 4.4 reescrita — mapa completo das fontes de calls/earnings (transcrições MZ, plataformas de webcast, Quartr API, podcasts, YouTube, ADRs) com cascata de aquisição por empresa.
**Mudanças v2.2:** cascata de calls revisada após auditoria de qualidade das transcrições prontas — transcrição própria (áudio → Whisper) vira a fonte padrão do **score de tom**; transcrições MZ/RI ficam para extração de **fatos e promessas** e como fallback. Erros reais documentados nas transcrições oficiais.
**Mudanças v3.0:** nova seção 7 — **Framework de Qualidade, Confiabilidade e Confiança** (golden dataset e evals, metodologia do score com rubrica ancorada, versionamento de modelo com política de reprocessamento, estatística de drift vs ruído, viés de look-ahead na demo, human-in-the-loop, monitoramento de silêncio, segurança/confidencialidade da carteira). Riscos e semana 1 atualizados. Seções seguintes renumeradas.
**Mudanças v4.0:** adicionada a **Parte II — Especificação de Implementação** (seções 12-19): modelo de dados completo, taxonomias de red flags e alertas com regras, schemas de extração por tipo de documento, especificação do dossiê e do briefing, armadilhas conhecidas do dado CVM (encoding, escala de moeda, reapresentações, 4T derivado, consolidado vs individual, identificador canônico), ordem de construção do código em 12 etapas, convenções de engenharia e Definition of Done do MVP. Documento pronto para iniciar o desenvolvimento.
**Resumo em uma frase:** Um agente de IA que cobre as empresas listadas da B3 como um analista de buy-side cobriria 10 papéis — lendo todos os documentos, mantendo dossiê longitudinal por empresa e alertando gestoras proativamente sobre mudanças de tom, promessas abandonadas e red flags.

---

## 1. Tese do produto

*(Sem mudança de substância vs v1.0 — problema, oportunidade e "por que agora" mantidos.)*

Gestoras brasileiras precisam acompanhar dezenas a centenas de emissores com times de 2-5 analistas. O volume de disclosure (2.817 Fatos Relevantes em 2025, FREs de 300-400 páginas, calls sem transcript) é impossível de cobrir manualmente. A pesquisa XP (mar/2026, 71 gestoras, R$ 5 tri) confirma que IA virou infraestrutura diária, mas concentrada em operação — não em research. A literatura acadêmica segue replicando que variação de tom gerencial prediz revisões futuras, e a captura comercial disso é inexistente no Brasil. O dado é público, gratuito, com 23 anos de histórico e point-in-time nativo.

---

## 2. Cenário competitivo

*(Mantido da v1.0.)* O espaço vazio é o **analista proativo e longitudinal**: Economatica MCP ocupa consulta reativa; AlphaSense não tem profundidade em português/CVM; BridgeWise é varejo; ChatGPT genérico não tem dado nem memória. Risco principal segue sendo a Economatica construir por cima da base dela; mitigação por velocidade e ativos proprietários (transcrição de calls, extração profunda de FRE).

---

## 3. O produto: lente Equity primeiro (DECISÃO v2.0)

### 3.1 Por que equity-only no MVP

A v1.0 propunha "um motor, duas lentes" (equity + crédito). Decisão revisada: **o MVP é 100% equity**. Racional registrado:

1. **Dado uniforme e garantido.** ITR, DFP, FRE e Fatos Relevantes são padronizados na CVM para todo o universo, mesmo formato e cadência. Em crédito, cada escritura é um PDF jurídico único, com covenant definido de forma própria (cada "EBITDA ajustado" é diferente) — extração cara, validação manual come o cronograma, e emissores fechados quebram o dado público.
2. **Tolerância a erro.** O produto de crédito exige precisão de auditoria no dia 1 (um recálculo de covenant errado destrói a confiança para sempre). O produto de equity exige insight interessante no dia 1 — score de tom é interpretativo por natureza. O segundo é alcançável num MVP; o primeiro não.
3. **Equity valida o diferencial real.** O coração da tese é análise longitudinal (tom, promessas, drift) — 100% testável em equity. Covenants são feature de precisão, não o diferencial defensável.

**Crédito não morre:** vira fase 2 explícita e argumento de venda ("hoje equity, covenants no roadmap"). Muitas gestoras têm as duas mesas — entra pela porta de equity, expande dentro da casa.

### 3.2 O que o agente faz (lente Equity)

1. **Lê tudo** que cada empresa coberta publica (CVM, RI, calls)
2. **Nunca esquece** — dossiê vivo por empresa com todo o histórico
3. **Compara a empresa com ela mesma** ao longo do tempo:
   - Drift de tom entre calls e releases (piora/melhora de confiança do management)
   - Rastreamento de promessas de guidance: cumprida / pendente / silenciosamente abandonada
   - Divergência call vs filing formal (ITR/DFP/FRE) do mesmo período
   - Mudanças em fatores de risco do FRE entre versões
   - Red flags: linguagem sobre alavancagem, evasão em Q&A, troca de auditor, saída de executivos
4. **Reporta proativamente** — o gestor não pergunta; o agente avisa

### 3.3 O que o produto NÃO é

- Não é chat conversacional (Economatica MCP ocupa essa camada)
- Não é agregador de notícias
- Não faz recomendação de compra/venda (Resolução CVM 20/2021 — parecer jurídico antes do comercial)
- Não cobre empresas fechadas nem debêntures no MVP

---

## 4. Fontes de dados — mapa definitivo (pesquisado em julho/2026)

**Resposta à pergunta central: NADA de entrada manual de dados.** Todo o pipeline é automatizado por download HTTP direto, APIs REST e scraping controlado. O único trabalho manual é o **cadastro inicial do universo** (mapear, para cada uma das ~100-120 empresas: ticker ↔ código CVM ↔ URL do site de RI ↔ canal do webcast) e a **auditoria amostral** de qualidade das extrações. Estimativa: 2-3 dias de trabalho manual one-off para o cadastro.

### 4.1 CVM — Portal de Dados Abertos (espinha dorsal; grátis, sem autenticação)

| O que | Como acessar | Detalhe |
|---|---|---|
| **Metadados IPE** (Fatos Relevantes, Comunicados, Avisos, atas, apresentações) | Download HTTP direto de ZIP anual com CSV: `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_AAAA.zip` | Ano corrente e anterior atualizados semanalmente com reapresentações; histórico desde 2003. Cada linha traz empresa, categoria, assunto, `Data_Entrega` (point-in-time nativo) e `Link_Download` |
| **ITR / DFP estruturados** | Mesmo portal, conjuntos `cia_aberta-doc-itr` e `cia_aberta-doc-dfp` | **Achado importante: as demonstrações financeiras já vêm em CSV estruturado** (BP, DRE, DFC, DVA por conta contábil). Não é preciso parsear PDF de balanço — os números vêm prontos, linha a linha |
| **FRE estruturado** | Conjunto `cia_aberta-doc-fre` | Grande parte do FRE também vem em CSVs por seção (administradores, remuneração, capital, etc.). Fatores de risco e texto corrido exigem o documento completo |
| **Cadastro de companhias** | Conjunto de dados cadastrais | CNPJ, código CVM, situação — base do mapeamento ticker↔empresa |
| **API CKAN** | O portal expõe API REST padrão CKAN para descoberta programática de datasets | Alternativa ao download direto de ZIP |

### 4.2 Download dos documentos individuais (PDFs) — dois caminhos

**Caminho A (padrão):** o campo `Link_Download` de cada linha do CSV aponta para o documento em `rad.cvm.gov.br`. É endpoint público, mas o teste de download em lote fora do sandbox segue **pendente e é tarefa da semana 1** (validar headers, rate limit, estabilidade).

**Caminho B (plano oficial, descoberto na pesquisa):** a CVM mantém o serviço de **Download Múltiplo** (`seguro.bmfbovespa.com.br/rad/download/SolicitaDownload.asp`), ativo desde 2006, feito exatamente para sistemas externos baixarem em lote ITR, DFP, IPE, FRE e FCA. Exige **cadastro prévio gratuito** junto ao Suporte Externo da CVM (informando o motivo de interesse); a CVM devolve login/senha e a consulta é via POST, retornando lista de URLs por janela de até 24h. **Ação: solicitar o cadastro já na semana 1** — é o caminho institucional, estável e "abençoado" pela CVM, e elimina o risco do scraping do rad.

### 4.3 Cotações e fundamentos prontos (contexto de mercado)

Não faz sentido construir ingestão própria de preço. Opções avaliadas:

| Provedor | O que oferece | Custo | Papel no produto |
|---|---|---|---|
| **brapi.dev** | API REST; cotações (delay 5-15 min), OHLCV 15+ anos, BP/DRE/DFC/DVA desde 2009, dividendos; SDKs oficiais Python e TypeScript | Plano gratuito p/ teste; planos pagos acessíveis (nível centenas de R$/mês) | Preço e retorno pós-evento (contexto do alerta: "desde a call, o papel caiu 8%") |
| **bolsai** | Fundamentos com TTM, 11 anos trimestral, **MCP nativo** | Gratuito/pago | Alternativa/complemento à brapi |
| **Dados de Mercado (API)** | Bolsa + **macro: Focus, curvas de juros, índices econômicos** | Pago | Fase 2 (camada macro/Copom) |
| **B3 for Developers** | APIs oficiais licenciadas (market data, aluguel de ações) | Licença corporativa | Desnecessário no MVP; short interest fica pra depois |

### 4.4 Voz do management — mapa completo de fontes (expandido na v2.1)

**Descoberta central da pesquisa:** o problema de calls é menor do que a v1.0 assumia. Existe muito mais transcript escrito em português do que parecia — e a maior parte está concentrada em poucos hubs padronizados.

#### 4.4.1 Transcrições escritas prontas (prioridade 1 — custo zero de transcrição)

| Fonte | O que tem | Como capturar |
|---|---|---|
| **MZ / MZiQ** (`api.mziq.com`) | A MZ é a maior consultoria de RI do Brasil e **produz transcrições oficiais em português** ("Transcrição da Teleconferência") para grande parte das listadas — BRF, Porto Seguro, IRB, Locaweb, Mater Dei etc. Os PDFs ficam num file manager com API padronizada (`api.mziq.com/mzfilemanager/v2/d/{uuid}/{uuid}`) | Os sites de RI hospedados na MZiQ compartilham a mesma estrutura — **um scraper serve para dezenas de empresas**. Mapear no cadastro do universo quais empresas usam MZiQ |
| **CVM — IPE** | Releases de resultados e apresentações são protocolados no IPE; **algumas empresas protocolam a própria transcrição da call** como documento IPE | Já capturado pela ingestão da Camada 1 — classificar por categoria/assunto no CSV |
| **Sites de RI — "Central de Resultados"** | Padrão consolidado do mercado: cada trimestre traz release, apresentação, planilha, **áudio e transcrição** na mesma página (ex: C&A, Telefônica) | Playwright por empresa; estrutura repetitiva facilita templates de scraper por plataforma de RI (MZiQ, Riweb/Prisma, sites próprios) |
| **Investing.com BR e agregadores** | Publicam transcrições de calls (cobertura BR parcial) | Fonte complementar, não estrutural |

**⚠️ Auditoria de qualidade (v2.2) — transcrições prontas NÃO são ground truth:**

Verificação por amostragem (BRF 2T24, Porto Seguro 1T26, Mater Dei, IRB) encontrou problemas reais:

1. **Erros de transcrição não revisados:** cabeçalho de trimestre errado (Mater Dei: capa diz "2T21", o executivo abre falando do 3T21), frases quebradas ("que nós já citou aqui"), verbos trocados ("compartilhe" por "compartilho"), separadores decimais inconsistentes ("1.14 vezes")
2. **Disclaimer da própria MZ:** documento classificado como "transcrição simples", qualidade dependente do áudio, sem responsabilidade por falhas
3. **Risco de edição/higienização:** transcrições oficiais tendem a remover hesitações, falsos começos e gaguejos — que são exatamente parte do sinal de tom e evasão que o produto mede
4. **Heterogeneidade quebra a análise longitudinal:** se o score do 1T vem de transcrição MZ e o do 2T do nosso Whisper, um drift detectado pode ser artefato da troca de fonte, não mudança real do management

**Consequência de arquitetura:** transcrição pronta e transcrição própria têm papéis diferentes (ver cascata 4.4.4 revisada).

#### 4.4.2 Áudio/vídeo para transcrição própria (prioridade 2 — onde não há transcript)

| Fonte | O que tem | Como capturar |
|---|---|---|
| **YouTube (canais de RI)** | Muitas empresas transmitem e arquivam a call no YouTube | `yt-dlp` — também resolve parte do retroativo |
| **Players das plataformas de webcast** | As calls acontecem em 3-4 plataformas dominantes: **MZiQ Webcast**, **Riweb Meetings (Prisma)** e **Zoom** — replays ficam embutidos no site de RI | `yt-dlp` cobre a maioria dos players HTML5; casos específicos com Playwright + captura de stream |
| **Podcasts (Spotify/RSS)** | Existem feeds que republicam calls de empresas brasileiras como episódios de podcast (ex: EarningsCast, com calls como Simpar 1T21), além de empresas que publicam a própria call como podcast | RSS de podcast é trivial de ingerir e é **fonte de áudio retroativo** que não expira como webcast |
| **Quartr API** | Cobertura global de 15.000+ empresas em 65+ mercados: **áudio ao vivo e gravado, calendário de eventos, slides e filings, com identificadores consistentes** — inclui empresas brasileiras. Limitação-chave confirmada: **transcripts só para eventos em inglês** | Opção paga que resolve de uma vez: calendário de calls (quando cada empresa fala), áudio confiável e retroativo. Avaliar custo vs scraping próprio; a limitação de transcript em inglês **confirma que a transcrição PT é exatamente o gap** que nosso Whisper preenche |

#### 4.4.3 Bônus: empresas com ADR (dupla listagem EUA)

As ~25-30 maiores (Vale, Petrobras, Itaú, Ambev, Nu...) fazem call em inglês com transcript farto (Quartr, agregadores) e protocolam 20-F/6-K na SEC (EDGAR, API pública gratuita). Dois usos: (a) transcript inglês pronto onde o PT falta; (b) **sinal novo e barato: divergência entre o discurso em PT e em EN da mesma empresa no mesmo trimestre** — ninguém monitora isso.

#### 4.4.4 Cascata de aquisição REVISADA (v2.2) — fonte separada por tipo de sinal

A regra deixa de ser "pega o mais barato" e passa a ser "cada sinal usa a fonte certa":

**Sinal A — Score de tom / evasão (como foi dito):**
1. **Padrão: áudio → transcrição própria (Whisper/gpt-4o-transcribe)**, sempre que houver áudio (YouTube, replay de RI, podcast, Quartr). Fonte uniforme = comparação longitudinal válida. Custo ~US$ 0,36/call — irrelevante
2. Sem áudio → transcrição MZ/RI como fallback, **com flag `fonte_degradada`** no banco: o score do trimestre entra na série marcado, e drifts calculados sobre trimestre com flag têm threshold de alerta mais conservador
3. Nada → "call sem cobertura neste trimestre"

**Sinal B — Fatos, promessas, guidance (o que foi dito):**
1. Transcrição oficial em PT (MZiQ/RI/IPE) → usa, custo zero; erro pontual de transcrição não destrói extração factual
2. Não existe → usa a transcrição própria já gerada para o Sinal A
3. Nada → releases e apresentações (CVM/IPE) cobrem o guidance formal

**Regra de consistência:** dentro de uma mesma empresa, uma vez estabelecida a fonte do score de tom, ela não muda silenciosamente — troca de fonte gera evento registrado na série temporal (auditável no dossiê).

**Risco de histórico (revisado):** com MZiQ + YouTube + podcasts, a expectativa de retroativo de calls sobe consideravelmente vs v2.0 — mas segue best-effort. A tarefa 4 da Semana 1 (medir taxa real de disponibilidade em 10 empresas) agora testa a cascata completa.

### 4.5 Fase 2 (inalterado)

Banco Central (APIs abertas SGS/Olinda para atas, Focus, séries), reguladores setoriais (ANEEL/ANP/ANS), CADE, Datajud. Notícias por último, se entrarem.

---

## 5. MVP — escopo fechado (revisado)

### 5.1 Cobertura

- **~100 empresas**: IBrX-100 (corte da v1.0 de "120 + emissores de debênture" cai junto com a lente crédito)
- **Histórico retroativo:** 3-4 anos completo na camada documental CVM; calls retroativas best-effort (ver 4.4)
- Small caps como upgrade futuro

### 5.2 As três entregas (inalteradas)

1. **Dossiê vivo por empresa** — linha do tempo de tom, promessas com status, red flags ativas; todo insight linka o trecho exato do documento original (citação verificável é requisito, não feature)
2. **Alerta proativo** — só notifica se algo mudou de verdade; e-mail e/ou WhatsApp; disciplina de alerta raro e certeiro
3. **Briefing da carteira** — resumo matinal apenas do que toca os papéis cadastrados

### 5.3 Fora do MVP

Chat conversacional · notícias · empresas fechadas · **debêntures/covenants (fase 2)** · recomendações · cobertura internacional · API/MCP próprio

---

## 6. Arquitetura técnica e stack (expandida com pesquisa jul/2026)

### 6.1 Pipeline

```
[CVM dados abertos: CSVs]──┐
[CVM Download Múltiplo/rad: PDFs]──┼─> INGESTÃO ─> PARSING ─> EXTRAÇÃO LLM ─> BANCO (point-in-time) ─> ANÁLISE LONGITUDINAL ─> DOSSIÊS + ALERTAS
[Sites de RI / YouTube: áudio]──┘   httpx/yt-dlp   Docling/    Claude API      Postgres                 drift tri vs tri
                                    Playwright     PyMuPDF     + Pydantic      Data_Entrega             promessas, red flags
                                                   Whisper
```

### 6.2 Ingestão

| Componente | Ferramenta escolhida | Justificativa |
|---|---|---|
| Download CSV/ZIP CVM | `httpx` + job diário | Endpoint estável, ZIPs anuais + incremental |
| Download de PDFs | Download Múltiplo CVM (oficial) com fallback `rad.cvm.gov.br` | Ver 4.2 |
| Sites de RI | `Playwright` | Renderização JS; só para transcripts/apresentações não protocolados na CVM |
| Áudio de calls | `yt-dlp` | Extrai áudio de YouTube e players embutidos |
| Orquestração | **Cron + scripts na fase solo → Dagster quando houver clientes** | Dagster dá lineage e retry por asset (encaixa no modelo "documento → extração → score"); não vale a complexidade no dia 1 |
| Armazenamento bruto | Object storage barato (Cloudflare R2 / Backblaze B2) | Guardar **sempre** o PDF/áudio original — reprocessamento futuro sem re-download e prova de proveniência |

### 6.3 Parsing de documentos (camada nova, explicitada na v2.0)

Estado da arte em 2026, avaliado para o nosso caso:

- **PyMuPDF4LLM** — primeiro da fila: PDFs da CVM são nativos (texto selecionável), e ele é rápido, leve e roda em CPU. Cobre a maioria do volume
- **Docling (IBM)** — para layout complexo (FRE com tabelas pesadas): produz estrutura semântica (DoclingDocument), é o "enterprise pick" para pipelines de produção e tem licença permissiva
- **marker-pdf** — alternativa; atenção: pesos com licença OpenRAIL-M, livre para startups com <US$ 2M de receita/funding (ok para nós hoje, registrado como dependência de licença)
- Regra prática do pipeline: PyMuPDF4LLM por padrão → roteia para Docling quando a densidade de tabelas/layout dispara heurística

**Importante:** para balanços, o parsing de PDF é quase todo evitado — os números do ITR/DFP vêm em CSV estruturado da própria CVM (achado 4.1). O parsing pesado fica restrito a Fatos Relevantes, FRE textual, apresentações e releases.

### 6.4 Transcrição de calls

- **Padrão: API gpt-4o-transcribe** (US$ 0,006/min) — para ~100 empresas × 4 calls/ano × 1-1,5h ≈ **US$ 150-260/ano**. Barato demais para justificar infra própria no MVP
- **Alternativa local: faster-whisper large-v3** (open source, MIT) se quisermos custo zero marginal e privacidade total — exige GPU
- **Diarização (quem fala o quê):** WhisperX ou pyannote — importante para separar management vs analistas no Q&A (a evasão em Q&A é um dos sinais). Fase 1.5: começar sem diarização, adicionar quando o sinal de Q&A entrar

### 6.5 Extração com LLM

- **Claude API com tool use / structured outputs**, schema validado com **Pydantic** (a biblioteca `instructor` é opcional por cima; o essencial é: schema fixo por tipo de documento, validação dura, retry em falha de schema)
- **Batch API para o retroativo** — o processamento histórico (maior custo one-off) roda em batch com 50% de desconto
- **Dupla passada** mantida: divergência entre passadas → fila de revisão
- **Roteamento de custo** mantido: Haiku para volume, Sonnet/modelo forte para ambíguos
- Guardar sempre trecho-fonte + página para citação verificável
- **Observabilidade: Langfuse** (open source) para rastrear prompts, custos e taxa de erro por tipo de documento — barato de instalar no dia 1, caro de retrofit depois

### 6.6 Banco e análise

- **Postgres** desde o dia 1 (pula a fase DuckDB da v1.0 — a diferença de esforço é mínima e evita migração); DuckDB apenas como ferramenta de análise exploratória local
- Regra de ouro point-in-time mantida: todo registro carrega `Data_Entrega` oficial
- Modelo: `empresa → documento → extração → série temporal de scores → eventos/alertas`
- pgvector só na fase 2 (RAG segue fora do núcleo — decisão da v1.0 mantida)

### 6.7 Apresentação e alertas

- **FastAPI + React** (mantido); UI mínima
- **E-mail:** Resend ou Amazon SES
- **WhatsApp:** API oficial Meta Cloud (ou intermediário tipo Z-API na validação); atenção: template de mensagem aprovado pela Meta para mensagens proativas — resolver na fase de piloto, e-mail primeiro

### 6.8 Custos de operação (ordem de grandeza, revisada)

| Item | Estimativa |
|---|---|
| LLM — fluxo corrente (~100 empresas, ~15-25 docs/ano, dupla passada, roteado) | dezenas a poucas centenas de US$/mês |
| LLM — retroativo one-off (Batch API) | algumas centenas a ~2 mil US$ |
| Transcrição (API) | ~US$ 200/ano |
| Infra (VPS + Postgres + object storage) | < US$ 100/mês até dezenas de clientes |
| APIs de mercado (brapi ou similar) | centenas de R$/mês |

O custo de operação é irrelevante perto do preço (R$ 3-8 mil/mês por gestora). O gargalo é tempo de engenharia, não dinheiro.

---

## 7. Framework de Qualidade, Confiabilidade e Confiança (novo na v3.0)

O produto vende **julgamento assistido por máquina** para um cliente cético por profissão. A camada de qualidade não é acessório — é o produto. Oito componentes:

### 7.1 Golden dataset e evals (o alicerce)

Antes de escalar para 100 empresas, construir um **conjunto de referência anotado à mão**: ~30-50 documentos (calls, FRs, FREs) com extrações "corretas" feitas manualmente — promessas reais, red flags reais, scores de tom atribuídos por humano com a rubrica.

- Todo prompt novo, modelo novo ou mudança de schema roda contra o golden dataset **antes** de ir pra produção (teste de regressão de LLM)
- Métricas: precisão/recall na extração de promessas, concordância do score de tom com a anotação humana, taxa de citação correta (o trecho citado realmente sustenta o insight?)
- Ferramenta: o próprio Langfuse suporta datasets e evals; alternativa dedicada: promptfoo para regressão de prompts
- **Regra: sem eval passando, nada muda em produção.** É o que impede o produto de degradar silenciosamente

### 7.2 Metodologia do score de tom (rubrica ancorada, não "sentimento")

"Sentimento 0-100" genérico é irreprodutível. Em vez disso:

- **Dimensões separadas e definidas:** (a) confiança/assertividade, (b) hedging (densidade de qualificadores: "esperamos", "se as condições permitirem"), (c) evasão em Q&A (pergunta respondida vs desviada), (d) especificidade numérica (management confiante dá números; management em apuro dá adjetivos)
- **Rubrica com âncoras:** cada nível da escala tem exemplos reais de trechos que o definem (few-shot fixo no prompt) — o mesmo trecho deve receber o mesmo score hoje e daqui a 6 meses
- **Self-consistency:** a dupla passada (v1.0) vira também medida de estabilidade do score — divergência alta entre passadas = score marcado como incerto
- O score absoluto importa pouco; **o produto reporta o delta intra-empresa**, e o delta só é confiável se a régua for estável

### 7.3 Drift vs ruído (estatística mínima obrigatória)

Um alerta de "tom piorou" só é honesto se distinguir mudança de variância natural:

- **Baseline por empresa:** distribuição histórica dos scores da própria empresa (por isso o retroativo de 3-4 anos importa) — alerta só quando o movimento excede a variância histórica dela, não um threshold global
- **Sazonalidade:** call de 4T/anual tem tom estruturalmente diferente de call de trimestre — comparar preferencialmente com o mesmo tipo de evento
- **Troca de porta-voz:** CEO/CFO novo = baseline novo. Score rastreado **por speaker** (a diarização da seção 6.4 deixa de ser opcional e vira requisito do sinal de tom); troca de executivo é evento registrado que reinicia a régua — e é, ela própria, uma red flag reportável
- Persistência: drift confirmado em 2 observações vale mais que 1 pico — o alerta "piorou pela 2ª call seguida" já embute isso; formalizar como regra

### 7.4 Versionamento de modelo e política de reprocessamento (sutil e crítico)

O mesmo problema da fonte degradada (decisão 16) existe na camada do modelo: **trocar de LLM ou de prompt muda a régua e quebra a série temporal**.

- Todo score carrega `versao_pipeline` (modelo + prompt + rubrica)
- Modelo fixado (pinned) em produção; upgrades são deliberados, nunca automáticos
- **Ao mudar de versão: reprocessar o histórico da empresa inteiro** com a versão nova, para a série continuar comparável — o custo de reprocessamento (Batch API) é o preço da integridade longitudinal
- Nunca misturar versões dentro da mesma série sem evento registrado

### 7.5 Viés de look-ahead na demo retroativa (credibilidade perante quant)

Problema real: o LLM **já sabe** que a Light entrou em RJ e que a Americanas fraudou — está no treinamento. Uma demo "o agente teria visto" feita ingenuamente é contaminada, e qualquer gestora sofisticada vai apontar isso.

Mitigações (usar ambas):
1. **Mascarar a entidade:** rodar a extração da demo com nome da empresa, executivos e marcas anonimizados nos documentos — o modelo avalia o texto, não a memória do desfecho
2. **Validar a rubrica em empresas-controle:** rodar o mesmo pipeline em empresas do mesmo setor/período que NÃO tiveram evento — se o sinal só "dispara" em quem quebrou, é sinal; se dispara em todo mundo, é ruído
3. Comunicar a metodologia na própria demo — a honestidade metodológica É argumento de venda para esse público

### 7.6 Human-in-the-loop no piloto

Durante toda a fase de piloto, **nenhum alerta sai sem revisão humana** (founder revisa, aprova ou mata cada alerta antes do envio):
- Custo baixo (alertas são raros por desenho), ganho alto: zero alerta vergonhoso chegando ao cliente na fase de construção de confiança
- Cada decisão de aprovar/matar vira dado de calibração do threshold
- Critério de remoção do humano do loop: X semanas consecutivas com taxa de aprovação > 90%

### 7.7 Monitoramento operacional — e o silêncio como sinal

- **Calendário de expectativa por empresa:** o pipeline sabe o que deveria chegar e quando (ITR até 45 dias após o fecho do tri, FRE anual, call ~D+1 do release). Documento esperado que não chega = incidente de pipeline **ou** sinal de mercado (atraso de balanço é red flag clássica — a empresa que atrasa ITR merece alerta, não silêncio do sistema)
- Contract tests nas fontes: mudança de schema dos CSVs da CVM, quebra de layout do MZiQ → alarme antes de corromper dados
- Dead letter queue: documento que falha extração 2x vai para fila humana, nunca é descartado silenciosamente
- Dashboards mínimos: documentos/dia por fonte, taxa de falha de extração, latência protocolo→dossiê, custo LLM/dia

### 7.8 Segurança e confidencialidade (a carteira do cliente é segredo comercial)

A gestora vai cadastrar **as posições dela** no produto — informação sensivelmente estratégica. Sem resposta pronta para "onde meus dados ficam?", não há venda:

- Carteiras cifradas em repouso, segregação lógica por cliente (row-level security no Postgres), acesso auditado
- **Compromisso contratual: dados de carteira nunca alimentam modelo, nunca são agregados entre clientes, nunca aparecem em log de LLM** (os prompts de análise usam documentos públicos; a carteira só filtra o que é entregue)
- LGPD: dados pessoais mínimos (usuários de e-mail); DPA simples no contrato
- Backups diários com teste de restauração; segredo de API em vault, não em código
- SOC 2 não é requisito no MVP, mas as práticas acima escritas num one-pager de segurança respondem 90% da due diligence de uma gestora pequena/média

---

## 8. Go-to-market

*(Mantido da v1.0, com dois ajustes.)*

- ICP, precificação (R$ 3-8 mil/mês por gestora, tier por nº de empresas) e canais inalterados — pitch agora é equity-first com covenants no roadmap
- **Ajuste no piloto:** 60 dias com preço simbólico (R$ 500-1.000/mês) em vez de 90 dias grátis — filtra curiosos e testa disposição real a pagar
- Sequência de fases mantida, com a demo retroativa (caso Light, que era listada: o drift de linguagem sobre refinanciamento apareceu nas calls antes da RJ) como Fase 0 e **critério de avanço explícito: se o sinal de tom não aparecer claro em 2-3 casos históricos reconstruídos, a tese central enfraquece e o produto é repensado antes do código pesado**

---

## 9. Riscos e mitigações (revisado)

| Risco | Gravidade | Mitigação |
|---|---|---|
| Sinal de tom em português não validado (risco novo, explicitado) | **Alta** | Demo retroativa como gate: 2-3 casos históricos antes do motor completo |
| Viés de look-ahead contamina a demo retroativa (v3.0) | **Alta** | Mascaramento de entidades + empresas-controle sem evento + metodologia comunicada (seção 7.5) |
| Troca de modelo/prompt quebra a série longitudinal (v3.0) | Alta | `versao_pipeline` em todo score; modelo pinned; reprocessamento completo do histórico a cada upgrade (seção 7.4) |
| Vazamento/uso indevido da carteira do cliente destrói a empresa (v3.0) | Alta | Cifragem, segregação por cliente, compromisso contratual de não-agregação, one-pager de segurança (seção 7.8) |
| Download em lote dos PDFs falhar (rad) | Alta | Cadastro no Download Múltiplo oficial da CVM na semana 1 (caminho B); teste do rad na semana 1 |
| Alertas sem materialidade (spam) | Alta | Threshold conservador; métrica-norte = taxa de alerta acionável |
| Alucinação/erro de extração | Alta | Citação verificável obrigatória; dupla passada; fila de revisão; Langfuse + auditoria amostral |
| Economatica constrói por cima | Alta | Velocidade; Whisper das calls; extração profunda de FRE |
| Áudio histórico de calls indisponível | Média | Retroativo documental garantido; calls best-effort, comunicado com honestidade |
| Disposição a pagar em equity (indústria espremida por juros) | Média | Demo com caso que custou dinheiro; piloto pago simbólico testa cedo |
| Enquadramento regulatório (Res. CVM 20/2021) | Média | Produto não recomenda; parecer jurídico antes do comercial |
| TAM limitado | Média | Assumido: nicho lucrativo; expansão via crédito (fase 2), LatAm, RI corporativo |
| Licença marker-pdf (OpenRAIL-M <US$2M) | Baixa | Docling/PyMuPDF como padrão; marker apenas se necessário |
| Fontes públicas mudarem formato | Baixa | Ingestão isolada; monitoramento de quebra de parser |

---

## 10. Visão de evolução (pós-MVP, reordenada)

1. **Lente Crédito** — covenants de debêntures de emissores listados (promovida a fase 2 nº 1; era pilar do MVP na v1.0)
2. Small caps
3. Camada Copom/macro (API Dados de Mercado / BCB)
4. Reguladores setoriais
5. RI corporativo como segundo mercado
6. MCP próprio (expor dossiês como conector)
7. Emissores fechados via agentes fiduciários
8. Sinal quant licenciável

---

## 11. Decisões registradas (log do raciocínio)

1-7. *(Mantidas da v1.0: pivô estratégia→produto; busca/resumo descartado; RAG fora do núcleo; sem recomendação; validação CVM; ambição calibrada.)*

8. **(v2.0) MVP equity-only.** Crédito rebaixado a fase 2: dado não uniforme (escrituras heterogêneas, emissores fechados), tolerância a erro incompatível com MVP, e o diferencial longitudinal é 100% testável em equity. Crédito vira roadmap e argumento de expansão dentro da mesma gestora.
9. **(v2.0) Zero entrada manual de dados.** Pipeline 100% automatizado: CSVs de dados abertos CVM + Download Múltiplo oficial (cadastro grátis) + yt-dlp/Playwright para calls + API de mercado (brapi). Trabalho manual restrito ao cadastro one-off do universo e à auditoria amostral.
10. **(v2.0) Balanços via CSV estruturado da CVM**, não parsing de PDF — reduz drasticamente o risco de extração na camada de números.
11. **(v2.0) Transcrição via API** (custo ~US$ 200/ano tornou infra própria injustificável no MVP); faster-whisper local como plano B.
12. **(v2.0) Stack registrada:** httpx + Playwright + yt-dlp (ingestão) · PyMuPDF4LLM/Docling (parsing) · Claude API + Pydantic + Batch (extração) · Postgres (banco) · FastAPI + React (app) · Resend/SES + WhatsApp Cloud API (alertas) · Langfuse (observabilidade) · cron→Dagster (orquestração).
13. **(v2.0) Gate de validação do sinal:** a demo retroativa não é só material de venda — é o teste de que tone drift funciona em português. Sem sinal claro em casos históricos, não se constrói o motor.
14. **(v2.0) Piloto pago simbólico** (60 dias, R$ 500-1k/mês) em vez de 90 dias grátis.
15. **(v2.1) Cascata de aquisição de calls:** transcrição oficial PT (MZiQ/RI/IPE) → áudio (YouTube/RI/podcast) + transcrição própria → Quartr API → "sem cobertura". A MZ concentra transcrições prontas de grande parte do universo via API padronizada; o custo de Whisper cai ainda mais e vira fallback, não regra. ADRs adicionam sinal novo (divergência PT vs EN).
16. **(v2.2) Transcrição própria como fonte padrão do tom.** Auditoria amostral achou erros reais nas transcrições oficiais (trimestre errado em capa, frases quebradas) e risco de higienização de hesitações — que são parte do sinal. Decisão: score de tom sempre da nossa transcrição de áudio (fonte uniforme, custo trivial); transcrições prontas ficam para extração factual (promessas/guidance) e fallback com flag de fonte degradada. Troca de fonte é evento registrado, nunca silenciosa.
17. **(v3.0) Qualidade elevada a subsistema de primeira classe.** Oito componentes formalizados (seção 7): golden dataset + evals como gate de produção; score por rubrica ancorada em 4 dimensões (não "sentimento"); drift medido contra a variância histórica da própria empresa, por speaker (diarização vira requisito, não opcional); versionamento de pipeline com reprocessamento total a cada upgrade de modelo; demo retroativa com mascaramento de entidades e empresas-controle (anti look-ahead); human-in-the-loop em 100% dos alertas do piloto; calendário de expectativa que trata atraso de balanço como red flag; segurança da carteira como pré-condição de venda.
18. **(v4.0) Especificação fechada para desenvolvimento.** Parte II adicionada: código CVM como identificador canônico (com aliases e eventos societários); modelo de dados completo com versionamento e point-in-time de reapresentações; taxonomias fechadas de red flags (12) e alertas (6) com condições e cooldowns; schemas Pydantic por documento com enums fechados e regra "LLM nunca faz trabalho que código faz melhor" (diff de FRE é determinístico, LLM só classifica); 12 armadilhas do dado CVM documentadas (latin-1, ESCALA_MOEDA, ORDEM_EXERC, 4T derivado, consolidado vs individual, calls bilíngues...); ordem de construção em 12 etapas com a demo retroativa como primeiro cliente do pipeline; DoD do MVP com 8 critérios.

---

# PARTE II — ESPECIFICAÇÃO DE IMPLEMENTAÇÃO (v4.0)

*Objetivo desta parte: permitir começar a codar sem voltar atrás. Tudo aqui é decisão tomada, salvo onde marcado como [ABERTO].*

---

## 12. Identidade e modelo de dados

### 12.1 Identificador canônico

- **Chave canônica de empresa = `Codigo_CVM`** (não ticker, não CNPJ). Ticker muda, tem múltiplas classes (PETR3/PETR4 = mesma empresa) e units; CNPJ sobrevive a quase tudo mas o dado CVM é indexado por código CVM
- Tabela de aliases mapeia: código CVM ↔ CNPJ ↔ tickers ativos ↔ nome de pregão ↔ razões sociais históricas
- **Eventos societários são dados de primeira classe:** fusão, incorporação, cisão, mudança de razão social, IPO (entrada no universo), fechamento de capital (saída). Sem essa tabela, a série longitudinal quebra silenciosamente quando uma empresa muda de nome

### 12.2 Esquema do banco (Postgres, migrado com Alembic)

```
companies            (id, codigo_cvm UNIQUE, cnpj, nome_pregao, setor, situacao, ri_url, ri_platform, youtube_channel)
company_aliases      (company_id, tipo [ticker|razao_social|cnpj_antigo], valor, vigente_de, vigente_ate)
corporate_events     (company_id, tipo, data, descricao, fonte_document_id)

documents            (id, company_id, protocolo_enet UNIQUE, protocolo_cvm NULL, categoria, tipo, especie, assunto,
                      data_referencia, data_entrega TIMESTAMPTZ, versao INT, link_download,
                      raw_path, sha256, status [descoberto|baixado|parseado|extraido|falha], substituido_por_id NULL)
document_texts       (document_id, parser, parser_versao, texto, paginas JSONB)

financials           (company_id, doc_type [ITR|DFP], dt_refer, dt_entrega, versao, consolidado BOOL,
                      cd_conta, ds_conta, vl_conta NUMERIC, escala_aplicada BOOL, moeda)
financials_derived   (company_id, periodo, metrica [ebitda|div_liquida|receita|...], valor, metodo, versao_pipeline)

media_assets         (company_id, event_date, tipo [call_audio|call_video|webcast], fonte [youtube|ri|podcast|quartr],
                      url_origem, raw_path, duracao_seg, idioma)
transcripts          (media_asset_id NULL, document_id NULL, origem [propria|mz|ri|ipe], modelo_transcricao,
                      texto, segments JSONB, diarizado BOOL, fonte_degradada BOOL)

extractions          (id, document_id|transcript_id, schema_type, schema_versao, versao_pipeline,
                      passada INT, payload JSONB, divergencia BOOL, revisado_por NULL)
tone_scores          (company_id, event_id, speaker, event_type [tri|anual|extraordinaria],
                      dim_confianca, dim_hedging, dim_evasao, dim_especificidade,
                      incerto BOOL, fonte_degradada BOOL, versao_pipeline, data_evento, data_entrega)
promises             (id, company_id, texto_original, metrica, prazo_declarado, doc_origem_id, trecho, pagina)
promise_status       (promise_id, periodo, status [cumprida|pendente|abandonada_silenciosamente|revisada],
                      evidencia_doc_id NULL, versao_pipeline)
red_flags            (id, company_id, tipo [taxonomia 13.1], severidade, doc_origem_id, trecho, pagina,
                      ativa BOOL, data_abertura, data_resolucao NULL)

alerts               (id, company_id, tipo [taxonomia 13.2], severidade, titulo, corpo, evidencias JSONB,
                      status [pendente_revisao|aprovado|enviado|morto], criado_em, revisado_por, feedback [util|inutil|null])
expected_documents   (company_id, tipo_esperado, prazo_limite, recebido_document_id NULL, status [aguardando|recebido|atrasado])

orgs                 (id, nome, plano, seats)
users                (id, org_id, email, role)
portfolios           (id, org_id, nome)
portfolio_positions  (portfolio_id, company_id, lente [equity], adicionado_em)   -- cifrado em repouso
audit_log            (quem, o_que, quando, detalhe JSONB)
pipeline_runs        (job, iniciado, terminado, status, docs_processados, erros JSONB, custo_llm)
```

Regras transversais: todo timestamp em UTC (exibição em America/Sao_Paulo); `data_entrega` da CVM é a verdade point-in-time; `versao_pipeline` em toda linha derivada por LLM; nada é deletado — status e histórico sempre.

### 12.3 Point-in-time com reapresentações (regra fina)

Documentos CVM têm campo `Versao` — empresas **reapresentam** ITRs e FREs. Regras:

1. Cada versão é uma linha nova em `documents`; a anterior recebe `substituido_por_id` (nunca sobrescrever)
2. "O que era conhecível na data D" = a versão com maior `Versao` cujo `Data_Entrega ≤ D`
3. **Reapresentação de demonstração financeira é, ela própria, uma red flag** (`REAPRESENTACAO`) quando altera valores materialmente — o caso Americanas começou como reapresentação
4. Backtests e a demo retroativa usam sempre a regra 2 — nunca a versão mais recente

---

## 13. Taxonomias fechadas (enums do sistema)

### 13.1 Red flags (v1 — lista fechada, extensível por migração)

| Código | Descrição | Detecção |
|---|---|---|
| `TROCA_AUDITOR` | Mudança de auditor independente | Fato Relevante/Comunicado + FRE |
| `RESSALVA_AUDITOR` | Parecer com ressalva, ênfase ou abstenção | Relatório do auditor no ITR/DFP (PDF) |
| `SAIDA_EXECUTIVO` | Saída de CEO/CFO/DRI fora de ciclo | Fato Relevante + atas |
| `ATRASO_BALANCO` | ITR/DFP além do prazo regulamentar | `expected_documents` |
| `REAPRESENTACAO` | Reapresentação material de demonstração | `documents.versao > 1` + diff de valores |
| `GUIDANCE_RETIRADO` | Guidance formalmente retirado ou suspenso | Fato Relevante + call |
| `PROMESSA_ABANDONADA` | Meta citada ≥3 períodos que some ≥2 períodos | Rastreador de promessas |
| `EVASAO_QA_RECORRENTE` | Padrão de perguntas desviadas sobre o mesmo tema em ≥2 calls | dim_evasao por tema |
| `LINGUAGEM_ALAVANCAGEM` | Mudança de enquadramento sobre dívida/refinanciamento | Extração de call/release |
| `MUDANCA_FATOR_RISCO` | Fator de risco novo ou materialmente alterado no FRE | Diff FRE ano vs ano |
| `PARTES_RELACIONADAS` | Crescimento atípico de transações com partes relacionadas | FRE + notas explicativas |
| `MUDANCA_POLITICA_CONTABIL` | Alteração de política/estimativa contábil relevante | Notas do ITR/DFP |

### 13.2 Alertas (tipo → condição → severidade → cooldown)

| Tipo | Condição de disparo | Severidade | Cooldown |
|---|---|---|---|
| `TOM_DRIFT` | Piora além de 1,5σ do baseline da empresa **e** confirmada em 2 eventos consecutivos do mesmo speaker | alta | 1 por tri/empresa/dimensão |
| `PROMESSA_ABANDONADA` | Regra 13.1 | alta | 1 por promessa |
| `DIVERGENCIA_CALL_FILING` | Afirmação na call contradiz número/texto do filing do mesmo período | alta | por ocorrência |
| `RED_FLAG_NOVA` | Abertura de qualquer red flag 13.1 | média-alta | por flag |
| `FATO_RELEVANTE_MATERIAL` | FR classificado como material pela extração (M&A, RJ, guidance, investigação) | conforme tipo | por documento |
| `ATRASO_DOCUMENTO` | `expected_documents.status = atrasado` | média | 1 por documento |

Regras globais: máximo de N alertas/dia por org [ABERTO: calibrar no piloto, sugestão N=5]; todo alerta carrega ≥1 evidência com trecho + link + página; no piloto, 100% passa por `pendente_revisao` (seção 7.6).

### 13.3 Status de promessa

`cumprida` (evidência positiva) · `pendente` (dentro do prazo, ainda citada) · `abandonada_silenciosamente` (regra 13.1) · `revisada` (empresa alterou a meta explicitamente — não é abandono, é evento próprio).

---

## 14. Schemas de extração por tipo de documento (contratos Pydantic)

Um schema por tipo; campos comparáveis entre períodos; todo item extraído carrega `trecho_fonte` + `pagina` (ou `timestamp` em áudio). Estrutura resumida:

```python
class ExtracaoCall(BaseModel):
    participantes: list[Participante]          # nome, cargo, empresa
    guidances: list[Guidance]                  # metrica, valor/faixa, prazo, trecho, timestamp
    qa: list[ParQA]                            # pergunta, tema, resposta_tipo: direta|parcial|evasiva, trecho
    tom_por_speaker: list[TomSpeaker]          # 4 dimensões da rubrica 7.2, ancoradas
    mencoes_alavancagem: list[Trecho]
    red_flags_candidatas: list[RedFlagCandidata]

class ExtracaoFatoRelevante(BaseModel):
    tipo_evento: TipoEventoEnum                # taxonomia fechada: M&A, guidance, RJ, executivo, auditor, investigacao, outro
    resumo: str
    materialidade: Materialidade               # alta|media|baixa + justificativa
    entidades: list[str]
    trecho_chave: Trecho

class ExtracaoFRE_Riscos(BaseModel):
    fatores: list[FatorRisco]                  # titulo, hash_do_texto, secao
    # diff vs versão anterior é calculado FORA do LLM (por hash/similaridade), LLM só classifica a mudança

class ExtracaoRelease(BaseModel):
    guidances: list[Guidance]
    tom_management: TomSpeaker                 # texto escrito também tem tom
    destaques_numericos: list[Metrica]
```

Regras: enums fechados (LLM não inventa categoria); `Optional` explícito em tudo que pode faltar; validação Pydantic estrita; falha de validação → retry 1x → dead letter queue. O diff do FRE é determinístico (hash/embedding), o LLM apenas **classifica** mudanças já detectadas — LLM nunca faz trabalho que código faz melhor.

---

## 15. Armadilhas conhecidas do dado CVM (ler ANTES de codar a ingestão)

Cada item abaixo é um bug de dias se descoberto tarde:

1. **Encoding:** os CSVs da CVM são **ISO-8859-1 (latin-1), separador `;`** — não UTF-8. Fixar no reader
2. **Escala de moeda:** ITR/DFP têm coluna `ESCALA_MOEDA` (`MIL` vs `UNIDADE`). Ignorar = números errados por 1.000x. Normalizar para unidade na carga e marcar `escala_aplicada`
3. **`ORDEM_EXERC`:** cada linha de demonstração vem em par (`ÚLTIMO` = período corrente, `PENÚLTIMO` = comparativo). Filtrar `ÚLTIMO` na carga; o comparativo é derivável
4. **Consolidado vs individual:** os arquivos vêm em dupla (`_con` e `_ind`). **Padrão do produto: consolidado**; individual guardado mas não usado nos sinais
5. **4T não existe como ITR:** o 4º trimestre é derivado: `4T = DFP (anual) − soma(1T..3T)`. Implementar como `financials_derived` com `metodo='derivado_4t'`
6. **Plano de contas:** `CD_CONTA` é hierárquico (ex: `3.01` receita) mas contas abaixo do nível 2 variam entre empresas. Métricas derivadas (EBITDA, dívida líquida) precisam de mapeamento por empresa com fallback padrão — e EBITDA "da empresa" (release) ≠ EBITDA calculado; guardar ambos com origem
7. **Reapresentações:** seção 12.3 — nunca sobrescrever, sempre versionar
8. **`Data_Entrega` NÃO tem hora no IPE** *(corrigido em 2026-07-07 com dado real)*: o dicionário oficial da CVM define o campo como `date` e os 24 arquivos anuais confirmam. Armazenar TIMESTAMPTZ à meia-noite America/Sao_Paulo, precisão diária documentada; backtests comparam por dia. Se surgir fonte com hora (ex.: página do rad, Etapa 3), enriquecer sem migração — a intenção original (um FR das 18h não era conhecível no pregão daquele dia) passa a valer onde houver hora
9. **Categorias do IPE:** filtrar por `Categoria`/`Tipo` (Fato Relevante, Comunicado ao Mercado, Aviso aos Acionistas...) — o IPE tem dezenas de categorias irrelevantes (editais, procurações); a lista de categorias relevantes é config, não hardcode
10. **Calls bilíngues:** muitas empresas fazem call com tradução simultânea em canal duplo — garantir que o áudio transcrito é o **canal original em PT** (transcrever tradução simultânea destrói o sinal de tom)
11. **Idempotência** *(corrigido em 2026-07-07 com dado real)*: `Protocolo_Entrega` **NÃO é único** — colide entre documentos distintos (centenas de casos/ano em 2015-2025; provado com dois PDFs diferentes sob o mesmo protocolo) e não existe antes de 2015 (100% vazio em 2003-2014). A chave natural de documento é o **`numProtocolo` do `Link_Download`** (`protocolo_enet`): presente em 100% das linhas desde 2003, zero colisões nas 737k linhas dos 24 anos. Reprocessar um ZIP nunca duplica linhas — o conflito é por `protocolo_enet`; o protocolo oficial fica guardado como metadado
12. **Trimestre fiscal ≠ calendário** para um punhado de empresas — usar `DT_REFER`/`DT_FIM_EXERC`, nunca assumir mar/jun/set/dez

---

## 16. Especificação das entregas (o que o usuário vê)

### 16.1 Dossiê (uma página por empresa)

Seções, nesta ordem: (1) cabeçalho com situação e última atualização; (2) **linha do tempo de tom** — gráfico das 4 dimensões por evento, marcadores de troca de speaker e de fonte; (3) **promessas** — tabela com status, período de origem, evidência linkada; (4) **red flags ativas** — com data de abertura e evidência; (5) linha do tempo de documentos (filtrável); (6) rodapé fixo: *"Este material é analítico e não constitui recomendação de investimento"* [validar texto no parecer jurídico]. Todo insight clicável → abre o trecho no documento original.

### 16.2 Alerta (e-mail; WhatsApp fase piloto+)

Formato fixo: título de uma linha (o quê + direção) → 2-3 frases de contexto longitudinal ("...pela 2ª call consecutiva; baseline de 8 trimestres") → evidência com citação curta e link → botões `útil` / `não útil` (alimenta `alerts.feedback`, a métrica-norte).

### 16.3 Briefing matinal

Enviado só em dia com evento na carteira, até 7h30 BRT: lista por empresa, 1-2 linhas por evento, link pro dossiê. Zero evento = zero e-mail (silêncio é feature).

---

## 17. Ordem de construção do código (12 etapas, cada uma entregável e testável)

| # | Etapa | Entrega verificável | Depende de |
|---|---|---|---|
| 0 | Fundação | Repo, `uv`, ruff+mypy, pytest, docker-compose (Postgres), Alembic, CI GitHub Actions, `.env` | — |
| 1 | Cadastro do universo | `companies` + aliases carregados (IBrX-100), script de carga do cadastro CVM | 0 |
| 2 | Ingestão metadados IPE | ZIPs anuais + incremental diário → `documents`; idempotente; testes com fixtures reais | 1 |
| 3 | Download de PDFs | Download Múltiplo/rad → object storage + `sha256`; retry/backoff; DLQ | 2 |
| 4 | Financials estruturados | CSVs ITR/DFP → `financials` com todas as regras da seção 15 (escala, ordem, consolidado, 4T derivado) | 1 |
| 5 | Parsing | PyMuPDF4LLM → `document_texts`; roteamento p/ Docling por heurística | 3 |
| 6 | Extração v0 | 1 schema só (Fato Relevante) end-to-end: Claude + Pydantic + dupla passada + Langfuse + mini golden (5 docs) | 5 |
| 7 | Áudio + transcrição | yt-dlp → storage → transcrição API → `transcripts` (com diarização) para 5 empresas-teste | 1 |
| 8 | Score de tom v0 | Rubrica ancorada + `ExtracaoCall` + `tone_scores`; diff vs transcrição MZ (tarefa 5b) | 6,7 |
| 9 | Sinais longitudinais | Baseline por empresa/speaker, drift 1,5σ, rastreador de promessas, diff FRE | 8,4 |
| 10 | Alertas + revisão | Motor de regras 13.2 → fila `pendente_revisao` → painel admin mínimo → envio e-mail | 9 |
| 11 | App dossiê + briefing | FastAPI + React: dossiê 16.1, cadastro de carteira, briefing 16.3 | 10 |

**A demo retroativa (Fase 0 do GTM) usa as etapas 0-8 aplicadas aos casos históricos — ela é o primeiro cliente do pipeline**, não um trabalho separado. Histórico completo das 100 empresas (Batch API) só roda após a etapa 9 estar estável.

## 18. Convenções de engenharia

- Python 3.12+, gerenciado com `uv`; ruff (lint+format) + mypy estrito; pytest com fixtures de documentos reais anonimizados
- Monorepo: `ingestion/ · parsing/ · extraction/ · signals/ · alerts/ · api/ · web/ · evals/ · infra/` com pacote `core/` (modelos SQLAlchemy + Pydantic compartilhados)
- Migrações só via Alembic; nunca DDL manual
- Config por env (pydantic-settings); segredos fora do repo desde o commit 1
- Todo job de pipeline: idempotente, com `pipeline_runs` registrado, retry com backoff, e DLQ — sem exceção
- Deploy MVP: 1 VPS (Docker Compose: app + Postgres + worker) [ABERTO: provedor — considerar região São Paulo/sa-east-1 pela narrativa de dados no Brasil, embora LGPD não exija]; backups diários testados
- Commits convencionais; CI roda lint + testes + evals do golden dataset (seção 7.1) — **eval falhou, merge bloqueado**

## 19. Definition of Done do MVP + decisões em aberto

**DoD (checklist de lançamento do piloto):**
- [ ] 100 empresas com dossiê gerado e histórico documental 3-4 anos
- [ ] Golden dataset ≥30 docs; evals no CI; concordância tom humano×máquina medida e reportada
- [ ] Demo retroativa com mascaramento + controles apresentada a ≥3 gestoras
- [ ] Cascata de calls medida: % universo com transcrição própria / degradada / sem cobertura
- [ ] Alertas passando 100% por revisão humana; taxa de aprovação instrumentada
- [ ] One-pager de segurança escrito; carteiras cifradas; RLS ativo
- [ ] Parecer jurídico (Res. CVM 20/2021) recebido
- [ ] Runbook de incidentes (fonte quebrou, extração degradou, alerta errado enviado)

**[ABERTO] — decisões que não bloqueiam o início do código:** nome/marca · provedor de VPS/cloud · fornecedor WhatsApp (e-mail primeiro) · N do rate limit de alertas/dia · contratar Quartr API ou só scraping próprio (decidir após medir a cascata na semana 1) · texto final do disclaimer jurídico.

---

## Apêndice A — Tarefas da Semana 1 (bloqueadores técnicos)

1. Solicitar cadastro no **Download Múltiplo da CVM** (Suporte Externo — grátis)
2. Testar download em lote de PDFs via `Link_Download` (rad.cvm.gov.br): 50 documentos, medir estabilidade e rate limit
3. Baixar e explorar os CSVs estruturados de ITR/DFP de 5 empresas — confirmar que os números batem com os releases
4. Localizar áudio de calls de 10 empresas do IBrX-100 (YouTube/RI/podcast) para 2023-2025 — medir taxa de disponibilidade retroativa real da cascata completa
5. Transcrever 2 calls (API) e rodar extração de teste com schema Pydantic — primeiro protótipo do score de tom
5b. **Diff de qualidade (v2.2):** comparar nossa transcrição das mesmas 2 calls contra a transcrição oficial MZ — medir divergência (palavras, hesitações removidas, erros) para calibrar o quanto a fonte degradada distorce o score
6. Escolher os 2-3 casos históricos da demo retroativa (Light + 1-2 outros) e listar os documentos point-in-time necessários — **já com o desenho anti look-ahead (7.5): entidades mascaradas + 2 empresas-controle do mesmo setor/período**
7. Começar o golden dataset (7.1): anotar à mão 5 documentos (1 call, 2 FRs, 1 trecho de FRE, 1 release) e rascunhar a rubrica de tom com âncoras (7.2) — a rubrica nasce junto com o primeiro protótipo, não depois
