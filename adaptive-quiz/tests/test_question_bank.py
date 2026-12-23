"""Checked questions are reused between learners, and never shown twice to the same one."""
import asyncio

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from app.db import mongodb
from app.models.quiz import DiagnosticGenerateRequest, GenerateRequest
from app.routers import quiz as routes
from app.services import question_bank
from scripts import fill_question_bank
from tests.test_answers import answer

RECURSION = "A recursive function calls itself. A base case stops the recursion. " * 5
SORTING = "Merge sort splits the list, sorts both halves and merges them. " * 5
COURSE = "course"


@pytest.fixture
def db(monkeypatch):
    database = AsyncMongoMockClient().adaptive_quiz
    monkeypatch.setattr(mongodb, "db", database)
    monkeypatch.setattr(routes, "_QUESTION_WORK", {})
    return database


class Writer:
    """Stands in for the AI: writes a new numbered question each time."""

    def __init__(self):
        self.written, self.extra, self.fail, self.delay = [], {"verified": True}, False, 0

    async def __call__(self, topic, difficulty, source_text, **_):
        self.written.append((topic, difficulty, source_text))
        number = len(self.written)
        await asyncio.sleep(self.delay)
        if self.fail:
            raise ValueError("every AI is busy")
        return {
            "question": f"Question {number} about {topic}?", "correct_answer": "A", "explanation": "Because.",
            "options": {"A": f"Right {number}", "B": "x", "C": "y", "D": "z"},
            "topic": topic, "difficulty": difficulty, "accepted_via_last_resort": False, **self.extra}


@pytest.fixture
def ai(monkeypatch):
    writer = Writer()
    monkeypatch.setattr(routes, "generate_question", writer)

    async def with_metadata(topic, difficulty, source_text, **_):
        return await writer(topic, difficulty, source_text), {"used_last_resort": False}
    monkeypatch.setattr(routes, "generate_question_with_metadata", with_metadata)
    return writer


async def add_lectures(db):
    for title, topic, text in (("L1", "Recursion", RECURSION), ("L2", "Sorting", SORTING)):
        await db.course_content.insert_one(
            {"course_id": COURSE, "active": True, "title": title, "topics": [topic], "source_text": text})


def ask(student="student", topic="Recursion", difficulty=2, text=RECURSION, session_id=None):
    return routes.generate(GenerateRequest(
        student_id=student, course_id=COURSE, topic=topic, difficulty=difficulty, source_text=text, session_id=session_id))


def test_second_learner_gets_the_saved_question_without_an_ai_call(db, ai):
    async def run():
        await add_lectures(db)
        first = await ask("sara")
        second = await ask("omar")
        assert first["question"] == second["question"]
        assert len(ai.written) == 1
        assert (await db.question_bank.find_one({}))["times_shown"] == 2
    asyncio.run(run())


def test_a_learner_never_gets_the_same_question_twice(db, ai):
    async def run():
        await add_lectures(db)
        for student in ("sara", "omar"):
            questions = [(await ask(student))["question"] for _ in range(6)]
            assert len(set(questions)) == 6
        assert len(ai.written) == 6  # omar was served entirely from the bank
        assert await db.seen_questions.count_documents({}) == 12
    asyncio.run(run())


def test_chosen_lectures_do_not_have_to_match(db, ai):
    """Sara chose both lectures, Omar only one. The question comes from the lecture they share."""
    async def run():
        await add_lectures(db)
        await ask("sara", text=f"{RECURSION}\n\n{SORTING}")
        await ask("omar", text=RECURSION)
        assert [text for _, _, text in ai.written] == [RECURSION]
    asyncio.run(run())


def test_questions_of_a_changed_lecture_are_not_used(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara")
        changed = RECURSION + " Tail calls were added."
        await db.course_content.update_one({"title": "L1"}, {"$set": {"source_text": changed}})
        await ask("omar", text=changed)
        assert len(ai.written) == 2
    asyncio.run(run())


def test_topic_and_difficulty_must_match(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara")
        await ask("omar", difficulty=3)
        await ask("omar", topic="Sorting", text=SORTING)
        assert len(ai.written) == 3
    asyncio.run(run())


def test_unchecked_question_is_used_once_but_not_kept(db, ai):
    async def run():
        await add_lectures(db)
        ai.extra = {"verified": False}
        assert (await ask("sara"))["question"]
        assert await db.question_bank.count_documents({}) == 0
        await ask("omar")
        assert len(ai.written) == 2
    asyncio.run(run())


def test_bank_details_and_answer_hints_stay_on_the_server(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara")
        served = await ask("omar")
        assert not {"_id", "lecture_key", "times_shown", "created_at"} & set(served)
        moved = {**served, "options": dict(zip("ABCD", reversed(served["options"].values()))), "correct_answer": "D"}
        wrong = {**served, "correct_answer": "B"}
        assert question_bank.question_hash(moved) == question_bank.question_hash(wrong) == served["question_hash"]
    asyncio.run(run())


def test_clear_error_when_the_bank_is_empty_and_no_ai_answers(db, ai):
    async def run():
        await add_lectures(db)
        ai.fail = True
        with pytest.raises(HTTPException) as error:
            await ask("sara")
        assert error.value.status_code == 503
    asyncio.run(run())


def test_bank_keeps_the_quiz_going_when_no_ai_answers(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara")
        ai.fail = True
        assert (await ask("omar"))["question"]
    asyncio.run(run())


# ── Starting level, similar questions and guided steps ─────────────────────

def test_starting_level_questions_are_shared_too(db, ai):
    async def run():
        await add_lectures(db)
        for student in ("sara", "omar"):
            await routes.diagnostic_generate(DiagnosticGenerateRequest(
                student_id=student, course_id=COURSE, question_index=0, topics=["Recursion"], source_text=RECURSION))
        assert len(ai.written) == 1
    asyncio.run(run())


def test_starting_level_skips_questions_that_broke_a_style_rule(db, ai):
    async def run():
        await add_lectures(db)
        ai.extra = {"verified": True, "accepted_via_last_resort": True}
        request = dict(course_id=COURSE, question_index=0, topics=["Recursion"], source_text=RECURSION)
        first = await routes.diagnostic_generate(DiagnosticGenerateRequest(student_id="sara", **request))
        await routes.diagnostic_generate(DiagnosticGenerateRequest(student_id="omar", **request))
        assert len(ai.written) == 2
        # Practice may use it.
        assert (await ask("omar", difficulty=first["difficulty"]))["question"]
        assert len(ai.written) == 2
    asyncio.run(run())


def test_similar_question_is_new_to_the_learner(db, ai):
    async def run():
        await add_lectures(db)
        shown = await ask("sara")
        similar = await routes.support_similar(GenerateRequest(
            student_id="sara", course_id=COURSE, topic="Recursion", difficulty=2, source_text=RECURSION))
        assert similar["question"] != shown["question"]
        assert (await ask("sara"))["question"] not in {shown["question"], similar["question"]}
    asyncio.run(run())


# ── The next question is written while the learner reads the feedback ──────

async def start_session(db, target=5):
    lecture = await db.course_content.find_one({"title": "L1"})
    state = await routes._get_state("student", COURSE, ["Recursion"])
    return await routes._create_session_history(
        student_id="student", course_id=COURSE, session_topics=["Recursion"],
        mastery_before=dict(state["topic_mastery"]), start_difficulty=2, target_questions=target,
        selected_content_ids=[str(lecture["_id"])], selected_content_titles=["L1"], selected_mode="normal_practice",
        session_origin="standard")


def test_next_question_starts_with_the_answer(db, ai):
    async def run():
        await add_lectures(db)
        session_id = await start_session(db)
        result = await routes.submit(answer(session_id))
        ai.delay = 0.05
        await asyncio.sleep(0.01)
        assert [item[:2] for item in ai.written] == [(result.next_topic, result.next_difficulty)]
        served = await ask(topic=result.next_topic, difficulty=result.next_difficulty, session_id=session_id)
        assert served["question"] == "Question 1 about Recursion?"  # waited for it instead of writing another
        assert len(ai.written) == 1
        # Pressing "try again", or a lost reply, brings back the same question.
        again = await ask(topic=result.next_topic, difficulty=result.next_difficulty, session_id=session_id)
        assert again["question"] == served["question"]
        assert len(ai.written) == 1
    asyncio.run(run())


def test_nothing_is_prepared_after_the_last_answer(db, ai):
    async def run():
        await add_lectures(db)
        await routes.submit(answer(await start_session(db, target=1)))
        await asyncio.sleep(0.01)
        assert ai.written == []
    asyncio.run(run())


def test_sending_an_answer_twice_prepares_one_question(db, ai):
    async def run():
        await add_lectures(db)
        session_id = await start_session(db)
        await routes.submit(answer(session_id))
        await routes.submit(answer(session_id))
        await asyncio.sleep(0.01)
        assert len(ai.written) == 1
    asyncio.run(run())


def test_failed_preparation_does_not_reach_the_learner(db, ai):
    async def run():
        await add_lectures(db)
        session_id = await start_session(db)
        ai.fail = True
        result = await routes.submit(answer(session_id))
        await asyncio.sleep(0.01)
        ai.fail = False
        assert (await ask(topic=result.next_topic, difficulty=result.next_difficulty, session_id=session_id))["question"]
    asyncio.run(run())


def test_slow_question_is_not_started_twice(db, ai, monkeypatch):
    """Open edX gives up after a minute. The page asks again and joins the question already being written."""
    async def run():
        await add_lectures(db)
        session_id = await start_session(db)
        monkeypatch.setattr(routes, "REPLY_WITHIN_SECONDS", 0.02)
        ai.delay = 0.05
        assert await ask(session_id=session_id) == routes.STILL_PREPARING
        await asyncio.sleep(0.05)
        assert (await ask(session_id=session_id))["question"] == "Question 1 about Recursion?"
        assert len(ai.written) == 1
    asyncio.run(run())


def test_failed_question_can_be_tried_again(db, ai):
    async def run():
        await add_lectures(db)
        session_id = await start_session(db)
        ai.fail = True
        with pytest.raises(HTTPException):
            await ask(session_id=session_id)
        ai.fail = False
        assert (await ask(session_id=session_id))["question"]
    asyncio.run(run())


def test_similar_question_is_not_the_prepared_one(db, ai):
    async def run():
        await add_lectures(db)
        session_id = await start_session(db)
        result = await routes.submit(answer(session_id))
        await asyncio.sleep(0.01)
        similar = await routes.support_similar(GenerateRequest(
            student_id="student", course_id=COURSE, topic=result.next_topic, difficulty=result.next_difficulty,
            source_text=RECURSION))
        served = await ask(topic=result.next_topic, difficulty=result.next_difficulty, session_id=session_id)
        assert served["question"] != similar["question"]
    asyncio.run(run())


def test_nearest_saved_question_when_no_ai_can_help(db, ai):
    async def run():
        await add_lectures(db)
        for difficulty in (1, 3):
            await ask("sara", difficulty=difficulty)
        ai.fail = True
        assert (await ask("omar", difficulty=4))["difficulty"] == 3
        assert (await ask("omar", difficulty=4))["difficulty"] == 1
        with pytest.raises(HTTPException):
            await ask("omar", difficulty=4)  # everything has been shown to him
    asyncio.run(run())


def test_nearest_saved_question_stays_inside_the_chosen_lectures(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara", topic="Sorting", text=SORTING)
        assert await question_bank.closest(
            student_id="omar", course_id=COURSE, topics=["Recursion", "Sorting"], difficulty=2, source_text=RECURSION) is None
        assert await question_bank.closest(
            student_id="omar", course_id=COURSE, topics=["Recursion", "Sorting"], difficulty=2,
            source_text=f"{RECURSION}\n\n{SORTING}")
    asyncio.run(run())


# ── Git challenges (the session that got stuck) ───────────────────────────

GIT_COURSE = "CSEN603"
GIT_TEXT = (
    "Git is a distributed version control system. Clone a repository, commit locally, then push or pull. "
    "Create a branch and merge it. A merge conflict happens when two changes touch the same lines. "
    "A good commit message is specific and says what changed and why. Continuous integration builds every commit. ") * 5
GIT_TOPICS = ["Local vs Remote Repository", "Commit Quality", "Merge Conflicts"]


async def start_git_challenge(db):
    lecture = await db.course_content.insert_one({
        "course_id": GIT_COURSE, "active": True, "title": "Git", "topics": GIT_TOPICS, "source_text": GIT_TEXT})
    return await routes._create_session_history(
        student_id="student", course_id=GIT_COURSE, session_topics=GIT_TOPICS,
        mastery_before={topic: 0.8 for topic in GIT_TOPICS}, start_difficulty=4, target_questions=5,
        selected_content_ids=[str(lecture.inserted_id)], selected_content_titles=["Git"], selected_mode="challenge",
        session_origin="standard")


def git_answer(session_id):
    reply = answer(session_id)
    reply.course_id, reply.topic, reply.difficulty = GIT_COURSE, GIT_TOPICS[0], 4
    return reply


def ask_git(result, session_id):
    return routes.generate(GenerateRequest(
        student_id="student", course_id=GIT_COURSE, topic=result.next_topic, difficulty=result.next_difficulty,
        source_text=GIT_TEXT, session_id=session_id))


def test_git_challenge_prepares_its_next_question_too(db, ai):
    async def run():
        session_id = await start_git_challenge(db)
        assert routes._is_git_challenge_scope(GIT_COURSE, GIT_TEXT, "challenge")
        result = await routes.submit(git_answer(session_id))
        await asyncio.sleep(0.02)
        assert len(ai.written) == 1
        assert (await ask_git(result, session_id))["question"]
        assert len(ai.written) == 1
    asyncio.run(run())


def test_git_challenge_uses_the_bank_when_one_topic_keeps_failing(db, ai):
    async def run():
        session_id = await start_git_challenge(db)
        await routes.generate(GenerateRequest(
            student_id="sara", course_id=GIT_COURSE, topic="Merge Conflicts", difficulty=3, source_text=GIT_TEXT))
        ai.fail = True
        written = len(ai.written)
        result = await routes.submit(git_answer(session_id))
        question = await ask_git(result, session_id)
        assert question["topic"] == "Merge Conflicts"
        assert len(ai.written) == written + 1  # one try, then the bank
    asyncio.run(run())


def test_git_challenge_always_ends_with_a_question(db, ai):
    async def run():
        session_id = await start_git_challenge(db)
        ai.fail = True
        result = await routes.submit(git_answer(session_id))
        assert (await ask_git(result, session_id))["question"]
    asyncio.run(run())


# ── Filling the bank in advance ────────────────────────────────────────────

def test_fill_script_starts_with_the_emptiest_topics_and_stops_at_the_limit(db, ai):
    async def run():
        await add_lectures(db)
        await ask("sara", difficulty=3)
        assert await fill_question_bank.fill(COURSE, limit=4, per_level=1, pause=0) == 4
        assert ("Sorting", 3) == ai.written[1][:2]
        assert await db.question_bank.count_documents({}) == 5
        assert await fill_question_bank.fill(COURSE, limit=50, per_level=1, pause=0) == 5
        assert (await fill_question_bank.find_gaps(COURSE, 1)) == ([], 10)
    asyncio.run(run())


def test_fill_script_stops_when_the_ai_keeps_failing(db, ai):
    async def run():
        await add_lectures(db)
        ai.fail = True
        assert await fill_question_bank.fill(COURSE, limit=50, per_level=1, pause=0) == 0
        assert len(ai.written) == 3
    asyncio.run(run())
