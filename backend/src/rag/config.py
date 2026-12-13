"""Application settings, read from environment variables (and a local .env in development)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg://rag:rag@127.0.0.1:5432/rag"
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_collection: str = "chunks"

    # Where Parquet copies of sheets and uploaded files live (a volume in compose).
    data_dir: Path = Path("data")
    max_upload_mb: int = Field(default=25, ge=1, le=200)

    # Embeddings (ADR 0007). provider: fastembed | openai_compatible | fake
    embedding_provider: Literal["fastembed", "openai_compatible", "fake"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    embedding_base_url: str | None = None  # e.g. http://localhost:11434/v1 for Ollama
    embedding_api_key: SecretStr | None = None
    model_cache_dir: Path | None = None  # FastEmbed / HF cache; baked into the image

    # Chunking
    chunk_max_tokens: int = Field(default=400, ge=64, le=2000)
    chunk_tokenizer: str = "BAAI/bge-small-en-v1.5"
    sheet_rows_per_chunk: int = Field(default=20, ge=1, le=500)

    # Retrieval (ADR 0011). Candidates per branch, final context size, reranker.
    retrieval_prefetch_k: int = Field(default=30, ge=1, le=200)
    retrieval_top_k: int = Field(default=4, ge=1, le=20)
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    reranker_enabled: bool = True
    # Below this reranker score nothing is "relevant" -> "I don't know". Tuned on the dev set.
    relevance_threshold: float = -4.0

    # Chat / generation provider (ADR 0012). provider: ollama | openai_compatible | fake
    llm_provider: Literal["ollama", "openai_compatible", "fake"] = "ollama"
    llm_model: str = "qwen3.5:4b"
    llm_base_url: str = "http://127.0.0.1:11434"
    llm_api_key: SecretStr | None = None
    llm_timeout_s: float = Field(default=300.0, gt=0)
    llm_max_tokens: int = Field(default=400, ge=16, le=8192)
    llm_num_ctx: int = Field(default=8192, ge=1024)
    # Judge for evals; defaults to the chat model.
    judge_provider: Literal["ollama", "openai_compatible", "fake"] | None = None
    judge_model: str | None = None
    judge_base_url: str | None = None

    # Spreadsheet SQL (ADR 0013)
    sql_row_limit: int = Field(default=200, ge=1, le=10_000)
    sql_timeout_s: float = Field(default=5.0, gt=0, le=60)

    # Guardrails (ADR 0014)
    max_question_chars: int = Field(default=1000, ge=10, le=10_000)
    output_support_threshold: float = Field(default=0.5, ge=0, le=1)

    # API hardening
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    login_rate_limit_per_minute: int = Field(default=10, ge=1)
    chat_rate_limit_per_minute: int = Field(default=20, ge=1)

    jwt_secret: SecretStr = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "rag-assistant"
    jwt_access_token_minutes: int = Field(default=60, ge=1, le=24 * 60)

    demo_user_password: SecretStr | None = None

    log_level: str = "INFO"
    log_json: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()  # required fields come from the environment
