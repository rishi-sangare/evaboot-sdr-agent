"""All settings come from environment variables, so CI and local runs differ only in env."""
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    # The one switch: "mock" (default) talks to mock/server.py, "live" to api.evaboot.com.
    evaboot_mode: str = field(default_factory=lambda: _env("EVABOOT_MODE", "mock"))
    evaboot_api_key: str = field(default_factory=lambda: _env("EVABOOT_API_KEY"))
    mock_port: int = field(default_factory=lambda: int(_env("MOCK_PORT", "18210")))
    poll_interval_s: float = field(default_factory=lambda: float(_env("EVABOOT_POLL_S", "")
                                                                 or ("0.05" if _env("EVABOOT_MODE", "mock") == "mock" else "5")))
    poll_timeout_s: float = field(default_factory=lambda: float(_env("EVABOOT_POLL_TIMEOUT_S", "900")))
    # Evaboot's smallest plan: 100 credits for $9/month billed annually (evaboot.com/pricing, 2026-12-25)
    usd_per_credit: float = field(default_factory=lambda: float(_env("USD_PER_CREDIT", "0.09")))

    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "http://127.0.0.1:8100/v1"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "mlx-community/Qwen2.5-7B-Instruct-4bit"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY"))
    llm_timeout_s: float = field(default_factory=lambda: float(_env("LLM_TIMEOUT_S", "180")))
    # $ per million tokens. 0 for a local model; set these to price a hosted one.
    llm_usd_per_mtok_in: float = field(default_factory=lambda: float(_env("LLM_USD_PER_MTOK_IN", "0")))
    llm_usd_per_mtok_out: float = field(default_factory=lambda: float(_env("LLM_USD_PER_MTOK_OUT", "0")))

    max_draft_attempts: int = field(default_factory=lambda: int(_env("MAX_DRAFT_ATTEMPTS", "3")))
    trace_dir: Path = field(default_factory=lambda: Path(_env("TRACE_DIR", str(ROOT / "reports" / "runs"))))
    otlp_endpoint: str = field(default_factory=lambda: _env("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"))

    @property
    def evaboot_base_url(self) -> str:
        if self.evaboot_mode == "live":
            return "https://api.evaboot.com"
        return f"http://127.0.0.1:{self.mock_port}"

    @property
    def evaboot_key(self) -> str:
        if self.evaboot_mode == "live":
            if not self.evaboot_api_key:
                raise RuntimeError("EVABOOT_MODE=live needs EVABOOT_API_KEY")
            return self.evaboot_api_key
        return self.evaboot_api_key or "mock-key"


def get_settings() -> Settings:
    return Settings()
