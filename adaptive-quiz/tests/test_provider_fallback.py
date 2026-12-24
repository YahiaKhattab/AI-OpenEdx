"""One broken AI provider must never stop the others from being tried."""
import asyncio
import json

import httpx
import pytest

from app.ai import cooldowns, explanations, lecture_details, providers as ai_providers, writer
from tests.conftest import REAL_ASYNC_CLIENT

SOURCE = "A recursive function calls itself. A base case is the condition that stops the recursion. " * 10
QUESTION = json.dumps({
    "question": "What stops a recursive function from calling itself forever?",
    "options": {"A": "A base case", "B": "A loop", "C": "The heap", "D": "A compiler flag"},
    "correct_answer": "A",
    "explanation": "The base case is the condition that stops the recursion.",
    "topic": "Recursion",
    "difficulty": 2,
})
STEPS = json.dumps({
    "intro": "Here is the path:",
    "steps": [{"title": "Concept", "text": "Recursion."}, {"title": "Cue", "text": "It must stop."},
              {"title": "Choose", "text": "The base case."}],
    "takeaway": "Every recursion needs a base case.",
})
WORKED = json.dumps({"intro_text": "Example", "worked_steps": ["Find the call.", "Find the stop."]})
METADATA = json.dumps({"course_name": "Intro", "suggested_title": "Recursion", "suggested_week": 1,
                       "topics": ["Recursion"], "summary": "About recursion."})


def generate(**kwargs):
    return writer.generate_question("Recursion", 2, SOURCE, **kwargs)


# Every feature that asks an AI: (name, how to call it, a valid reply)
FEATURES = [
    ("question", generate, QUESTION),
    ("simple explanation",
     lambda: explanations.generate_simple_explanation("Recursion", "Q?", "Because."),
     "Think of it as a stop sign for the function."),
    ("step by step",
     lambda: explanations.generate_step_by_step_explanation("Recursion", "Q?", "Because."), STEPS),
    ("worked example",
     lambda: explanations.generate_worked_example_support(
         topic="Recursion", question="Q?", options={"A": "x"}, correct_answer="A", explanation="Because."),
     WORKED),
    ("content metadata", lambda: lecture_details.extract_content_metadata(SOURCE), METADATA),
]


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 429, 500, 503])
@pytest.mark.parametrize("name, call, good_reply", FEATURES, ids=[f[0] for f in FEATURES])
def test_next_provider_is_tried_after_an_error(providers, name, call, good_reply, status):
    providers.reply("first-model", status=status)
    providers.reply("second-model", content=good_reply)

    assert asyncio.run(call())
    assert providers.calls == ["first-model", "second-model"]


def test_clear_error_when_every_provider_fails(providers):
    for model in ("first-model", "second-model", "third-model"):
        providers.reply(model, status=400)

    with pytest.raises(ValueError, match="All providers/models failed"):
        asyncio.run(generate())
    assert len(providers.calls) == 3


def test_retired_model_is_not_asked_again(providers):
    providers.reply("first-model", status=404, error="model_not_found")
    providers.reply("second-model", content=QUESTION)

    asyncio.run(generate())
    asyncio.run(generate())
    assert providers.calls.count("first-model") == 1


@pytest.mark.parametrize("status", [401, 402])
def test_rejected_key_or_empty_credit_rests_the_whole_provider(providers, status):
    ai_providers.PROVIDER_MODELS["first"] = ["first-model", "first-spare"]
    providers.reply("first-model", status=status)
    providers.reply("first-spare", status=status)
    providers.reply("second-model", content=QUESTION)

    asyncio.run(generate())
    providers.calls.clear()
    asyncio.run(generate())
    assert providers.calls == ["second-model"]


def test_instant_rejections_do_not_use_up_the_attempt_limit(providers):
    """The placement test allows few attempts. Dead models must not spend them."""
    providers.reply("first-model", status=404)
    providers.reply("second-model", status=402)
    providers.reply("third-model", content=QUESTION)

    question = asyncio.run(generate(max_provider_model_attempts=1, generation_profile="diagnostic"))
    assert question["correct_answer"] in question["options"]


def test_slow_failures_still_respect_the_attempt_limit(providers):
    providers.reply("first-model", status=500)
    providers.reply("second-model", content=QUESTION)

    with pytest.raises(ValueError):
        asyncio.run(generate(max_provider_model_attempts=1))
    assert providers.calls == ["first-model"]


def test_a_provider_that_never_finishes_its_answer_is_left_behind(providers, monkeypatch):
    """OpenRouter once answered "200 OK" and sent the text minutes later, while a student waited."""
    providers.reply("second-model", content=QUESTION)

    async def handle(request):
        if json.loads(request.content)["model"] == "first-model":
            providers.calls.append("first-model")
            await asyncio.sleep(30)
        return providers.handle(request)
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kwargs: REAL_ASYNC_CLIENT(**{**kwargs, "transport": httpx.MockTransport(handle)}))
    monkeypatch.setattr(ai_providers, "MODEL_TIMEOUT_SECONDS", 0.2)

    question = asyncio.run(asyncio.wait_for(generate(), 5))
    assert question["correct_answer"] in question["options"]
    assert set(providers.calls) == {"first-model", "second-model"}


@pytest.mark.parametrize("message, seconds", [
    ("Please try again in 697.5ms. Need more tokens?", 1), ("Please try again in 9.2325s. Need", 10),
    ("try again in 1m4.2s", 65), ("try again in 7m", 420), ("Please try again in 1h5m30s.", 3930),
    ("Please retry in 28.4s.", 29), ("busy", None), ("in 3 days", None), ("in many places", None), ("", None)])
def test_the_waiting_time_is_read_from_the_error(message, seconds):
    assert cooldowns.extract_retry_after_seconds(message) == seconds


def test_a_provider_that_is_ready_again_in_a_moment_is_asked_again(providers, monkeypatch):
    """Groq said "in 697.5ms" and was left out for a whole minute."""
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)
        providers.reply("first-model", content=QUESTION)
    monkeypatch.setattr(ai_providers.asyncio, "sleep", sleep)
    providers.reply("first-model", status=429, error="Please try again in 697.5ms.")
    assert asyncio.run(generate())
    assert (pauses, providers.calls) == ([1], ["first-model", "first-model"])
