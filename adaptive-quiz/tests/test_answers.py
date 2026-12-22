"""Submitting answers: each question counts once, and only for real topics."""
import asyncio
import json

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from app.db import mongodb
from app.models.quiz import SubmitRequest
from app.routers import quiz as routes
from app.services import ai_engine

TOPICS = ["Recursion", "Sorting"]


@pytest.fixture
def db(monkeypatch):
    database = AsyncMongoMockClient().adaptive_quiz
    monkeypatch.setattr(mongodb, "db", database)
    return database


async def new_session(target=2):
    state = await routes._get_state("student", "course", TOPICS)
    session_id = await routes._create_session_history(
        student_id="student", course_id="course", session_topics=TOPICS,
        mastery_before=dict(state["topic_mastery"]), start_difficulty=2, target_questions=target,
        selected_content_ids=[], selected_content_titles=[], selected_mode="normal_practice",
        session_origin="standard")
    return session_id


def answer(session_id, uid="q1", selected="A", topic="Recursion", **extra):
    return SubmitRequest(**{
        "student_id": "student", "course_id": "course", "session_id": session_id, "question_uid": uid,
        "question_id": "Q?", "question_text": "Q?", "options": {"A": "1", "B": "2"}, "selected_answer": selected,
        "correct_answer": "A", "topic": topic, "difficulty": 2, "time_spent_ms": 15000, **extra})


async def saved(db, session_id):
    return (await db.student_states.find_one({"student_id": "student"}),
            await db.student_session_history.find_one({"session_id": session_id}))


def test_repeating_a_submission_changes_nothing(db):
    async def run():
        session_id = await new_session()
        first = await routes.submit(answer(session_id, selected="B", time_spent_ms=95000))
        before = await saved(db, session_id)
        again = await routes.submit(answer(session_id, selected="B", time_spent_ms=95000))
        assert again == first
        assert first.recovery_step_available  # the recovery offer survives the retry
        assert await saved(db, session_id) == before
    asyncio.run(run())


def test_a_retry_cannot_change_the_answer(db):
    async def run():
        session_id = await new_session()
        await routes.submit(answer(session_id, selected="B"))
        assert (await routes.submit(answer(session_id, selected="A"))).is_correct is False
    asyncio.run(run())


def test_simultaneous_submissions_count_once(db):
    async def run():
        session_id = await new_session()
        await asyncio.gather(*(routes.submit(answer(session_id)) for _ in range(5)))
        state, session = await saved(db, session_id)
        assert (session["questions_answered"], state["total_answers"]) == (1, 1)
    asyncio.run(run())


def test_repeating_the_last_answer_returns_the_same_summary(db):
    async def run():
        session_id = await new_session(target=1)
        first = await routes.submit(answer(session_id))
        before = await saved(db, session_id)
        assert first.session_complete and first.recommendation_title
        assert await routes.submit(answer(session_id)) == first
        assert await saved(db, session_id) == before
    asyncio.run(run())


def test_a_finished_session_takes_no_more_answers(db):
    async def run():
        session_id = await new_session(target=1)
        await routes.submit(answer(session_id))
        before = await saved(db, session_id)
        with pytest.raises(HTTPException) as error:
            await routes.submit(answer(session_id, uid="q2"))
        assert error.value.status_code == 409
        assert await saved(db, session_id) == before
    asyncio.run(run())


def test_unknown_topics_are_not_added_to_a_learners_progress(db):
    async def run():
        session_id = await new_session()
        with pytest.raises(HTTPException) as error:
            await routes.submit(answer(session_id, topic="Invented"))
        assert error.value.status_code == 422
        state, _ = await saved(db, session_id)
        assert "Invented" not in state["topic_mastery"]
    asyncio.run(run())


def test_answers_without_a_question_uid_still_work(db):
    """A question that was already on screen during the upgrade has no uid."""
    async def run():
        session_id = await new_session()
        for _ in range(2):
            await routes.submit(answer(session_id, uid=None))
        _, session = await saved(db, session_id)
        assert session["questions_answered"] == 2
    asyncio.run(run())


def test_question_keeps_the_requested_topic_and_difficulty(providers):
    """AI models reword topics. A reworded topic would be tracked as a new one."""
    providers.reply("first-model", content=json.dumps({
        "question": "What stops a recursive function from calling itself?",
        "options": {"A": "A base case", "B": "A loop", "C": "The heap", "D": "A flag"},
        "correct_answer": "A", "explanation": "The base case stops it.",
        "topic": "recursion (base cases)", "difficulty": "easy"}))
    question = asyncio.run(ai_engine.generate_question("Recursion", 2, "A base case stops recursion. " * 20))
    assert (question["topic"], question["difficulty"]) == ("Recursion", 2)


@pytest.mark.parametrize("rule, expected", [("calibrated", 0.5793), ("thesis", 0.5075)])
def test_submit_uses_the_configured_mastery_rule_and_the_question_difficulty(db, monkeypatch, rule, expected):
    monkeypatch.setattr(routes, "MASTERY_RULE", rule)

    async def run():
        session_id = await new_session()
        reply = await routes.submit(answer(session_id, difficulty=5))
        assert reply.updated_mastery == pytest.approx(expected, abs=1e-4)
    asyncio.run(run())


def test_every_answer_reports_how_mastery_changed_and_why(db):
    async def run():
        session_id = await new_session()
        right = await routes.submit(answer(session_id, difficulty=5))
        assert right.mastery_change == pytest.approx(right.updated_mastery - 0.5, abs=1e-4)
        assert right.mastery_change > 0 and right.mastery_reason

        wrong = await routes.submit(answer(session_id, uid="q2", selected="B", difficulty=1))
        assert wrong.mastery_change == pytest.approx(wrong.updated_mastery - right.updated_mastery, abs=1e-4)
        assert wrong.mastery_change < 0 and wrong.mastery_reason != right.mastery_reason

        _, session = await saved(db, session_id)
        assert [entry["mastery_change"] for entry in session["question_log"]] == [
            right.mastery_change, wrong.mastery_change]
    asyncio.run(run())


def test_indexes_cover_the_frequent_lookups(db):
    asyncio.run(mongodb.ensure_indexes())

    async def keys(collection):
        return {tuple(field for field, _ in index["key"])
                for index in (await db[collection].index_information()).values()}

    assert ("student_id", "course_id") in asyncio.run(keys("student_states"))
    assert ("session_id",) in asyncio.run(keys("student_session_history"))
    assert ("student_id", "course_id", "started_at") in asyncio.run(keys("student_session_history"))
    assert ("course_id", "active") in asyncio.run(keys("course_content"))
    assert ("expires_at",) in asyncio.run(keys("questions_cache"))


def test_every_question_is_sent_with_the_learners_level_in_its_topic(db, monkeypatch):
    async def next_question(req):
        return {"question": "?", "topic": req.topic, "difficulty": 1}
    monkeypatch.setattr(routes, "_next_question", next_question)

    async def similar(**kwargs):
        return {"question": "?", "topic": kwargs["topic"], "difficulty": 1}
    monkeypatch.setattr(routes, "generate_question", similar)

    async def run():
        session_id = await new_session()
        changed = await routes.submit(answer(session_id, difficulty=5))
        for topic, level in (("Recursion", changed.updated_mastery), ("Never seen", 0.5)):
            request = routes.GenerateRequest(student_id="student", course_id="course", topic=topic, source_text="x")
            for route in (routes.generate, routes.support_similar):
                assert (await route(request))["topic_mastery"] == pytest.approx(level)
    asyncio.run(run())
