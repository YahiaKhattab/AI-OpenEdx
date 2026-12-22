"""The adaptive rules: the calibrated default, and the rule used in the thesis study."""
import re
from pathlib import Path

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
    after = rules.update_mastery(0.5, correct, 15000, confidence=confidence, rule="thesis")
    assert after == pytest.approx(expected, abs=1e-4)


def test_thesis_version_ignores_question_difficulty():
    assert len({rules.update_mastery(0.5, True, 15000, difficulty=d, rule="thesis") for d in range(1, 6)}) == 1


@pytest.mark.parametrize("correct, difficulty, expected", [
    (True, 2, 0.5242), (False, 2, 0.4342),   # expected question: a mistake says more than a success
    (True, 5, 0.5793), (False, 5, 0.4893),   # very hard: a success says more
    (True, 1, 0.5107), (False, 1, 0.4207)])  # very easy: a mistake says more
def test_calibrated_step_depends_on_how_surprising_the_answer_is(correct, difficulty, expected):
    assert rules.update_mastery(0.5, correct, 15000, difficulty=difficulty) == pytest.approx(expected, abs=1e-4)


def test_calibrated_mastery_does_not_drift_when_answers_match_the_prediction():
    for mastery in (0.2, 0.5, 0.8):
        difficulty = rules.select_difficulty(mastery)
        chance = rules.p_correct(rules.mastery_to_theta(mastery), rules.DIFFICULTY_B[difficulty])
        up = rules.update_mastery(mastery, True, 15000, difficulty=difficulty) - mastery
        down = rules.update_mastery(mastery, False, 15000, difficulty=difficulty) - mastery
        assert chance * up + (1 - chance) * down == pytest.approx(0, abs=1e-4)


@pytest.mark.parametrize("correct", [True, False])
def test_weaker_evidence_moves_calibrated_mastery_less(correct):
    def step(**kw):
        return abs(rules.update_mastery(0.5, correct, **{"time_ms": 15000, "difficulty": 2, **kw}) - 0.5)
    assert step(confidence="low") < step() < step(confidence="high")
    assert step(time_ms=3000) < step()
    assert step(time_ms=90000) < step(time_ms=90000, time_context="distracted")


def test_calibrated_rule_reaches_the_next_level_within_one_session():
    def answers_needed(rule):
        mastery, count = 0.5, 0
        while rules.select_difficulty(mastery) < 3:
            mastery = rules.update_mastery(mastery, True, 15000, difficulty=rules.select_difficulty(mastery), rule=rule)
            count += 1
        return count
    assert (answers_needed("calibrated"), answers_needed("thesis")) == (6, 14)


def test_unknown_rule_is_refused():
    with pytest.raises(ValueError, match="Unknown mastery rule"):
        rules.update_mastery(0.5, True, 15000, rule="typo")


def test_mastery_stays_between_zero_and_one():
    for rule in rules.MASTERY_RULES:
        assert rules.update_mastery(1.0, True, 15000, difficulty=5, rule=rule) == 1.0
        assert rules.update_mastery(0.0, False, 15000, difficulty=1, rule=rule) == 0.0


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


@pytest.mark.parametrize("correct, difficulty, extra, words", [
    (True, 5, {}, "above your level"), (True, 1, {}, "below your level"), (True, 2, {}, "at your level"),
    (False, 5, {}, "above your level"), (False, 1, {}, "below your level"), (False, 2, {}, "at your level"),
    (True, 2, {"confidence": "low"}, "not sure"), (True, 2, {"time_ms": 3000}, "very quickly"),
    (True, 2, {"time_ms": 95000}, "took longer")])
def test_learner_is_told_why_mastery_changed(correct, difficulty, extra, words):
    reason = rules.explain_mastery_change(0.5, correct, **{"time_ms": 15000, "difficulty": difficulty, **extra})
    assert words in reason


@pytest.mark.parametrize("percent", range(0, 101, 4))
def test_reason_agrees_with_the_level_line(percent):
    """Seen in Open edX: a question that fits the level was called harder than the level."""
    mastery = percent / 100
    fitting = rules.select_difficulty(mastery)
    for correct in (True, False):
        for difficulty in range(1, 6):
            reason = rules.explain_mastery_change(mastery, correct, 3000, difficulty=difficulty)
            place = "at" if difficulty == fitting else "above" if difficulty > fitting else "below"
            assert f"{place} your level" in reason
            assert not ("counts more" in reason and "counts less" in reason)


def test_thesis_rule_gives_no_reason_because_its_step_is_fixed():
    assert rules.explain_mastery_change(0.5, True, 15000, difficulty=5, rule="thesis") is None


def test_level_line_on_the_page_shows_where_difficulty_really_changes():
    """quiz.js draws the levels. Its numbers must match select_difficulty()."""
    script = (Path(__file__).parents[2] / "adaptive-quiz-xblock/quiz/static/js/quiz.js").read_text(encoding="utf-8")
    drawn = [int(start) for start in re.findall(r"startsAt: (\d+)", script)]
    real = [next(m for m in range(101) if rules.select_difficulty(m / 100) == level) for level in range(1, 6)]
    assert drawn == real
