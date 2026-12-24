"""The AI providers: keys, models, their order, and how a question is put to them."""
import asyncio
import functools
import json
import logging
import os
from collections.abc import Callable, Iterator
from typing import Any

import httpx
from dotenv import load_dotenv

from app.ai.cooldowns import (
    extract_retry_after_seconds,
    model_rest_seconds,
    provider_rest_seconds,
    record_failure_cooldown,
)
from app.ai.replies import strip_markdown_fences

load_dotenv()

logger = logging.getLogger(__name__)
MODEL_TIMEOUT_SECONDS = 20
OPENROUTER_SITE_URL = os.getenv("OPENROUTER_SITE_URL", "").strip()
OPENROUTER_APP_NAME = os.getenv("OPENROUTER_APP_NAME", "").strip()


def _csv_env(name: str, default: list[str]) -> list[str]:
    values = [value.strip() for value in os.getenv(name, "").split(",") if value.strip()]
    return values or default


def _provider(base_url: str, key_name: str) -> dict:
    return {"endpoint": f"{base_url.strip().rstrip('/')}/chat/completions", "api_key": os.getenv(key_name)}


PROVIDERS = {
    "gemini": _provider("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "groq": _provider("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "cerebras": _provider("https://api.cerebras.ai/v1", "CEREBRAS_API_KEY"),
    "fireworks": _provider(
        os.getenv("FIREWORKS_API_BASE", "https://api.fireworks.ai/inference/v1"), "FIREWORKS_API_KEY"),
    "mistral": _provider(os.getenv("MISTRAL_API_BASE", "https://api.mistral.ai/v1"), "MISTRAL_API_KEY"),
    "openrouter": _provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "huggingface": _provider("https://router.huggingface.co/v1", "HF_TOKEN"),
}

# Providers retire models every few months. Override these lists in .env when that
# happens, for example GROQ_MODELS=model-a,model-b, instead of editing code.
PROVIDER_MODELS = {
    "groq": _csv_env("GROQ_MODELS", ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]),
    "gemini": _csv_env("GEMINI_MODELS", ["gemini-3-flash-preview", "gemini-flash-lite-latest"]),
    "mistral": _csv_env("MISTRAL_MODELS", ["mistral-small-latest", "mistral-medium-latest"]),
    "openrouter": _csv_env(
        "OPENROUTER_MODELS",
        ["openrouter/free", "google/gemma-4-26b-a4b-it:free", "google/gemma-4-31b-it:free"],
    ),
    "cerebras": _csv_env("CEREBRAS_MODELS", ["gpt-oss-120b"]),
    "huggingface": _csv_env("HF_MODELS", ["openai/gpt-oss-20b"]),
    "fireworks": _csv_env("FIREWORKS_MODELS", ["accounts/fireworks/models/deepseek-v4p1-flash"]),
}

PROVIDER_ORDER = list(dict.fromkeys(_csv_env(
    "PROVIDER_ORDER",
    ["groq", "gemini", "mistral", "openrouter", "cerebras", "huggingface", "fireworks"],
)))
# With a key, these two are always tried in the end, also when PROVIDER_ORDER leaves them out.
PROVIDER_ORDER += [
    name for name in ("fireworks", "mistral") if PROVIDERS[name]["api_key"] and name not in PROVIDER_ORDER
]

DIAGNOSTIC_PROVIDER_PRIORITY = ["groq", "cerebras", "huggingface"]
DIAGNOSTIC_PROVIDER_MODEL_PREFERENCES = {
    "groq": ["openai/gpt-oss-20b", "openai/gpt-oss-120b"],
}
GIT_CHALLENGE_SAFE_PROVIDER_ORDER = [
    "groq",
    "cerebras",
    "mistral",
    "gemini",
    "openrouter",
    "fireworks",
    "huggingface",
]
GIT_CHALLENGE_SAFE_MODEL_PREFERENCES = {
    "groq": ["openai/gpt-oss-20b", "openai/gpt-oss-120b"],
    "cerebras": ["gpt-oss-120b"],
    "mistral": ["mistral-small-latest"],
    "gemini": ["gemini-3-flash-preview"],
    "openrouter": ["openrouter/free"],
    "fireworks": ["accounts/fireworks/models/deepseek-v4p1-flash"],
    "huggingface": ["openai/gpt-oss-20b"],
}
GIT_CHALLENGE_SAFE_MODEL_LIMITS = {
    "groq": 2,
    "cerebras": 2,
    "mistral": 1,
    "gemini": 1,
    "openrouter": 1,
    "fireworks": 1,
    "huggingface": 1,
}


class ProviderHTTPError(Exception):
    def __init__(self, provider: str, model: str, status_code: int, message: str):
        self.provider = provider
        self.model = model
        self.status_code = status_code
        self.message = message
        super().__init__(f"{provider}/{model} -> {status_code}: {message}")


# ---------- which model next


@functools.cache  # once, when the first question is written
def _log_providers() -> None:
    active, skipped = [], []
    for name in dict.fromkeys([*PROVIDER_ORDER, *PROVIDERS]):
        problems = [text for is_problem, text in (
            (name not in PROVIDERS, "unknown name"),
            (name not in PROVIDER_ORDER, "not in PROVIDER_ORDER"),
            (not PROVIDERS.get(name, {}).get("api_key"), "no key"),
            (not PROVIDER_MODELS.get(name), "no models"),
        ) if is_problem]
        if problems:
            skipped.append(f"{name} ({', '.join(problems)})")
        else:
            active.append(name)
            logger.info("[LLM] Provider models loaded provider=%s models=%s", name, PROVIDER_MODELS[name])
    logger.info("[LLM] Active providers: %s", ", ".join(active) or "none")
    if skipped:
        logger.info("[LLM] Skipped providers: %s", ", ".join(skipped))


def provider_order_for_generation(generation_profile: str = "default") -> list[str]:
    _log_providers()
    if generation_profile == "git_challenge":
        return list(GIT_CHALLENGE_SAFE_PROVIDER_ORDER)
    if generation_profile == "diagnostic":
        return list(dict.fromkeys(DIAGNOSTIC_PROVIDER_PRIORITY + PROVIDER_ORDER))
    return list(PROVIDER_ORDER)


def provider_models_for_generation(provider_name: str, generation_profile: str = "default") -> list[str]:
    models = list(PROVIDER_MODELS.get(provider_name, []))
    preferred = {
        "git_challenge": GIT_CHALLENGE_SAFE_MODEL_PREFERENCES,
        "diagnostic": DIAGNOSTIC_PROVIDER_MODEL_PREFERENCES,
    }.get(generation_profile, {}).get(provider_name, [])
    if generation_profile == "git_challenge" and not preferred:
        return []

    ordered = [model for model in dict.fromkeys(preferred + models) if model in models]
    if generation_profile == "git_challenge":
        return ordered[:GIT_CHALLENGE_SAFE_MODEL_LIMITS.get(provider_name)]
    return ordered


def check_models(author: tuple[str, str]) -> list[tuple[str, str]]:
    """Models that can check a question now. The one that wrote it goes last."""
    available = [
        (provider, model)
        for provider in PROVIDER_ORDER
        if PROVIDERS.get(provider, {}).get("api_key") and provider_rest_seconds(provider) <= 0
        for model in PROVIDER_MODELS.get(provider, [])
        if model_rest_seconds(provider, model) <= 0
    ]
    return sorted(available, key=lambda candidate: candidate == author)


def _models_in_turn(purpose: str) -> Iterator[tuple[str, str]]:
    """Every model that is not resting. Asked again after each failure, because that may send one to rest."""
    for provider_name in PROVIDER_ORDER:
        if not PROVIDERS.get(provider_name, {}).get("api_key"):
            logger.info("[LLM] Skipping provider=%s for %s", provider_name, purpose)
            continue
        if (rest := provider_rest_seconds(provider_name)) > 0:
            logger.info("[LLM] Skipping provider=%s cooldown_remaining=%ss for %s", provider_name, int(rest), purpose)
            continue
        for model in PROVIDER_MODELS.get(provider_name, []):
            if (rest := model_rest_seconds(provider_name, model)) > 0:
                logger.info(
                    "[LLM] Skipping model cooldown provider=%s model=%s remaining=%ss for %s",
                    provider_name, model, int(rest), purpose)
                continue
            yield provider_name, model


# ---------- asking


async def ask_in_turn(prompt: str, read: Callable[[str], Any], *, purpose: str, timeout: float = 30) -> Any:
    """Ask one model after another until `read` can use a reply. `read` raises ValueError when it cannot."""
    failures = []
    async with httpx.AsyncClient(timeout=timeout) as client:
        for provider_name, model in _models_in_turn(purpose):
            try:
                result = read(strip_markdown_fences(await call_model(client, provider_name, model, prompt)))
            except Exception as error:
                if isinstance(error, ProviderHTTPError):
                    record_failure_cooldown(error.provider, error.model, error.status_code, error.message)
                failures.append(f"{provider_name}/{model}: {safe_exception_text(error)}")
                logger.warning(
                    "[LLM] No %s provider=%s model=%s error=%s",
                    purpose, provider_name, model, safe_exception_text(error))
                continue
            logger.info("[LLM] SUCCESS %s provider=%s model=%s", purpose, provider_name, model)
            return result
    raise ValueError(f"No AI could write the {purpose}.\n" + "\n".join(failures))


async def call_model(
    client: httpx.AsyncClient,
    provider_name: str,
    model: str,
    prompt: str,
) -> str:
    provider = PROVIDERS[provider_name]
    api_key = provider["api_key"]
    endpoint = provider["endpoint"]

    if not api_key:
        raise RuntimeError(f"Missing API key for provider: {provider_name}")

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,
    }

    headers = _build_headers(provider_name, api_key)

    for attempt in range(2):
        logger.info(
            "[LLM] Request -> provider=%s model=%s attempt=%s",
            provider_name,
            model,
            attempt + 1,
        )

        # The client's own limit only covers silence. Some providers keep the line busy for minutes
        # before the answer comes, so the whole request gets the same limit.
        try:
            resp = await asyncio.wait_for(client.post(endpoint, headers=headers, json=payload), client.timeout.read)
        except asyncio.TimeoutError:
            raise httpx.ReadTimeout(f"no complete answer within {client.timeout.read} seconds")

        try:
            data = resp.json()
        except Exception:
            data = {}

        if resp.status_code >= 400:
            msg = _extract_error_message(data)
            excerpt = _response_excerpt(resp)
            full_message = f"{msg} | body={excerpt}"
            retry_after = extract_retry_after_seconds(full_message)

            if (
                attempt == 0
                and resp.status_code in {429, 503}
                and retry_after is not None
                and retry_after <= 8
            ):
                logger.info(
                    "[LLM] Short retry provider=%s model=%s wait=%ss status=%s",
                    provider_name,
                    model,
                    retry_after,
                    resp.status_code,
                )
                await asyncio.sleep(retry_after)
                continue

            raise ProviderHTTPError(
                provider=provider_name,
                model=model,
                status_code=resp.status_code,
                message=full_message,
            )

        content = _extract_message_content(data)
        logger.info(f"[LLM] Response OK <- provider={provider_name} model={model}")
        return content

    raise RuntimeError(f"Model call unexpectedly exhausted retries for {provider_name}/{model}")


def _build_headers(provider_name: str, api_key: str) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if provider_name == "openrouter":
        if OPENROUTER_SITE_URL:
            headers["HTTP-Referer"] = OPENROUTER_SITE_URL
        if OPENROUTER_APP_NAME:
            headers["X-OpenRouter-Title"] = OPENROUTER_APP_NAME
    return headers


def _extract_message_content(data: dict) -> str:
    # Typical OpenAI-compatible shape
    content = data["choices"][0]["message"]["content"]

    # Usually string, but some providers may return structured content.
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        text_parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text" and "text" in item:
                    text_parts.append(item["text"])
                elif "content" in item and isinstance(item["content"], str):
                    text_parts.append(item["content"])
        return "\n".join(text_parts).strip()

    return str(content).strip()


def _extract_error_message(data: Any) -> str:
    if isinstance(data, dict):
        # OpenAI-compatible style
        err = data.get("error")
        if isinstance(err, dict):
            for key in ("message", "code", "type"):
                if err.get(key):
                    return str(err[key])
            return json.dumps(err)

        if isinstance(err, str):
            return err

        # Some providers use other keys
        for key in ("message", "detail", "error_message"):
            if data.get(key):
                return str(data[key])

    return "Unknown error"


def _response_excerpt(resp: httpx.Response, max_len: int = 300) -> str:
    try:
        text = resp.text.strip()
        if not text:
            return "<empty body>"
        return text[:max_len]
    except Exception:
        return "<unreadable body>"


def safe_exception_text(e: Exception) -> str:
    text = repr(e)
    return text if len(text) <= 300 else text[:300] + "..."
