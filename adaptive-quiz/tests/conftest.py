"""Shared test setup.

Tests never touch the network, a real database or real API keys. The fake values
below are set before the app is imported, so a developer's own .env is ignored.
"""
import json
import os

FAKE_ENV = {
    "MONGODB_URI": "mongodb://127.0.0.1:1/never-used",
    "BACKEND_SECRET": "test-secret-with-enough-letters",
    "GROQ_API_KEY": "fake",
    "GEMINI_API_KEY": "fake",
    "MISTRAL_API_KEY": "fake",
    "OPENROUTER_API_KEY": "fake",
    "CEREBRAS_API_KEY": "fake",
    "FIREWORKS_API_KEY": "fake",
    "HF_TOKEN": "fake",
    "FIREWORKS_API_BASE": "https://fireworks.test/v1",
    "MISTRAL_API_BASE": "https://mistral.test/v1",
    # Empty means "use the defaults written in the code".
    "MASTERY_RULE": "",
    "PROVIDER_ORDER": "",
    "GROQ_MODELS": "",
    "GEMINI_MODELS": "",
    "MISTRAL_MODELS": "",
    "OPENROUTER_MODELS": "",
    "CEREBRAS_MODELS": "",
    "FIREWORKS_MODELS": "",
    "HF_MODELS": "",
}
os.environ.update(FAKE_ENV)

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.services import ai_engine  # noqa: E402

REAL_ASYNC_CLIENT = httpx.AsyncClient


class FakeProviders:
    """Answers model requests from a script and records which models were asked."""

    def __init__(self):
        self.replies = {}
        self.calls = []

    def reply(self, model, status=200, content="", error="rejected"):
        self.replies[model] = (status, content, error)

    def handle(self, request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        self.calls.append(model)
        status, content, error = self.replies[model]
        if status == 200:
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        return httpx.Response(status, json={"error": {"message": error}})


@pytest.fixture
def providers(monkeypatch):
    """Three providers, one model each, tried in the order first, second, third."""
    fake = FakeProviders()

    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(fake.handle)
        return REAL_ASYNC_CLIENT(**kwargs)

    names = ["first", "second", "third"]
    monkeypatch.setattr(ai_engine.httpx, "AsyncClient", client)
    monkeypatch.setattr(ai_engine, "PROVIDER_ORDER", names)
    monkeypatch.setattr(ai_engine, "DIAGNOSTIC_PROVIDER_PRIORITY", [])
    monkeypatch.setattr(ai_engine, "PROVIDER_MODELS", {n: [f"{n}-model"] for n in names})
    monkeypatch.setattr(
        ai_engine,
        "PROVIDERS",
        {n: {"endpoint": f"https://{n}.test/chat", "api_key": "fake"} for n in names},
    )
    # Most tests are about generation. test_question_checks.py turns this on.
    monkeypatch.setattr(ai_engine, "VERIFY_QUESTIONS", False)
    for store in ("_PROVIDER_COOLDOWNS", "_MODEL_COOLDOWNS", "_PROVIDER_503_FAILURES"):
        monkeypatch.setattr(ai_engine, store, {})
    return fake
