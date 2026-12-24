"""The demo works without any AI key, so its questions have to pass the same rules as real ones."""
import pytest

from app.ai import question_rules, second_opinion, writer
from demo import fake_ai
from demo.lecture import QUESTIONS, TEXT, TOPICS


@pytest.fixture(autouse=True)
def nothing_given_yet():
    fake_ai._times_given.clear()


@pytest.mark.parametrize("item", QUESTIONS, ids=lambda item: item["question"])
def test_every_demo_question_can_be_used(item):
    fake_ai._times_given.update({other["question"]: 1 for other in QUESTIONS if other is not item})
    question = fake_ai._write_question(item["topic"], item["level"])
    assert question["options"][question["correct_answer"]] == item["right"]
    reasons = set(question_rules.validate_question(question, TEXT, course_id="DEMO")[1])
    assert reasons <= second_opinion.REASONS_LEFT_TO_CHECK | writer.STYLE_REASONS


def test_no_question_comes_twice_before_all_were_used():
    known = [item for item in QUESTIONS if item["topic"] == TOPICS[0]]
    assert len({fake_ai._write_question(TOPICS[0], 3)["question"] for _ in known}) == len(known)


@pytest.mark.parametrize("wrong_key", [False, True])
def test_the_demo_ai_finds_a_wrong_answer(wrong_key):
    question = fake_ai._write_question(TOPICS[1], 2)
    prompt = second_opinion.CHECK_PROMPT.format(
        question=question["question"], topic=question["topic"], source_text=TEXT,
        options="\n".join(f"{letter}) {text}" for letter, text in question["options"].items()))
    key = next(letter for letter in "ABCD" if (letter != question["correct_answer"]) == wrong_key)
    assert (fake_ai._check_question(prompt)["answer"] == key) != wrong_key
