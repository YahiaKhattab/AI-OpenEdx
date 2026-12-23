"""Instructors can read, fix and hide saved questions, and students can report them."""
import asyncio

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.models.question_bank import QuestionEdit, QuestionReport, QuestionVisibility
from app.routers import question_bank as review
from app.routers import quiz as routes
from app.services import question_bank
from tests.test_question_bank import COURSE, RECURSION, add_lectures, ai, ask, db  # noqa: F401

FIXED = {"question": "What stops a recursion?", "correct_answer": "B", "explanation": "The base case does.",
         "options": {"A": "A loop", "B": "The base case", "C": "The stack", "D": "Nothing"}}


def listed(**filters):
    return review.list_questions(COURSE, **filters)


def send_report(question, student="sara", reason="wrong_answer"):
    return review.report_question(QuestionReport(
        student_id=student, course_id=COURSE, reason=reason, question=question))


def test_a_hidden_question_is_not_shown_to_anyone(db, ai):
    async def run():
        await add_lectures(db)
        first = await ask("sara")
        saved = (await listed())["questions"][0]
        await review.set_visibility(QuestionVisibility(question_id=saved["id"], hidden=True))
        assert (await ask("omar"))["question"] != first["question"]
        assert await question_bank.closest(student_id="lina", course_id=COURSE, topics=["Recursion"], difficulty=2,
                                           source_text=RECURSION) is not None  # Omar's new question
        hidden = await listed(status="hidden")
        assert [item["id"] for item in hidden["questions"]] == [saved["id"]] and hidden["counts"]["hidden"] == 1

        await review.set_visibility(QuestionVisibility(question_id=saved["id"], hidden=False))
        assert (await listed(status="hidden"))["total"] == 0
    asyncio.run(run())


def test_the_next_student_gets_the_corrected_question_and_the_first_one_does_not_see_it_again(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara")
        saved = (await listed())["questions"][0]
        await review.update_question(QuestionEdit(question_id=saved["id"], **FIXED))
        shown = await ask("omar")
        assert {name: shown[name] for name in FIXED} == FIXED
        assert len(ai.written) == 1
        assert (await ask("sara"))["question"] != FIXED["question"]
        assert next(item for item in (await listed())["questions"] if item["id"] == saved["id"])["edited"]
    asyncio.run(run())


@pytest.mark.parametrize("wrong", [
    {"options": {**FIXED["options"], "C": "  "}},
    {"options": {**FIXED["options"], "C": "a LOOP"}},
    {"options": {"A": "x", "B": "y"}},
    {"correct_answer": "E"},
    {"question": ""},
])
def test_an_incomplete_correction_is_refused(wrong):
    with pytest.raises(ValidationError):
        QuestionEdit(question_id="x", **{**FIXED, **wrong})


def test_a_missing_question_is_reported_as_missing(db):
    for action in (review.update_question(QuestionEdit(question_id="gone", **FIXED)),
                   review.set_visibility(QuestionVisibility(question_id="gone", hidden=True))):
        with pytest.raises(HTTPException) as error:
            asyncio.run(action)
        assert error.value.status_code == 404


def test_reports_are_counted_once_per_student_and_come_first(db, ai):
    async def run():
        await add_lectures(db)
        question = await ask("sara")
        await ask("sara")
        await send_report(question)
        await send_report(question, reason="unclear")  # a changed mind, not a second report
        await send_report(question, student="omar")
        page = await listed()
        assert page["counts"] == {"all": 2, "reported": 1, "hidden": 0}
        assert page["questions"][0]["question"] == question["question"]
        assert sorted(page["questions"][0]["reports"]) == ["unclear", "wrong_answer"]
        assert "sara" not in str(page) and "omar" not in str(page)

        await review.resolve_reports(review.QuestionId(question_id=page["questions"][0]["id"]))
        assert (await listed(status="reported"))["total"] == 0
    asyncio.run(run())


def test_a_correction_settles_the_reports(db, ai):
    async def run():
        await add_lectures(db)
        await send_report(await ask("sara"))
        saved = (await listed())["questions"][0]
        await review.update_question(QuestionEdit(question_id=saved["id"], **FIXED))
        assert (await listed())["questions"][0]["reports"] == []
    asyncio.run(run())


def test_a_reported_question_that_was_never_saved_reaches_the_instructor_but_no_student(db, ai):
    async def run():
        await add_lectures(db)
        ai.extra = {"verified": False}
        question = await ask("sara")
        assert (await listed())["total"] == 0
        await send_report(question)
        page = await listed()
        assert page["questions"][0]["hidden"] and page["questions"][0]["reports"] == ["wrong_answer"]
        assert (await ask("omar"))["question"] != question["question"]
    asyncio.run(run())


def test_filters_and_pages(db, ai):
    async def run():
        await add_lectures(db)
        for number in range(12):
            await ask(f"student-{number}-a", difficulty=2)
            await db.question_bank.update_many({}, {"$set": {"difficulty": 5}})  # so the next one is new
        await ask("omar", topic="Sorting", text=(await db.course_content.find_one({"title": "L2"}))["source_text"])
        first, last = await listed(), await listed(page=99)
        assert (first["total"], first["pages"], len(first["questions"])) == (13, 2, 10)
        assert last["page"] == 2 and len(last["questions"]) == 3
        lecture = str((await db.course_content.find_one({"title": "L2"}))["_id"])
        assert [item["topic"] for item in (await listed(lecture_id=lecture))["questions"]] == ["Sorting"]
        assert first["lectures"][lecture] == 1
        assert (await listed(search="about sort"))["total"] == 1
        assert (await listed(search="(.*"))["total"] == 0
        assert (await listed(lecture_id="unknown"))["total"] == 0
    asyncio.run(run())


def test_questions_about_an_old_lecture_text_are_not_listed(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara")
        await db.course_content.update_one({"title": "L1"}, {"$set": {"source_text": "A new text."}})
        assert (await listed())["total"] == 0
    asyncio.run(run())


def test_a_lecture_can_be_added_while_every_ai_is_busy(monkeypatch):
    async def busy(_):
        raise ValueError("every AI is busy")
    monkeypatch.setattr(routes, "extract_content_metadata", busy)
    reply = asyncio.run(routes.parse_content({"raw_text": RECURSION}))
    assert reply["ai_failed"] and reply["extracted"]["topics"] == []
    assert reply["extracted"]["source_text"] == RECURSION.strip()
