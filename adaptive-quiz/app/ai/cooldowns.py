"""Which providers and models are resting after an error, and for how long."""
import logging
import math
import re
import time

logger = logging.getLogger(__name__)
# Errors that will repeat until someone changes a key, a balance or a model name.
# Resting them keeps each question from paying for the same failure again.
PROVIDER_REJECTION_COOLDOWNS = {
    401: (3600, "key_rejected_401"),
    402: (21600, "payment_required_402"),
}
MODEL_REJECTION_COOLDOWNS = {
    400: (600, "request_not_accepted_400"),
    403: (3600, "not_allowed_403"),
    404: (86400, "model_not_found_404"),
}
INSTANT_REJECTION_STATUSES = set(PROVIDER_REJECTION_COOLDOWNS) | set(MODEL_REJECTION_COOLDOWNS)
PROVIDER_COOLDOWNS: dict[str, float] = {}
MODEL_COOLDOWNS: dict[str, float] = {}
PROVIDER_503_FAILURES: dict[str, list[float]] = {}
_GIT_CHALLENGE_MODEL_SUPPRESSIONS: dict[str, float] = {}
_MODEL_INSTABILITY_EVENTS: dict[str, list[float]] = {}


def provider_rest_seconds(provider_name: str) -> float:
    now = time.time()
    expires_at = PROVIDER_COOLDOWNS.get(provider_name, 0.0)
    if expires_at <= now:
        PROVIDER_COOLDOWNS.pop(provider_name, None)
        return 0.0
    return expires_at - now


def _provider_model_key(provider_name: str, model: str) -> str:
    return f"{provider_name}:{model}"


def model_rest_seconds(provider_name: str, model: str) -> float:
    now = time.time()
    key = _provider_model_key(provider_name, model)
    expires_at = MODEL_COOLDOWNS.get(key, 0.0)
    if expires_at <= now:
        MODEL_COOLDOWNS.pop(key, None)
        return 0.0
    return expires_at - now


def git_challenge_model_suppression_remaining(provider_name: str, model: str) -> float:
    now = time.time()
    key = _provider_model_key(provider_name, model)
    expires_at = _GIT_CHALLENGE_MODEL_SUPPRESSIONS.get(key, 0.0)
    if expires_at <= now:
        _GIT_CHALLENGE_MODEL_SUPPRESSIONS.pop(key, None)
        return 0.0
    return expires_at - now


def _set_git_challenge_model_suppression(
    provider_name: str,
    model: str,
    seconds: int,
    reason: str,
) -> None:
    seconds = max(1, int(seconds))
    now = time.time()
    key = _provider_model_key(provider_name, model)
    expires_at = max(_GIT_CHALLENGE_MODEL_SUPPRESSIONS.get(key, 0.0), now + seconds)
    _GIT_CHALLENGE_MODEL_SUPPRESSIONS[key] = expires_at
    logger.info(
        "[LLM] Git challenge model suppression provider=%s model=%s seconds=%s reason=%s",
        provider_name,
        model,
        int(expires_at - now),
        reason,
    )


def record_git_challenge_model_instability(
    provider_name: str,
    model: str,
    failure_kind: str,
) -> None:
    now = time.time()
    key = f"{_provider_model_key(provider_name, model)}:{failure_kind}"
    events = [stamp for stamp in _MODEL_INSTABILITY_EVENTS.get(key, []) if now - stamp <= 900]
    events.append(now)
    _MODEL_INSTABILITY_EVENTS[key] = events
    if len(events) < 2:
        return

    seconds = 900
    if provider_name == "fireworks" and model == "accounts/fireworks/models/deepseek-v3p2" and failure_kind == "json_parse_failure":
        seconds = 1800
    elif provider_name == "mistral" and failure_kind == "upstream_503_overflow":
        seconds = 1800
    elif failure_kind == "read_timeout":
        seconds = 1200

    _set_git_challenge_model_suppression(provider_name, model, seconds, failure_kind)


def _set_provider_cooldown(provider_name: str, seconds: int) -> None:
    seconds = max(1, int(seconds))
    now = time.time()
    PROVIDER_COOLDOWNS[provider_name] = max(
        PROVIDER_COOLDOWNS.get(provider_name, 0.0),
        now + seconds,
    )


def _set_model_cooldown(provider_name: str, model: str, seconds: int, reason: str) -> None:
    seconds = max(1, int(seconds))
    now = time.time()
    key = _provider_model_key(provider_name, model)
    expires_at = max(MODEL_COOLDOWNS.get(key, 0.0), now + seconds)
    MODEL_COOLDOWNS[key] = expires_at
    logger.info(
        "[LLM] Cooldown set provider=%s model=%s seconds=%s reason=%s",
        provider_name,
        model,
        int(expires_at - now),
        reason,
    )


def extract_retry_after_seconds(message: str) -> int | None:
    if not message:
        return None

    match = re.search(
        r"\bin\s+(?:(?P<minutes>\d+(?:\.\d+)?)m)?\s*(?P<seconds>\d+(?:\.\d+)?)s\b",
        message,
        re.IGNORECASE,
    )
    if match:
        minutes = float(match.group("minutes") or 0)
        seconds = float(match.group("seconds") or 0)
        total_seconds = minutes * 60 + seconds
        return max(1, math.ceil(total_seconds))

    match = re.search(r"\bin\s+(?P<minutes>\d+(?:\.\d+)?)m\b", message, re.IGNORECASE)
    if match:
        minutes = float(match.group("minutes"))
        return max(1, math.ceil(minutes * 60))

    return None


def _is_openrouter_daily_limit(message: str) -> bool:
    lowered = message.lower()
    return any(
        marker in lowered
        for marker in (
            "free-models-per-day",
            "free models per day",
            "daily limit",
            "daily quota",
            "quota exceeded",
            "per day",
        )
    )


def record_failure_cooldown(
    provider_name: str,
    model: str,
    status_code: int,
    message: str,
) -> None:
    retry_after = extract_retry_after_seconds(message)

    if status_code in PROVIDER_REJECTION_COOLDOWNS:
        default_seconds, reason = PROVIDER_REJECTION_COOLDOWNS[status_code]
        seconds = retry_after if retry_after is not None else default_seconds
        _set_provider_cooldown(provider_name, seconds)
        logger.info(
            "[LLM] Provider cooldown set provider=%s seconds=%s reason=%s",
            provider_name,
            seconds,
            reason,
        )
        return

    if status_code in MODEL_REJECTION_COOLDOWNS:
        seconds, reason = MODEL_REJECTION_COOLDOWNS[status_code]
        _set_model_cooldown(provider_name, model, seconds, reason)
        return

    if provider_name == "gemini":
        now = time.time()
        if status_code == 429:
            _set_provider_cooldown(provider_name, 600)
            logger.info(
                "[LLM] Provider cooldown set provider=%s seconds=%s reason=%s",
                provider_name,
                600,
                "rate_limit_429",
            )
            return

        if status_code != 503:
            return

        failures = PROVIDER_503_FAILURES.get(provider_name, [])
        failures = [stamp for stamp in failures if now - stamp <= 120]
        failures.append(now)
        PROVIDER_503_FAILURES[provider_name] = failures
        if len(failures) >= 2:
            _set_provider_cooldown(provider_name, 120)
            logger.info(
                "[LLM] Provider cooldown set provider=%s seconds=%s reason=%s",
                provider_name,
                120,
                "repeated_503",
            )
        return

    if status_code == 429:
        if provider_name == "openrouter":
            if _is_openrouter_daily_limit(message):
                seconds = retry_after if retry_after is not None else 21600
                logger.info(
                    "[LLM] Long model cooldown provider=%s model=%s seconds=%s reason=%s",
                    provider_name,
                    model,
                    seconds,
                    "daily_limit_429",
                )
                _set_model_cooldown(provider_name, model, seconds, "daily_limit_429")
            else:
                seconds = retry_after if retry_after is not None else 120
                _set_model_cooldown(provider_name, model, seconds, "rate_limit_429")
            return

        seconds = retry_after if retry_after is not None else 60
        _set_model_cooldown(provider_name, model, seconds, "rate_limit_429")
        return

    if status_code == 503:
        seconds = retry_after if retry_after is not None else 60
        _set_model_cooldown(provider_name, model, seconds, "upstream_503")
        return
