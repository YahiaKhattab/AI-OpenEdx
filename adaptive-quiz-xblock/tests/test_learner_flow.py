import json
from pathlib import Path

import pytest


def start(call, count=3):
    call("start_session", content_ids=["c1"], question_count=count)
    return call("get_question")


def open_diagnostic(block):
    block.diagnostic_items_json = json.dumps(
        [{"content_id": "c1", "topics": ["Recursion"], "diagnostic_target_questions": 5}])


# --- the answer stays on the server until the learner has answered ---

@pytest.mark.parametrize("handler, prepare", [
    ("resume_session", None),
    ("get_question", start), ("similar_question", start), ("practice_recovery_step", start),
    ("get_diagnostic_question", None),
])
def test_question_is_sent_without_its_answer(block, call, handler, prepare):
    open_diagnostic(block)
    if prepare:
        prepare(call)
    reply = call(handler, content_ids=["c1"], session_id="s1", selected_course_id="course")

    assert reply["success"], reply
    assert reply["question"]["question"] and reply["question"]["options"]
    assert "correct_answer" not in reply["question"]
    assert "explanation" not in reply["question"]


def test_answer_and_explanation_arrive_after_submitting(call):
    start(call)
    reply = call("submit_answer", selected_answer="A")
    assert (reply["is_correct"], reply["correct_answer"], reply["explanation"]) == (False, "B", "Because B.")


@pytest.mark.parametrize("handler", ["explain_simpler", "explain_step_by_step", "concept_bridge"])
def test_explanations_are_refused_before_answering(call, backend, handler):
    start(call)
    assert call(handler)["success"] is False
    assert not any(name.startswith("support/") for name, _ in backend.calls)


# --- help is about the question just answered ---

def test_one_more_like_this_keeps_topic_and_difficulty(call, backend):
    start(call)
    call("submit_answer", selected_answer="B")
    call("similar_question")
    sent = backend.last("support/similar")
    assert (sent["topic"], sent["difficulty"]) == ("Recursion", 2)


def test_explain_simpler_is_about_the_answered_topic(call, backend):
    start(call)
    call("submit_answer", selected_answer="A")
    call("explain_simpler")
    assert backend.last("support/explain")["topic"] == "Recursion"


def test_similar_question_is_scored_under_its_own_topic(call, backend):
    start(call)
    call("submit_answer", selected_answer="B")
    call("similar_question")
    call("submit_answer", selected_answer="B")
    sent = backend.last("submit")
    assert (sent["topic"], sent["difficulty"]) == ("Recursion", 2)


def test_next_question_still_follows_the_adaptive_choice(call, backend):
    start(call)
    call("submit_answer", selected_answer="B")
    call("get_question")
    sent = backend.last("generate")
    assert (sent["topic"], sent["difficulty"]) == ("Sorting", 4)


# --- one answer per question ---

def test_submitting_twice_counts_once(block, call, backend):
    start(call)
    first = call("submit_answer", selected_answer="B")
    again = call("submit_answer", selected_answer="B")

    assert again == first
    assert (block.questions_seen, block.session_score) == (1, 1)
    assert [name for name, _ in backend.calls].count("submit") == 1


def test_answer_cannot_be_changed_after_seeing_the_result(block, call):
    start(call)
    call("submit_answer", selected_answer="A")
    assert call("submit_answer", selected_answer="B")["is_correct"] is False
    assert block.session_score == 0


def test_answer_can_be_retried_after_a_backend_failure(block, call, backend):
    start(call)
    backend.submit_reply = {"success": False, "error": "Quiz backend timed out. Please try again."}
    failed = call("submit_answer", selected_answer="B")
    assert (failed["success"], block.questions_seen) == (False, 0)
    uid = backend.last("submit")["question_uid"]

    backend.submit_reply = None
    assert call("submit_answer", selected_answer="B")["success"]
    assert backend.last("submit")["question_uid"] == uid  # lets the backend spot the retry


def test_diagnostic_answer_is_recorded_once(block, call):
    open_diagnostic(block)
    call("get_diagnostic_question")
    first = call("submit_diagnostic_answer", selected_answer="B")
    assert call("submit_diagnostic_answer", selected_answer="A") == first
    assert len(json.loads(block.diagnostic_results_json)["c1"]) == 1


def test_grade_never_exceeds_full_marks(block, call):
    start(call, count=2)
    for _ in range(2):
        call("submit_answer", selected_answer="B")
        call("submit_answer", selected_answer="B")
        call("get_question")
    grades = [c.args[2]["value"] for c in block.runtime.publish.call_args_list]
    assert grades == [1.0]


def test_student_page_loads_its_files(block):
    page = block.student_view()
    assert "aq-screen-start" in page.content


def test_learner_sees_how_and_why_mastery_changed(call, backend):
    start(call)
    backend.submit_reply = {"is_correct": True, "updated_mastery": 0.52, "mastery_change": 0.02,
                            "mastery_reason": "Because."}
    reply = call("submit_answer", selected_answer="B")
    assert (reply["mastery_change"], reply["mastery_reason"]) == (0.02, "Because.")


def test_level_in_the_topic_reaches_the_browser_with_the_question(call, backend):
    make_question = backend.question
    backend.question = lambda payload: {**make_question(payload), "topic_mastery": 0.31}
    start(call)
    assert call("get_question")["question"]["topic_mastery"] == 0.31


def test_settings_start_with_defaults_and_are_kept(call, block):
    assert block._settings() == {"answer_mode": "check", "ask_confidence": True, "appearance": "auto"}
    reply = call("save_settings", answer_mode="instant", ask_confidence=False, appearance="dark")
    assert reply == {"success": True, "settings": {
        "answer_mode": "instant", "ask_confidence": False, "appearance": "dark"}}
    assert block._settings() == reply["settings"]


def test_unknown_or_broken_settings_are_ignored(call, block):
    call("save_settings", answer_mode="hack", ask_confidence="yes", appearance="pink", extra=1)
    assert block._settings() == {"answer_mode": "check", "ask_confidence": True, "appearance": "auto"}


def test_page_gets_the_settings_and_no_outside_fonts(call, block):
    call("save_settings", answer_mode="instant")
    fragment = block.student_view()
    assert fragment.json_init_args["settings"]["answer_mode"] == "instant"
    page = fragment.content + "".join(resource.data for resource in fragment.resources)
    assert "googleapis" not in page and "jsdelivr" not in page
    assert "alert(" not in page


@pytest.mark.parametrize("handler, route, setup", [
    ("get_question", "generate", start), ("resume_session", "session/resume", None),
    ("get_diagnostic_question", "diagnostic/generate", None)])
def test_page_is_told_to_ask_again_while_a_question_is_being_written(call, block, monkeypatch, handler, route, setup):
    open_diagnostic(block)
    if setup:
        setup(call)
    question_before = block.current_question_json
    normal = block._api
    monkeypatch.setattr(block, "_api", lambda path, **kwargs: (
        {"success": False, "still_preparing": True} if path.endswith(route) else normal(path, **kwargs)))
    reply = call(handler, session_id="s1", selected_course_id="c")
    assert reply == {"success": False, "still_preparing": True}
    assert block.current_question_json == question_before


def test_first_question_after_the_starting_level_is_asked_for_like_any_other(call, block):
    open_diagnostic(block)
    assert call("finalize_session") == {"success": True, "question": None}
    assert call("get_question")["question"]["question"]


def test_page_asks_again_for_every_kind_of_question():
    page = (Path(__file__).parents[1] / "quiz/static/js/quiz.js").read_text(encoding="utf-8")
    assert page.count("askForQuestion(") == 6  # the function, its two repeats, and three callers
