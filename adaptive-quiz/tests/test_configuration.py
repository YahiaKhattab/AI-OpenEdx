"""Start-up settings."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.ai import providers as ai_providers

ROOT = Path(__file__).resolve().parent.parent
PROVIDER_KEYS = ["GROQ_API_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY",
                 "CEREBRAS_API_KEY", "FIREWORKS_API_KEY", "HF_TOKEN"]
# Shut down by the provider, or refused on 2026-12-22.
RETIRED = {"llama-3.3-70b-versatile", "llama-3.1-8b-instant", "llama-3.1-8b",
           "qwen-3-235b-a22b-instruct-2507", "mistral-large-latest",
           "accounts/fireworks/models/deepseek-v3p1", "accounts/fireworks/models/deepseek-v3p2",
           "meta-llama/Llama-3.1-8B-Instruct:cerebras"}


def import_config(**env):
    """Import app.config in a clean process, with only the given keys filled in."""
    full = {**os.environ, **{key: "" for key in PROVIDER_KEYS}, **env}
    return subprocess.run([sys.executable, "-c", "import app.config"], cwd=ROOT, env=full,
                          capture_output=True, text=True)


@pytest.mark.parametrize("key", PROVIDER_KEYS)
def test_any_single_provider_key_is_enough_to_start(key):
    result = import_config(**{key: "fake"})
    assert result.returncode == 0, result.stderr


def test_start_is_refused_without_any_provider_key():
    result = import_config()
    assert result.returncode != 0
    assert "At least one provider key is required" in result.stderr


def test_misspelled_mastery_rule_is_refused_at_start():
    result = import_config(GROQ_API_KEY="fake", MASTERY_RULE="thesiss")
    assert result.returncode != 0
    assert "MASTERY_RULE" in result.stderr


def test_defaults_contain_no_retired_models():
    used = {model for models in ai_providers.PROVIDER_MODELS.values() for model in models}
    used |= {m for models in ai_providers.GIT_CHALLENGE_SAFE_MODEL_PREFERENCES.values() for m in models}
    used |= {m for models in ai_providers.DIAGNOSTIC_PROVIDER_MODEL_PREFERENCES.values() for m in models}
    assert not used & RETIRED


def test_every_provider_has_models_in_every_generation_profile():
    for profile in ("default", "diagnostic", "git_challenge"):
        for provider in ai_providers.PROVIDERS:
            assert ai_providers.provider_models_for_generation(provider, profile), (provider, profile)
