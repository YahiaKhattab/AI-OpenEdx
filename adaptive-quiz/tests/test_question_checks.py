"""A second AI model answers each question from the lecture before a learner sees it."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from app.ai import providers as ai_providers, question_rules, second_opinion, writer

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
        real_call = ai_providers.call_model

        async def call(client, provider, model, prompt):
            if prompt.startswith(second_opinion.CHECK_PROMPT[:40]):
                self.checks.append((model, prompt))
                reply = self.verdict(prompt)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            return await real_call(client, provider, model, prompt)
        monkeypatch.setattr(ai_providers, "call_model", call)
        monkeypatch.setattr(second_opinion, "VERIFY_QUESTIONS", True)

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
    return asyncio.run(writer.generate_question("Recursion", 2, SOURCE, **kwargs))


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
    assert len(checker.checks) == second_opinion.CHECK_MAX_TRIES


def test_slow_check_does_not_hold_up_the_learner(checker, monkeypatch):
    monkeypatch.setattr(second_opinion, "CHECK_TIMEOUT_SECONDS", 0.01)

    async def slow(*_):
        await asyncio.sleep(5)
    fast_call = ai_providers.call_model

    async def call(client, provider, model, prompt):
        if prompt.startswith(second_opinion.CHECK_PROMPT[:40]):
            return await slow()
        return await fast_call(client, provider, model, prompt)
    monkeypatch.setattr(ai_providers, "call_model", call)
    assert generate()["verified"] is False


def test_checks_can_be_switched_off(checker, monkeypatch):
    monkeypatch.setattr(second_opinion, "VERIFY_QUESTIONS", False)
    assert "verified" not in generate()
    assert checker.checks == []


# ── Questions the word and number rules used to reject ──────────────────────

LECTURE = (
    "Functional requirements describe the services a system provides to its users. "
    "Nonfunctional requirements are constraints on those services, such as reliability, response time and security. "
) * 8


def scenario(key="A", text=None):
    """Hard question with everyday words and a number that the lecture never uses."""
    return json.dumps({
        "question": text or (
            "Suppose an online shop must email a receipt after each purchase, and must also stay available 99% of the "
            "time during holiday sales. Given that, which classification best accounts for both statements?"),
        "options": {
            "A": "The receipt is functional, while the 99% target is a nonfunctional constraint",
            "B": "Both statements are functional, because customers notice each of them directly",
            "C": "The receipt is nonfunctional, while the 99% target describes a functional service",
            "D": "Both statements are nonfunctional, because they allow faster holiday purchases"},
        "correct_answer": key, "explanation": "A receipt is a service; availability limits how it is provided.",
        "topic": "Requirements", "difficulty": 4})


SCENARIO_ANSWER = json.loads(scenario())["options"]["A"]


@pytest.fixture
def hard(checker, providers):
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content=scenario())
    checker.verdict = lambda prompt: checker.pick(prompt, SCENARIO_ANSWER)
    return checker


def generate_hard():
    return asyncio.run(writer.generate_question("Requirements", 4, LECTURE * 4))


def test_the_example_is_one_the_rules_doubt():
    _, reasons = question_rules.validate_question(json.loads(scenario()), LECTURE)
    assert set(reasons) == {"unsupported_numeric_detail", "too_many_out_of_source_specifics"}


def test_everyday_words_and_numbers_do_not_use_up_every_ai(hard, providers):
    assert generate_hard()["verified"] is True
    assert providers.calls == ["first-model"]


def test_doubted_question_with_a_wrong_key_is_still_thrown_away(hard, providers):
    providers.reply("first-model", content=scenario(key="B"))
    result = generate_hard()
    assert result["options"][result["correct_answer"]] == SCENARIO_ANSWER
    assert providers.calls == ["first-model", "second-model"]


def test_doubted_question_the_lecture_does_not_support_is_thrown_away(hard):
    hard.verdict = lambda prompt: hard.pick(prompt, SCENARIO_ANSWER, supported=False)
    with pytest.raises(ValueError):
        generate_hard()


def test_doubted_question_nobody_could_check_waits_as_a_reserve(hard, providers):
    hard.verdict = lambda prompt: "no idea"
    assert generate_hard()["verified"] is False
    assert providers.calls == ["first-model", "second-model", "third-model"]


def test_rules_still_decide_alone_when_checks_are_off(hard, providers, monkeypatch):
    monkeypatch.setattr(second_opinion, "VERIFY_QUESTIONS", False)
    generate_hard()
    assert len(providers.calls) == 3


def test_course_administration_is_still_refused():
    q = json.loads(scenario(text="Suppose you miss the final exam. Given that, which rule most likely applies?"))
    assert "admin_question" in question_rules.validate_question(q, LECTURE)[1]


def test_no_new_model_is_tried_after_the_time_limit(hard, providers, monkeypatch):
    hard.verdict = lambda prompt: "no idea"  # keeps every question unconfirmed
    monkeypatch.setattr(writer, "GENERATION_TIME_LIMIT_SECONDS", 45)
    clock = iter(range(0, 10_000, 40))
    monkeypatch.setattr(writer, "time", SimpleNamespace(time=time.time, monotonic=lambda: next(clock)))
    assert generate_hard()["question"]
    assert len(providers.calls) < 3


# ── Topic rules: a word in a wrong option is not another topic ─────────────

GIT_LECTURE = (
    "Git is a distributed version control system. Developers clone a repository, commit locally, then push or pull. "
    "A good commit message is specific: it says what changed and why, which helps review and history. "
    "A merge conflict happens when two changes touch the same lines. ") * 5


def commit_question(**changes):
    return json.dumps({
        "question": "Suppose a reviewer reads the history a year later. Given that, which commit message helps most?",
        "options": {
            "A": "Reject empty passwords at login, because blank values reached the database",
            "B": "Repair the login pipeline, because the last push did not behave as expected",
            "C": "Change several login files, because the reviewer asked for another version",
            "D": "Continue the login feature, because the previous commit was not finished"},
        "correct_answer": "A", "explanation": "It says what changed and why.",
        "topic": "Commit Quality", "difficulty": 4, **changes})


COMMIT_ANSWER = json.loads(commit_question())["options"]["A"]


@pytest.fixture
def commits(checker, providers, monkeypatch):
    names = ("first", "second", "third")
    for name in names:
        providers.reply(f"{name}-model", content=commit_question())
    # Git challenges use their own fixed list of providers.
    monkeypatch.setattr(ai_providers, "GIT_CHALLENGE_SAFE_PROVIDER_ORDER", list(names))
    monkeypatch.setattr(ai_providers, "GIT_CHALLENGE_SAFE_MODEL_PREFERENCES", {name: [f"{name}-model"] for name in names})
    checker.verdict = lambda prompt: checker.pick(prompt, COMMIT_ANSWER, about_topic=True)
    return checker


def generate_commit_question(profile="default"):
    return asyncio.run(writer.generate_question(
        "Commit Quality", 4, GIT_LECTURE, course_id="CSEN603", generation_profile=profile))


def test_the_keyword_rule_doubts_a_good_commit_question():
    q = {**json.loads(commit_question())}
    assert "git_commit_quality_wrong_focus" in question_rules.validate_question(q, GIT_LECTURE, course_id="CSEN603")[1]


@pytest.mark.parametrize("profile", ["default", "git_challenge"])
def test_second_ai_decides_whether_a_question_fits_its_topic(commits, providers, profile):
    assert generate_commit_question(profile)["verified"] is True
    assert len(providers.calls) == 1


def test_question_from_the_stuck_session_is_kept_as_a_reserve(commits, providers):
    """Weak wrong options as well: better ones are tried first, but the student still gets a question."""
    weak = {"A": COMMIT_ANSWER, "B": "Fix the pipeline", "C": "Update files", "D": "More work"}
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content=commit_question(options=weak))
    reasons = set(question_rules.validate_question(json.loads(commit_question(options=weak)), GIT_LECTURE, course_id="CSEN603")[1])
    assert {"weak_distractors_high_difficulty", "git_commit_quality_wrong_focus"} <= reasons
    result = generate_commit_question("git_challenge")
    assert result["verified"] is True and result["accepted_via_last_resort"] is True


@pytest.mark.parametrize("reply", [{"about_topic": False}, {}])
def test_question_about_another_topic_is_thrown_away(commits, reply):
    commits.verdict = lambda prompt: commits.pick(prompt, COMMIT_ANSWER, **reply)
    with pytest.raises(ValueError):
        generate_commit_question()


def test_plain_question_is_used_when_nothing_better_comes(hard, providers):
    plain = json.loads(scenario())
    plain["question"] = "What is the best classification of an emailed receipt and a 99% availability target?"
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content=json.dumps(plain))
    reasons = set(question_rules.validate_question(plain, LECTURE)[1])
    assert reasons & writer.STYLE_REASONS
    result = generate_hard()
    assert result["verified"] is True and result["accepted_via_last_resort"] is True


STAGED = "Edit the file to the intended result, stage it, and commit the merge"


def merge_question(key="A"):
    return json.dumps({
        "question": "Two developers edit the same line on different branches. When the second branch is merged, "
                    "Git reports a conflict. What should the developer do next?",
        "options": {"A": STAGED,
                    "B": "Push the file with its conflict markers so that the remote resolves it",
                    "C": "Delete the branch, because conflicting changes can never be combined",
                    "D": "Run the same merge again until Git selects one of the versions itself"},
        "correct_answer": key, "explanation": "A person decides which text is right, then stages and commits the file.",
        "topic": "Merge Conflicts", "difficulty": 4})


def generate_merge_question():
    return asyncio.run(writer.generate_question("Merge Conflicts", 4, GIT_LECTURE, course_id="CSEN603"))


def test_the_second_ai_overrules_a_git_rule_that_expects_certain_words(checker, providers):
    """The rule wants the word "resolve" in the right answer. Editing, staging and committing is the same thing."""
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content=merge_question())
    checker.verdict = lambda prompt: checker.pick(prompt, STAGED, about_topic=True)
    reasons = question_rules.validate_question(json.loads(merge_question()), GIT_LECTURE, course_id="CSEN603")[1]
    assert "git_merge_conflict_logic_failure" in reasons
    assert generate_merge_question()["verified"] is True
    assert len(providers.calls) == 1


@pytest.mark.parametrize("no_checker", [False, True])
def test_a_doubtful_git_answer_is_never_used_without_a_confirmation(checker, providers, no_checker):
    for name in ("first", "second", "third"):
        providers.reply(f"{name}-model", content=merge_question(key="C"))
    checker.verdict = lambda prompt: ValueError("busy") if no_checker else checker.pick(prompt, STAGED, about_topic=True)
    with pytest.raises(ValueError):
        generate_merge_question()
