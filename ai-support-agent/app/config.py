"""Settings come from environment variables only. No credentials in code.

A local `.env` file is read if present (for running outside Docker); real
environment variables always win over it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _float(name: str, default: float) -> float:
    value = os.environ.get(name)
    return float(value) if value not in (None, "") else default


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value not in (None, "") else default


@dataclass(frozen=True)
class ProviderConfig:
    name: str            # label used in metrics, e.g. "groq/llama-3.1-8b-instant"
    base_url: str        # OpenAI-compatible base URL, ending before /chat/completions
    api_key: str
    model: str
    timeout_s: float     # deadline for the model to START answering (first token)
    retries: int         # extra attempts after the first, on retryable errors
    retry_on_timeout: bool  # False: a timeout fails over to the next provider at once
    price_in_per_m: float   # USD per 1M input tokens (list price)
    price_out_per_m: float  # USD per 1M output tokens (list price)


@dataclass(frozen=True)
class Settings:
    providers: tuple[ProviderConfig, ...]
    stream_timeout_s: float     # cap on a whole streamed answer
    request_deadline_s: float   # hard cap on one /chat request, all attempts included
    backoff_base_s: float
    backoff_max_s: float
    max_tokens: int
    prompt_version: str
    canary_version: str
    canary_percent: float
    faq_path: Path
    prompts_dir: Path
    faq_top_k: int


def _provider(prefix: str, default_retries: int, default_timeout: float) -> ProviderConfig | None:
    base_url = _env(f"{prefix}_BASE_URL")
    if not base_url:
        return None
    model = _env(f"{prefix}_MODEL", "unknown-model")
    return ProviderConfig(
        name=_env(f"{prefix}_NAME", f"{prefix.lower()}/{model}"),
        base_url=base_url.rstrip("/"),
        api_key=_env(f"{prefix}_API_KEY"),
        model=model,
        timeout_s=_float(f"{prefix}_TIMEOUT_S", default_timeout),
        retries=_int(f"{prefix}_RETRIES", default_retries),
        retry_on_timeout=_env(f"{prefix}_RETRY_ON_TIMEOUT", "false").lower() in ("1", "true", "yes"),
        price_in_per_m=_float(f"{prefix}_PRICE_IN_PER_M", 0.0),
        price_out_per_m=_float(f"{prefix}_PRICE_OUT_PER_M", 0.0),
    )


def load_settings() -> Settings:
    if not os.environ.get("AGENT_SKIP_DOTENV"):
        _load_dotenv(BASE_DIR / ".env")
    timeout = _float("LLM_TIMEOUT_S", 5.0)
    providers = tuple(
        p for p in (_provider("PRIMARY", 2, timeout), _provider("BACKUP", 1, timeout)) if p
    )
    return Settings(
        providers=providers,
        stream_timeout_s=_float("LLM_STREAM_TIMEOUT_S", 20.0),
        request_deadline_s=_float("REQUEST_DEADLINE_S", 12.0),
        backoff_base_s=_float("BACKOFF_BASE_S", 0.25),
        backoff_max_s=_float("BACKOFF_MAX_S", 2.0),
        max_tokens=_int("LLM_MAX_TOKENS", 300),
        prompt_version=_env("PROMPT_VERSION", "v1"),
        canary_version=_env("CANARY_VERSION", "v2"),
        canary_percent=_float("CANARY_PERCENT", 0.0),
        faq_path=Path(_env("FAQ_PATH", str(BASE_DIR / "data" / "faq.md"))),
        prompts_dir=Path(_env("PROMPTS_DIR", str(BASE_DIR / "app" / "prompts"))),
        faq_top_k=_int("FAQ_TOP_K", 3),
    )
