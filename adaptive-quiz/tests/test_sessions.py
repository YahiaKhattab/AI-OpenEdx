"""A whole session over HTTP, the way the XBlock uses the backend: start, answer, get help, come back later."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.config import BACKEND_SECRET
from app.main import app
from app.routers import support
from app.security import SECRET_HEADER

TEXT = "A recursive function calls itself. A base case stops the recursion. " * 5
LEARNER = {"student_id": "sara", "course_id": "ALG"}


class Backend:
    def __init__(self, db):
        self.db = db
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://backend/api/quiz",
            headers={SECRET_HEADER: BACKEND_SECRET})

    async def get(self, path, status=200):
        return self._read(await self.client.get(path), status)

    async def post(self, path, status=200, **body):
        return self._read(await self.client.post(path, json=body), status)

    @staticmethod
    def _read(reply, status):
        assert reply.status_code == status, reply.text
        return reply.json()

    async def add_lecture(self, title="Recursion", topics=("Recursion", "Base Case")):
        await self.post("/content/add", course_id="ALG", course_name="Algorithms", week=1, content_type="lecture",
                        title=title, topics=list(topics), source_text=TEXT)
        items = (await self.get("/content/ALG"))["items"]
        return next(item["id"] for item in items if item["title"] == title)

    async def start(self, lecture, status=200, step="start", **options):
        body = {**LEARNER, "content_ids": [lecture], "question_count": 3, **options}
        if step == "start":
            body |= {"topic": "", "source_text": ""}
        return await self.post(f"/session/{step}", status, **body)

    async def find_starting_level(self, item, correct=True):
        results = []
        for index in range(item["diagnostic_target_questions"]):
            question = await self.post("/diagnostic/generate", **LEARNER, question_index=index, topics=item["topics"],
                                       source_text=item["source_text"], results_so_far=results)
            results.append({"difficulty": question["difficulty"], "topic": question["topic"],
                            "correct": correct, "time_ms": 9000})
        return await self.post("/diagnostic/complete", **LEARNER, content_id=item["content_id"],
                               source_version=item["source_version"], topics=item["topics"], results=results)

    async def new_session(self, lecture, correct=True, **options):
        for item in (await self.start(lecture)).get("diagnostic_items", []):
            await self.find_starting_level(item, correct)
        return await self.start(lecture, step="finalize", **options)

    async def question(self, session, topic=None, difficulty=None):
        return await self.post("/generate", **LEARNER, session_id=session["session_id"], source_text=TEXT,
                               topic=topic or session["topics"][0],
                               difficulty=difficulty or session["current_difficulty"])

    async def answer(self, session, question, correct=True, **details):
        key = question["correct_answer"]
        return await self.post("/submit", **{
            **LEARNER, "session_id": session["session_id"], "question_uid": question["question"],
            "question_id": question["question"], "question_text": question["question"],
            "options": question["options"], "explanation": question["explanation"],
            "selected_answer": key if correct else "D", "correct_answer": key,
            "topic": question["topic"], "difficulty": question["difficulty"], "time_spent_ms": 15000, **details})

    async def play(self, session, answers):
        """Answer one question per value and return the last reply."""
        question, reply = await self.question(session), None
        for number, correct in enumerate(answers, 1):
            reply = await self.answer(session, question, correct)
            if number < len(answers):
                question = await self.question(session, reply["next_topic"], reply["next_difficulty"])
        return reply


@pytest.fixture
def backend(db, ai):
    return Backend(db)


def run(test):
    return asyncio.run(test)


# ---------- starting


def test_a_new_lecture_asks_for_the_starting_level_once(backend):
    async def check():
        lecture = await backend.add_lecture()
        first = await backend.start(lecture)
        assert first["diagnostic_needed"] and "session_id" not in first
        await backend.find_starting_level(first["diagnostic_items"][0])
        second = await backend.start(lecture)
        assert not second["diagnostic_needed"] and second["session_id"]
    run(check())


@pytest.mark.parametrize("ask_again", [True, False])
def test_the_instructor_decides_if_a_changed_lecture_is_asked_again(backend, ask_again):
    async def check():
        lecture = await backend.add_lecture()
        await backend.new_session(lecture)
        await backend.post("/content/update", content_id=lecture, course_id="ALG", course_name="Algorithms", week=1,
                           title="Recursion", topics=["Recursion"], source_text=TEXT, require_reassessment=ask_again)
        assert (await backend.start(lecture))["diagnostic_needed"] is ask_again
    run(check())


def test_a_session_needs_a_lecture_and_a_starting_level(backend):
    async def check():
        lecture = await backend.add_lecture()
        await backend.start(lecture, status=422, step="finalize")
        await backend.start(lecture, status=422, content_ids=[])
        await backend.start("0" * 24, status=404)
        await backend.start("not an id", status=404, step="finalize")
        assert await backend.db.student_session_history.count_documents({}) == 0
    run(check())


def test_the_starting_level_sets_the_first_difficulty(backend):
    async def check():
        lecture = await backend.add_lecture()
        weak = await backend.new_session(lecture, correct=False)
        assert weak["current_difficulty"] == 1
        assert all(level < 0.5 for level in weak["topic_mastery"].values())
    run(check())


def test_challenge_mode_opens_for_strong_learners_only(backend):
    async def check():
        lecture = await backend.add_lecture()
        refused = await backend.start(lecture, mode="challenge")
        assert refused["error"] == "challenge_not_ready"
        await backend.new_session(lecture)
        await backend.db.student_states.update_one(
            {"student_id": "sara"}, {"$set": {"topic_mastery": {"Recursion": 0.9, "Base Case": 0.8}}})
        assert (await backend.start(lecture, mode="challenge"))["session_id"]
    run(check())


def test_a_follow_up_stays_on_the_chosen_topic(backend):
    async def check():
        lecture = await backend.add_lecture()
        await backend.new_session(lecture)
        follow_up = await backend.start(
            lecture, mode="weakness_review", focus_topics=["Base Case"], session_origin="followup")
        assert follow_up["topics"] == ["Base Case"]
        assert (await backend.db.student_states.find_one({}))["current_focus_topic"] == "Base Case"
        unknown = await backend.start(lecture, focus_topics=["Something else"])
        assert set(unknown["topics"]) == {"Recursion", "Base Case"}
    run(check())


# ---------- finishing and coming back


def test_the_last_answer_brings_the_results(backend):
    async def check():
        session = await backend.new_session(await backend.add_lecture())
        last = await backend.play(session, [True, False, True])
        assert last["session_complete"] and last["recommendation_title"]
        assert last["session_accuracy"] == pytest.approx(2 / 3, abs=0.01)

        listed = (await backend.get("/sessions/sara/ALG?include_questions=true"))["sessions"]
        assert [entry["session_id"] for entry in listed] == [session["session_id"]]
        detail = (await backend.get(f"/session/sara/ALG/{session['session_id']}"))["session"]
        assert len(detail["question_log"]) == 3
    run(check())


def test_an_unfinished_session_continues_where_it_stopped(backend):
    async def check():
        session = await backend.new_session(await backend.add_lecture())
        first = await backend.answer(session, await backend.question(session))
        waiting = await backend.question(session, first["next_topic"], first["next_difficulty"])

        found = (await backend.get("/session-resumable/sara/ALG"))["session"]
        assert (found["session_id"], found["questions_answered"]) == (session["session_id"], 1)
        resumed = await backend.post("/session/resume", **LEARNER, session_id=session["session_id"])
        assert resumed["question"]["question"] == waiting["question"]
    run(check())


@pytest.mark.parametrize("change", ["finished", "retired", "too old", "lecture switched off", "someone else's"])
def test_some_sessions_cannot_be_continued(backend, change):
    async def check():
        lecture = await backend.add_lecture()
        session = await backend.new_session(lecture)
        learner, status = dict(LEARNER), 404
        if change == "finished":
            await backend.play(session, [True, True, True])
        elif change == "retired":
            await backend.post("/session/retire", **LEARNER, session_id=session["session_id"])
        elif change == "too old":
            started = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
            await backend.db.student_session_history.update_one({}, {"$set": {"started_at": started}})
        elif change == "lecture switched off":
            await backend.post("/content/toggle", content_id=lecture, active=False)
            status = 409
        else:
            learner["student_id"] = "omar"
        assert (await backend.get(f"/session-resumable/{learner['student_id']}/ALG"))["session"] is None
        await backend.post("/session/resume", status, **learner, session_id=session["session_id"])
    run(check())


# ---------- guided steps


@pytest.fixture
def helper(monkeypatch):
    """Stands in for the AI that explains."""
    async def example(**_):
        return {"intro_text": "Look at this one.", "worked_steps": ["One", "Two"], "tempting_note": None}

    async def explanation(**_):
        return "A short reminder."
    monkeypatch.setattr(support, "generate_worked_example_support", example)
    monkeypatch.setattr(support, "generate_simple_explanation", explanation)


async def stuck(backend):
    """A learner who thought for a long time and was still wrong."""
    session = await backend.new_session(await backend.add_lecture())
    question = await backend.question(session)
    reply = await backend.answer(session, question, correct=False, time_spent_ms=95000)
    request = {**LEARNER, "session_id": session["session_id"], "question_text": question["question"],
               "explanation": question["explanation"], "topic": question["topic"],
               "difficulty": question["difficulty"], "source_text": TEXT}
    return session, reply, request


def test_guided_steps_do_not_count_as_an_answer(backend, helper):
    async def check():
        session, reply, request = await stuck(backend)
        assert reply["recovery_step_available"]
        example = (await backend.post("/support/recovery/start", **request))["worked_example_primer"]
        assert example["question_text"] and example["question_text"] != request["question_text"]

        practice = (await backend.post("/support/recovery/practice", **request))["question"]
        assert practice["question"] not in (request["question_text"], example["question_text"])
        before = await backend.db.student_states.find_one({})
        result = await backend.post("/support/recovery/submit", **{
            **LEARNER, "session_id": session["session_id"], "question_id": "practice", "topic": request["topic"],
            "difficulty": 1, "selected_answer": "A", "correct_answer": "A", "time_spent_ms": 9000})
        assert result["recovery_outcome"] == "recovered"

        after = await backend.db.student_states.find_one({})
        assert after["topic_mastery"] == before["topic_mastery"]
        saved = await backend.db.student_session_history.find_one({})
        assert saved["questions_answered"] == 1 and len(saved["question_log"]) == 2
        assert saved["question_log"][0]["worked_example_primer_choice"] == "practice_one_yourself"
    run(check())


def test_the_example_works_without_an_ai(backend, monkeypatch):
    async def busy(**_):
        raise ValueError("every AI is busy")
    monkeypatch.setattr(support, "generate_worked_example_support", busy)

    async def check():
        _, _, request = await stuck(backend)
        example = (await backend.post("/support/recovery/start", **request))["worked_example_primer"]
        assert example["worked_steps"]
    run(check())


def test_guided_steps_have_an_order(backend, helper):
    async def check():
        _, _, request = await stuck(backend)
        await backend.post("/support/recovery/practice", 409, **request)  # before the example
        await backend.post("/support/recovery/start", 409, **{**request, "topic": "Another topic"})
        await backend.post("/support/recovery/decline", **LEARNER, session_id=request["session_id"], topic=request["topic"])
        await backend.post("/support/recovery/start", 409, **request)  # after "no, thanks"
    run(check())


# ---------- mistakes and lectures


def test_mistakes_are_listed_with_their_lecture(backend):
    async def check():
        assert not (await backend.get("/mistake-journal/sara/ALG"))["groups"]
        session = await backend.new_session(await backend.add_lecture())
        await backend.play(session, [False, True, True])
        groups = (await backend.get("/mistake-journal/sara/ALG"))["groups"]
        assert [(group["lecture_title"], group["mistake_count"]) for group in groups] == [("Recursion", 1)]

        topic = groups[0]["topics"][0]["topic"]
        page = f"/mistake-journal/review/sara/ALG?lecture_key={groups[0]['lecture_key']}&topic="
        entries = (await backend.get(page + topic))["entries"]
        assert len(entries) == 1 and entries[0]["selected_answer"] == "D"
        await backend.get(page + "Unknown", status=404)
    run(check())


def test_wrong_lecture_requests_are_refused(backend):
    async def check():
        lecture = await backend.add_lecture()
        for wrong, status in (("not an id", 400), ("0" * 24, 404)):
            await backend.get(f"/content/item/{wrong}", status)
            await backend.post("/content/toggle", status, content_id=wrong, active=False)
        await backend.post("/content/add", 422, course_id="ALG", course_name=" ", week=1, content_type="lecture",
                           title="No course name", topics=[], source_text=TEXT)
        await backend.post("/content/parse", 422, raw_text="too short")
        await backend.post("/content/toggle", content_id=lecture, active=False)
        assert (await backend.get("/content/ALG"))["items"] == []
        assert len((await backend.get("/content/ALG?include_inactive=true"))["items"]) == 1
    run(check())
