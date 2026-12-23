"""Only course staff may use the handlers that show answers or change lectures."""
from unittest.mock import Mock

import pytest

from quiz.quiz import USER_IS_STAFF, AdaptiveQuizXBlock

AUTHOR_HANDLERS = [
    "studio_submit", "parse_pdf", "save_content_item", "update_content_item", "toggle_content_item",
    "get_content_item_studio", "list_content_studio", "list_bank_questions", "update_bank_question",
    "set_bank_question_visibility", "resolve_bank_reports",
]


def in_lms(block, staff):
    """The LMS says whether the person is course staff."""
    users = Mock(get_current_user=lambda: Mock(opt_attrs={} if staff is None else {USER_IS_STAFF: staff}))
    block.runtime.service = lambda _, name: {"user": users}.get(name)


def in_studio(block, can_write):
    """Studio has a permission service instead, and does not say who is staff."""
    services = {"studio_user_permissions": Mock(can_write=lambda course: can_write),
                "user": Mock(get_current_user=lambda: Mock(opt_attrs={USER_IS_STAFF: False}))}
    block.runtime.service = lambda _, name: services.get(name)


@pytest.mark.parametrize("handler", AUTHOR_HANDLERS)
@pytest.mark.parametrize("place, allowed", [(in_lms, False), (in_lms, None), (in_studio, False)])
def test_students_are_refused(block, backend, call, handler, place, allowed):
    place(block, allowed)
    block.backend_url = "http://right"
    reply = call(handler, content_id="1", raw_text="x" * 60, backend_url="http://wrong")
    assert reply == {"success": False, "error": "Only course staff can do this."}
    assert backend.calls == [] and block.backend_url == "http://right"


@pytest.mark.parametrize("place", [in_lms, in_studio])
def test_staff_are_let_in(block, backend, call, place):
    place(block, True)
    assert call("list_bank_questions", status="reported", page=2)["success"]
    assert backend.calls[-1][0] == "bank/demo_course_01?status=reported&page=2"


def test_refused_when_open_edx_offers_no_user_information(block, call):
    block.runtime.service = lambda _, name: None
    assert not call("list_bank_questions")["success"]


def test_no_new_author_handler_is_left_unguarded():
    """Everything else is for students. A new handler has to be added to one of the two lists."""
    student = {
        "save_settings", "start_session", "get_resumable_session", "retire_resumable_session", "resume_session",
        "get_question", "get_diagnostic_question", "submit_diagnostic_answer", "complete_diagnostic_item",
        "finalize_session", "submit_answer", "explain_simpler", "explain_step_by_step", "concept_bridge",
        "similar_question", "start_recovery_step", "practice_recovery_step", "decline_recovery_step",
        "submit_recovery_answer", "get_progress", "get_content", "get_courses", "get_session_history",
        "get_session_detail", "get_mistake_journal", "get_mistake_review", "report_question"}
    handlers = {name for name in vars(AdaptiveQuizXBlock) if getattr(getattr(AdaptiveQuizXBlock, name), "_is_xblock_handler", False)}
    assert handlers == student | set(AUTHOR_HANDLERS)


def test_a_student_can_report_a_question_only_after_answering_it(call, backend):
    call("start_session", content_ids=["1"], question_count=3)
    call("get_question")
    assert not call("report_question", reason="wrong_answer")["success"]
    call("submit_answer", selected_answer="A")
    assert call("report_question", reason="wrong_answer")["success"]
    sent = backend.last("bank/report")
    assert sent["student_id"] == "anon" and sent["reason"] == "wrong_answer"
    assert sent["question"]["correct_answer"] == "B" and sent["question"]["topic"]


def test_the_studio_page_looks_like_the_quiz_but_stays_apart_from_it(block):
    page = block.studio_view()
    styles = "".join(resource.data for resource in page.resources if resource.mimetype == "text/css")
    assert "#aq-studio" in styles and "#aq-root" not in styles
    assert page.js_init_fn == "AdaptiveQuizStudio" and page.json_init_args["course_id"] == "demo_course_01"


def test_the_first_problem_with_a_correction_is_shown_in_plain_words(monkeypatch, block):
    reply = Mock(status_code=422, text="", json=lambda: {"detail": [{"msg": "Value error, Two options are the same."}]})
    monkeypatch.setattr("quiz.quiz.requests.post", lambda *_, **__: reply)
    assert AdaptiveQuizXBlock._api(block, "/x", return_error_payload=True)["error"] == "Two options are the same."
