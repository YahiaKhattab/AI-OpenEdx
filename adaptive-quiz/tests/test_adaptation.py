"""The adaptive rules. The first tests record today's thesis behaviour on purpose."""
import pytest

from app.services import adaptation as rules


@pytest.mark.parametrize("mastery, difficulty", [
    (0.0, 1), (0.47, 1), (0.48, 2), (0.5, 2), (0.6, 2), (0.61, 3), (0.72, 3), (0.73, 4), (0.85, 4), (0.86, 5), (1.0, 5)])
def test_difficulty_follows_mastery(mastery, difficulty):
    assert rules.select_difficulty(mastery) == difficulty


@pytest.mark.parametrize("correct, confidence, expected", [
    (True, None, 0.5075), (True, "low", 0.506), (True, "high", 0.5086),
    (False, None, 0.494), (False, "low", 0.4955), (False, "high", 0.4928)])
def test_mastery_step_in_the_thesis_version(correct, confidence, expected):
    assert rules.update_mastery(0.5, correct, 15000, confidence=confidence) == pytest.approx(expected, abs=1e-4)


def test_mastery_stays_between_zero_and_one():
    assert rules.update_mastery(1.0, True, 15000) == 1.0
    assert rules.update_mastery(0.0, False, 15000) == 0.0


def test_a_learner_weak_everywhere_starts_from_the_strongest_weak_topic():
    mastery = {"a": 0.10, "b": 0.20, "c": 0.30, "d": 0.44}
    assert rules.select_next_topic(mastery)[0] == "d"


def test_a_learner_weak_everywhere_still_rotates_topics():
    mastery = {"a": 0.10, "b": 0.20, "c": 0.30, "d": 0.44}
    recent, seen = [], []
    for _ in range(3):
        topic, _ = rules.select_next_topic(mastery, recent_answers=recent)
        seen.append(topic)
        recent.append({"topic": topic, "correct": False})
    assert seen == ["d", "c", "b"]


def test_weakness_review_still_starts_from_the_weakest_topic():
    assert rules.select_next_topic({"a": 0.1, "b": 0.4}, mode="weakness_review")[0] == "a"


@pytest.mark.parametrize("topics, questions", [(1, 5), (2, 5), (3, 6), (5, 8), (7, 10)])
def test_diagnostic_length(topics, questions):
    assert rules.diagnostic_target_question_count(topics) == questions


def test_diagnostic_does_not_overwrite_practice():
    state = rules.get_initial_student_state("s", "c", ["a"])
    rules.process_answer(state, "a", True, 15000)
    before = state["topic_mastery"]["a"]
    rules.apply_diagnostic_results(state, ["a"], [{"topic": "a", "correct": False, "difficulty": 3}], "id", "v1")
    assert state["topic_mastery"]["a"] == before
