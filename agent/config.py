"""Конфигурация агента: вся идентификация модели, стенда и режима — в env."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # LLM: OpenAI-compatible endpoint (Ollama / LiteLLM — только смена env)
    llm_provider: str = "ollama"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen3.5:4b"
    llm_embed_model: str = "nomic-embed-text"
    llm_timeout_s: float = 120.0
    llm_temperature: float = 0.2
    llm_max_retries: int = 2
    # "none" отключает reasoning у thinking-моделей (в ~14 раз быстрее); "" — не отправлять
    llm_reasoning_effort: str = "none"

    # Стенд mini-shop
    sink_url: str = "http://localhost:9000"
    prometheus_url: str = "http://localhost:9090"
    grafana_url: str = "http://localhost:3000"
    loki_datasource_name: str = "Loki"
    http_timeout_s: float = 15.0

    # Цикл опроса и окно инцидента
    poll_interval_s: float = 15.0
    alerts_page_limit: int = 100
    incident_window_min_s: int = 300
    # сколько секунд копить алерты после первого firing, прежде чем запускать пайплайн
    incident_collect_s: float = 60.0
    # если алерты всё ещё firing спустя это время после вердикта — расследуем заново
    # (новый инцидент может скрываться под непрерывно firing-алертом старого)
    reinvestigate_cooldown_s: float = 300.0

    # Логи
    log_dir: str = "logs"
    log_level: str = "INFO"

    # Веб-интерфейс (демо)
    ui_enabled: bool = True
    ui_port: int = 8080

    # RAG (клетка E2)
    rag_enabled: bool = False
    rag_qdrant_url: str = "http://localhost:6333"
    rag_collection: str = "runbooks"
    rag_top_k: int = 4


@lru_cache
def get_settings() -> Settings:
    return Settings()
