"""Configuração da aplicação via ambiente (§18: pydantic-settings, segredos fora do repo)."""

from datetime import date
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_RAIZ = Path(__file__).resolve().parent.parent

# Categorias do IPE que o produto acompanha (§15.9: config, não hardcode).
# Grafias exatas dos CSVs oficiais (55 categorias existem em 2026; estas 8 cobrem
# as fontes das red flags §13.1 e os releases/apresentações). Decisão 2026-07-07.
# As 8 demonstrações publicadas nos ZIPs de ITR/DFP. Decisão do Beny (2026-07-07,
# "não perder info"): TODAS entram na carga, consolidado + individual. Config, não
# hardcode — recortar depois é trivial; recuperar o que não se guardou, não.
DEMONSTRACOES_PADRAO: tuple[str, ...] = (
    "BPA",  # balanço patrimonial ativo
    "BPP",  # balanço patrimonial passivo
    "DRE",  # demonstração do resultado
    "DFC_MD",  # fluxo de caixa, método direto
    "DFC_MI",  # fluxo de caixa, método indireto
    "DMPL",  # mutações do patrimônio líquido
    "DRA",  # resultado abrangente
    "DVA",  # valor adicionado
)

CATEGORIAS_IPE_PADRAO: tuple[str, ...] = (
    "Fato Relevante",
    "Comunicado ao Mercado",
    "Aviso aos Acionistas",
    "Assembleia",
    "Reunião da Administração",
    "Dados Econômico-Financeiros",
    "Comunicação sobre Transação entre Partes Relacionadas",
    "Informações de Companhias em Recuperação Judicial ou Extrajudicial",
)


class Settings(BaseSettings):
    """Variáveis de ambiente da aplicação. Todo campo novo entra também no `.env.example`."""

    model_config = SettingsConfigDict(
        env_file=_RAIZ / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str
    ipe_categorias_relevantes: tuple[str, ...] = CATEGORIAS_IPE_PADRAO
    financials_demonstracoes: tuple[str, ...] = DEMONSTRACOES_PADRAO
    # Arquivos brutos baixados (PDFs). Local por agora (decisão 2026-07-07); a chave
    # relativa gravada em documents.raw_path é a mesma que valerá no bucket no deploy.
    raw_storage_dir: Path = _RAIZ / "data" / "raw"
    # Extração LLM (Etapa 6). Modelo PINADO (§7.4): upgrade é deliberado e passa
    # pelos evals — nunca automático. Decisão do Beny (2026-07-11): claude-sonnet-5.
    anthropic_api_key: str | None = None
    extraction_modelo: str = "claude-sonnet-5"
    # Observabilidade LLM (Langfuse Cloud, §6.5). Sem as chaves o tracing é no-op —
    # testes e CI nunca tocam a rede; os traces só carregam documento público da CVM.
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    # Áudio de calls (Etapa 7). ffmpeg fora do PATH (instalação winget) — o yt-dlp
    # recebe o diretório quando configurado.
    ffmpeg_dir: Path | None = None
    # Diarização pyannote (modelos gated no HuggingFace — aceitar os termos de
    # segmentation-3.0 e speaker-diarization-3.1). Sem token: diarizado=false,
    # e a passada diarizada posterior convive como versão nova (§7.4).
    huggingface_token: str | None = None
    # Alertas (Etapa 10). Corte do go-live (decisão do Beny, 2026-07-14): só
    # sinal com tempo-de-mundo >= corte vira alerta — o histórico fica para o
    # dossiê (Etapa 11); a flag --desde do job gera janela marcada `historico`.
    alerts_corte: date = date(2026, 7, 14)
    # Quem revisa a fila no piloto (painel local sem auth — §7.6).
    alerts_revisor: str = "beny"
    # Envio (Resend; §6.7). Sem api key o envio é console (dry-run) — testes e
    # CI nunca tocam a rede. Free tier sem domínio verificado: from fixo do
    # Resend e destino restrito ao dono da conta.
    resend_api_key: str | None = None
    alerts_email_from: str = "Binah <onboarding@resend.dev>"
    alerts_email_para: str | None = None
    # Base URL dos botões útil/não útil (§16.2). Sem ela os botões são
    # omitidos — feedback chega na Etapa 11 com o app.
    alerts_feedback_base_url: str | None = None
    # App do dossiê (Etapa 11): base dos links de briefing/feedback. No piloto
    # é o laptop (127.0.0.1) — links de e-mail só abrem nele; parametriza o deploy.
    app_base_url: str = "http://127.0.0.1:8000"
