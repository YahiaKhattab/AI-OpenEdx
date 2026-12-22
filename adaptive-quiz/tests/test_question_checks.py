"""A second AI model answers each question from the lecture before a learner sees it."""
import asyncio
import json

import pytest

from app.services import ai_engine

SOURCE = "A recursive function calls itself. A base case is the condition that stops the recursion. " * 10
RIGHT = "A base case"


def question(key="A"):
    return json.dumps({
        "question": "What stops a recursive function from calling itself forever?",
        "options": {"A": RIGHT, "B": "A loop", "C": "The heap", "D": "A compiler flag"},
        "correct_answer": key, "explanation": "The base case stops it.", "topic": "Recursion", "difficulty": 2})


class Checker:
    """A model that writes questions and also answers checks, like the real ones."""

    def __init__(self, monkeypatch, providers):
        self.providers, self.checks = providers, []
        self.verdict = lambda prompt: self.pick(prompt, RIGHT)
        real_call = ai_engine._call_model

        async def call(client, provider, model, prompt):
            if prompt.startswith(ai_engine.CHECK_PROMPT[:40]):
                self.checks.append((model, prompt))
                reply = self.verdict(prompt)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            return await real_call(client, provider, model, prompt)
        monkeypatch.setattr(ai_engine, "_call_model", call)
        monkeypatch.setattr(ai_engine, "VERIFY_QUESTIONS", True)

    @staticmethod
    def pick(prompt, text, **extra):
        letter = next(line[0] for line in prompt.splitlines() if line[1:] == f") {text}")
        return json.dumps({"answer": letter, "also_correct": [], "supported": True, **extra})


@pytest.fixture
def checker(monkeypatch, providers):
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content=question())
    return Checker(monkeypatch, providers)


def generate(**kwargs):
    return asyncio.run(ai_engine.generate_question("Recursion", 2, SOURCE, **kwargs))


def test_good_question_is_accepted_and_marked(checker, providers):
    assert generate()["verified"] is True
    assert providers.calls == ["first-model"]


def test_check_is_done_by_a_different_model_that_does_not_see_the_answer(checker):
    generate()
    model, prompt = checker.checks[0]
    assert model != "first-model"
    assert "correct_answer" not in prompt and "The base case stops it." not in prompt


def test_wrong_answer_key_is_thrown_away(checker, providers):
    providers.reply("first-model", content=question(key="C"))
    result = generate()
    assert result["options"][result["correct_answer"]] == RIGHT
    assert providers.calls == ["first-model", "second-model"]


@pytest.mark.parametrize("problem", [{"supported": False}, {"also_correct": ["other"]}, {"answer": "none"}])
def test_unsupported_or_ambiguous_question_is_thrown_away(checker, providers, problem):
    def verdict(prompt):
        reply = json.loads(checker.pick(prompt, RIGHT))
        if len(checker.checks) == 1:
            reply.update(problem)
            if problem.get("also_correct"):
                reply["also_correct"] = [next(k for k in "ABCD" if k != reply["answer"])]
        return json.dumps(reply)
    checker.verdict = verdict
    assert generate()["verified"] is True
    assert providers.calls == ["first-model", "second-model"]


def test_also_correct_listing_the_answer_itself_is_not_a_problem(checker):
    checker.verdict = lambda prompt: (lambda r: json.dumps({**r, "also_correct": [r["answer"]]}))(
        json.loads(checker.pick(prompt, RIGHT)))
    assert generate()["verified"] is True


def test_quiz_fails_clearly_when_every_question_is_wrong(checker, providers):
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content=question(key="D"))
    with pytest.raises(ValueError, match="All providers/models failed"):
        generate()


def test_last_resort_questions_are_checked_too(checker, providers):
    """A question with a style problem may still be used, but never with a wrong answer."""
    for name in ("first", "second", "third"):
        weak = json.loads(question(key="D"))
        weak["question"] = "Why does a base case matter in a recursive function?"  # too hard a style for easy
        providers.reply(f"{name}-model", content=json.dumps(weak))
    with pytest.raises(ValueError):
        generate()


@pytest.mark.parametrize("reply", ["no idea", "{}", '{"answer": "Z"}', RuntimeError("down")])
def test_quiz_continues_unmarked_when_no_check_is_possible(checker, providers, reply):
    checker.verdict = lambda prompt: reply
    assert generate()["verified"] is False
    assert len(checker.checks) == ai_engine.CHECK_MAX_TRIES


def test_slow_check_does_not_hold_up_the_learner(checker, monkeypatch):
    monkeypatch.setattr(ai_engine, "CHECK_TIMEOUT_SECONDS", 0.01)

    async def slow(*_):
        await asyncio.sleep(5)
    fast_call = ai_engine._call_model

    async def call(client, provider, model, prompt):
        if prompt.startswith(ai_engine.CHECK_PROMPT[:40]):
            return await slow()
        return await fast_call(client, provider, model, prompt)
    monkeypatch.setattr(ai_engine, "_call_model", call)
    assert generate()["verified"] is False


def test_checks_can_be_switched_off(checker, monkeypatch):
    monkeypatch.setattr(ai_engine, "VERIFY_QUESTIONS", False)
    assert "verified" not in generate()
    assert checker.checks == []
