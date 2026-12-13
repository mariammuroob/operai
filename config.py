"""Shared provider configuration for CLI, benchmark, app, and agents."""

from dataclasses import dataclass
import os

from dotenv import load_dotenv


class ConfigurationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderConfig:
    api_key: str
    base_url: str
    model: str
    max_tokens: int = 4096
    reasoning_effort: str = "low"


def load_provider_config(required=True) -> ProviderConfig | None:
    load_dotenv()
    api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("LLM_BASE_URL")
    model = os.getenv("LLM_MODEL")
    missing = [name for name, value in (("LLM_API_KEY", api_key), ("LLM_BASE_URL", base_url), ("LLM_MODEL", model)) if not value]
    if missing and required:
        raise ConfigurationError("Missing provider configuration: " + ", ".join(missing) + ". Set these values in .env or the environment.")
    if missing:
        return None
    try:
        max_tokens = int(os.getenv("LLM_MAX_TOKENS", "4096"))
    except ValueError as exc:
        raise ConfigurationError("LLM_MAX_TOKENS must be an integer") from exc
    return ProviderConfig(api_key=api_key, base_url=base_url, model=model, max_tokens=max_tokens, reasoning_effort=os.getenv("LLM_REASONING_EFFORT", "low"))
