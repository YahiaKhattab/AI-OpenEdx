"""Help after an answer has to appear even when the AI sends something unusable, or nothing at all."""
import asyncio

import pytest

from app.ai import explanations

QUESTION = {"question": "What stops a recursion?", "explanation": "The base case stops it."}


def steps(**kwargs):
    return asyncio.run(explanations.generate_step_by_step_explanation("Recursion", **QUESTION, **kwargs))


def bridge():
    return asyncio.run(explanations.generate_concept_bridge(from_topic="Functions", to_topic="Recursion", **QUESTION))


@pytest.mark.parametrize("reply", ["Sure! Here you go.", '{"steps": []}', '{"steps": "none", "intro": "Hi"}'])
@pytest.mark.parametrize("ask", [steps, bridge])
def test_an_unusable_reply_becomes_a_general_explanation(providers, ask, reply):
    providers.reply("first-model", content=reply)
    result = ask()
    assert len(result["steps"]) == 3
    assert any(QUESTION["explanation"] in step["text"] for step in result["steps"])
    assert providers.calls == ["first-model"]


def test_text_around_the_json_does_not_matter(providers):
    good = ", ".join('{"title": "T%d", "text": "Text %d"}' % (n, n) for n in range(7))
    providers.reply("first-model", content='Of course:\n```json\n{"intro": "Hi", "steps": [%s]}\n```' % good)
    assert [step["title"] for step in steps()["steps"]] == ["T0", "T1", "T2", "T3", "T4"]


def test_a_link_to_an_earlier_topic_never_fails(providers):
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", status=500)
    assert "Functions" in bridge()["steps"][0]["text"]


def test_a_simple_explanation_can_fail(providers):
    """The route then shows the normal explanation."""
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content="No.")
    with pytest.raises(ValueError):
        asyncio.run(explanations.generate_simple_explanation("Recursion", **QUESTION))
    assert len(providers.calls) == 3


@pytest.mark.parametrize("selected", ["B", ""])
def test_the_ai_is_told_what_was_chosen_and_what_is_right(providers, monkeypatch, selected):
    prompts = []

    async def remember(prompt, read, **_):
        prompts.append(prompt)
    monkeypatch.setattr(explanations, "ask_in_turn", remember)
    steps(options={"A": "The base case", "B": "A loop"}, selected_answer=selected, correct_answer="A")
    assert f"Selected answer key: {selected}\n" in prompts[0]
    assert "Correct answer key: A\nCorrect answer text: The base case\n" in prompts[0]
