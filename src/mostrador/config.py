"""Settings, read from the environment. Defaults run against the local simulator."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(f"MOSTRADOR_{name}", default)


@dataclass
class Settings:
    # WhatsApp Cloud API. Point graph_url at https://graph.facebook.com/v26.0 for the real one.
    graph_url: str = field(default_factory=lambda: _env("GRAPH_URL", "http://127.0.0.1:9000/v26.0"))
    phone_number_id: str = field(default_factory=lambda: _env("PHONE_NUMBER_ID", "100000000000001"))
    access_token: str = field(default_factory=lambda: _env("ACCESS_TOKEN", "sim-token"))
    app_secret: str = field(default_factory=lambda: _env("APP_SECRET", "sim-secret"))
    verify_token: str = field(default_factory=lambda: _env("VERIFY_TOKEN", "sim-verify"))
    admin_token: str = field(default_factory=lambda: _env("ADMIN_TOKEN", "sim-admin"))
    db_path: str = field(default_factory=lambda: _env("DB", "mostrador.db"))
    # Seconds of silence to wait before answering, so a burst of messages gets one reply.
    debounce_s: float = field(default_factory=lambda: float(_env("DEBOUNCE_S", "2.5")))
    # "rules" needs no model. "openai" is any OpenAI-compatible server (llama.cpp, Ollama, vLLM, hosted).
    brain: str = field(default_factory=lambda: _env("BRAIN", "rules"))
    llm_url: str = field(default_factory=lambda: _env("LLM_URL", "http://127.0.0.1:8081/v1"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "qwen3.5-4b"))
    llm_key: str = field(default_factory=lambda: _env("LLM_KEY", "none"))
    guards: bool = field(default_factory=lambda: _env("GUARDS", "1") == "1")
    # Meta, Mexico, from 1 Oct 2026: first 1,000 delivered service messages a month are free.
    free_service_messages: int = field(default_factory=lambda: int(_env("FREE_SERVICE_MESSAGES", "1000")))
    service_rate_usd: float = field(default_factory=lambda: float(_env("SERVICE_RATE_USD", "0.0085")))

    def check_production(self) -> None:
        """Refuse to talk to the real API with the simulator's published secrets."""
        if "graph.facebook.com" in self.graph_url:
            weak = [n for n in ("access_token", "app_secret", "verify_token", "admin_token")
                    if getattr(self, n).startswith("sim-")]
            if weak:
                raise SystemExit(f"Set real values for: {', '.join('MOSTRADOR_' + w.upper() for w in weak)}")
