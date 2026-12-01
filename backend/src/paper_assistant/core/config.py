"""Application settings.

Design rules encoded here:

* Settings are parsed from environment variables (``.env`` supported) with no
  prefix, so the variable names match the design document (``PORT``, ``DATA_DIR``,
  ``DEEPSEEK_API_KEY`` ...).
* Secrets are ``SecretStr``; :meth:`Settings.redacted_dump` and ``repr`` never
  expose their value.
* A missing model key never prevents the API process from starting. It only
  disables the corresponding capability, which ``/health/ready`` reports.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
)

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
FULL_TRANSLATION_LIMIT = 300


@dataclass(frozen=True, slots=True)
class AppPaths:
    """Resolved on-disk layout for one application data directory."""

    data_dir: Path

    @property
    def project_root(self) -> Path:
        return self.data_dir / "projects"

    @property
    def app_db(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def checkpoints_db(self) -> Path:
        return self.data_dir / "checkpoints.db"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    def project_dir(self, project_id: str) -> Path:
        """Return the storage root for a project.

        ``project_id`` is validated by the storage layer before it reaches this
        method; this helper only joins paths.
        """
        return self.project_root / project_id

    def ensure(self) -> AppPaths:
        for path in (self.data_dir, self.project_root, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)
        return self


class Settings(BaseSettings):
    """Environment-backed application configuration."""

    model_config = SettingsConfigDict(
        env_file=(".env",),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        validate_default=True,
    )

    # --- runtime -----------------------------------------------------------
    app_env: Literal["development", "test", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    data_dir: Path = Field(default=Path("data"))
    skills_dir: Path = Field(default=Path("skills"))
    log_level: str = "INFO"
    cors_origins: list[str] = Field(default_factory=lambda: list(DEFAULT_CORS_ORIGINS))

    # --- persistence -------------------------------------------------------
    database_url: str | None = None
    checkpoint_database_url: str | None = None
    worker_concurrency: int = Field(default=1, ge=1, le=16)
    worker_lease_seconds: int = Field(default=60, ge=5, le=3600)
    worker_heartbeat_seconds: int = Field(default=20, ge=1, le=1800)

    # --- text model --------------------------------------------------------
    llm_provider: Literal["deepseek", "fake"] = "deepseek"
    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    llm_context_window: int = Field(default=65536, gt=0)
    llm_max_output_tokens: int = Field(default=4096, gt=0)
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_max_calls: int = Field(default=40, gt=0)
    reader_qa_eval_uncapped_requests: bool = False  # Isolated APP_ENV=test worker only.
    translation_max_calls: int = Field(default=FULL_TRANSLATION_LIMIT, gt=0, le=FULL_TRANSLATION_LIMIT)
    llm_max_repairs: int = Field(default=2, ge=0, le=5)
    # Declared capabilities. ``None`` means "probe it"; a model name is not proof.
    llm_supports_json_mode: bool | None = None
    llm_supports_json_schema: bool = False
    llm_supports_tools: bool = False
    llm_supports_vision: bool = False

    # --- embeddings --------------------------------------------------------
    embedding_provider: Literal["sentence_transformers", "fake"] = "sentence_transformers"
    retrieval_cpu_rerank: bool = False
    embedding_model: str = "intfloat/multilingual-e5-small"
    # Pinned to the revision actually downloaded and verified on this machine
    # (384 dimensions). Change it together with EMBEDDING_MODEL and rebuild indexes.
    embedding_revision: str | None = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
    embedding_device: str = "cpu"
    embedding_batch_size: int = Field(default=32, ge=1, le=512)

    # --- limits ------------------------------------------------------------
    max_upload_mb: int = Field(default=50, gt=0, le=4096)
    max_pdf_pages: int = Field(default=300, gt=0, le=5000)
    max_plan_steps: int = Field(default=12, ge=1, le=100)
    max_replans: int = Field(default=2, ge=0, le=10)

    # --- capability switches (enhancements default off) --------------------
    enable_ocr: bool = False
    enable_image_provider: bool = False
    enable_network_search: bool = False
    enable_custom_code_execution: bool = False
    citation_nav_enabled: bool = True
    citation_semantic_locator_enabled: bool = False
    citation_grobid_url: str | None = None

    # --- retention ---------------------------------------------------------
    artifact_retention_days: int = Field(default=0, ge=0)
    event_retention_days: int = Field(default=30, ge=0)
    cache_max_bytes: int = Field(default=2 * 1024**3, ge=0)

    @field_validator("log_level")
    @classmethod
    def _normalise_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in LOG_LEVELS:
            raise ValueError(f"LOG_LEVEL must be one of {LOG_LEVELS}, got {value!r}")
        return level

    @field_validator("host")
    @classmethod
    def _normalise_host(cls, value: str) -> str:
        host = value.strip()
        if not host:
            raise ValueError("HOST must not be empty")
        return host

    @field_validator("deepseek_api_key", "embedding_revision", mode="before")
    @classmethod
    def _blank_strings_become_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _check_heartbeat_vs_lease(self) -> Settings:
        if self.worker_heartbeat_seconds >= self.worker_lease_seconds:
            raise ValueError(
                "WORKER_HEARTBEAT_SECONDS must be smaller than WORKER_LEASE_SECONDS "
                "so a healthy worker never loses its lease"
            )
        if self.llm_max_output_tokens >= self.llm_context_window:
            raise ValueError("LLM_MAX_OUTPUT_TOKENS must be smaller than LLM_CONTEXT_WINDOW")
        return self

    # --- derived helpers ---------------------------------------------------
    @property
    def paths(self) -> AppPaths:
        return AppPaths(data_dir=self.data_dir.expanduser().resolve())

    @property
    def resolved_skills_dir(self) -> Path:
        return self.skills_dir.expanduser().resolve()

    @property
    def llm_configured(self) -> bool:
        key = self.deepseek_api_key
        if key is None:
            return False
        return bool(key.get_secret_value().strip())

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return _sqlite_url(self.paths.app_db)

    @property
    def resolved_checkpoint_database_url(self) -> str:
        if self.checkpoint_database_url:
            return self.checkpoint_database_url
        return _sqlite_url(self.paths.checkpoints_db)

    def capability_flags(self) -> dict[str, bool]:
        """Static capability view derived from configuration only.

        Provider probing (T06) refines this at runtime; configuration alone never
        claims a capability the user did not enable.
        """
        return {
            "llm.text": self.llm_configured or self.llm_provider == "fake",
            "embedding.local": self.embedding_provider == "sentence_transformers",
            "document.pdf": True,
            "graph.workflow": True,
            "ocr": self.enable_ocr,
            "image.generate": self.enable_image_provider,
            "network.search": self.enable_network_search,
            "code.execute": self.enable_custom_code_execution,
        }

    def ensure_directories(self) -> AppPaths:
        return self.paths.ensure()

    def redacted_dump(self) -> dict[str, Any]:
        """Serialise settings for logs: secrets become ``**********``."""
        return self.model_dump(mode="json")


def _sqlite_url(path: Path) -> str:
    return f"sqlite+pysqlite:///{path.as_posix()}"
