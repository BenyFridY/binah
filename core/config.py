"""Configuração da aplicação via ambiente (§18: pydantic-settings, segredos fora do repo)."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_RAIZ = Path(__file__).resolve().parent.parent

# Categorias do IPE que o produto acompanha (§15.9: config, não hardcode).
# Grafias exatas dos CSVs oficiais (55 categorias existem em 2026; estas 8 cobrem
# as fontes das red flags §13.1 e os releases/apresentações). Decisão 2026-07-07.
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
    # Arquivos brutos baixados (PDFs). Local por agora (decisão 2026-07-07); a chave
    # relativa gravada em documents.raw_path é a mesma que valerá no bucket no deploy.
    raw_storage_dir: Path = _RAIZ / "data" / "raw"
