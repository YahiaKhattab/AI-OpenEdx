"""The next question of a session, prepared as a background job."""
import asyncio
import logging
from uuid import uuid4

from fastapi import HTTPException

from app.models.quiz import GenerateRequest
from app.services import question_bank
from app.courses.csen603.course import is_csen603_git_workflow_scope
from app.services.common import dedupe_keep_order
from app.courses.csen603.git_challenge import (
    apply_git_challenge_runtime_guard,
    build_git_template_fallback_question,
    git_challenge_fallback_topics,
    git_challenge_next_question_position,
    is_git_challenge_scope,
)
from app.services.lectures import resolve_content_scope
from app.services.question_variety import (
    recent_concept_focuses_from_question_log,
    recent_question_families_from_question_log,
)
from app.services.question_writer import bank_question, write_question
from app.services.session_history import load_active_session_doc

logger = logging.getLogger(__name__)
# Questions being found or written, by learner and session. Open edX's web server gives up on a
# request after about 60 seconds, so a slow question outlives the request that asked for it:
# the reply says "still preparing", the page asks again, and it gets this same question.
QUESTION_WORK: dict[tuple, tuple[tuple, asyncio.Task]] = {}
QUESTION_WORK_LIMIT = 500
REPLY_WITHIN_SECONDS = 40
STILL_PREPARING = {"success": False, "still_preparing": True}
GIT_OPENING_CHALLENGE_MAX_LIVE_ATTEMPTS = 1
GIT_CHALLENGE_LIVE_PROVIDER_ATTEMPT_BUDGET = 6


def _question_request(
    *,
    student_id: str,
    course_id: str,
    topic: str,
    source_text: str,
    session_doc: dict | None,
    mode: str,
    target_questions: int,
) -> dict:
    """What every question of this session has in common, including what came just before."""
    question_log = (session_doc or {}).get("question_log") or []
    git_workflow_scope = is_csen603_git_workflow_scope(course_id, topic, source_text)
    return {
        "student_id": student_id,
        "course_id": course_id,
        "source_text": source_text,
        "recent_concepts": recent_concept_focuses_from_question_log(question_log),
        "recent_families": (
            recent_question_families_from_question_log(question_log, course_id=course_id)
            if git_workflow_scope else []
        ),
        "target_questions": target_questions,
        "mode": mode,
        "git_workflow_scope": git_workflow_scope,
    }


def question_work(slot: tuple, request: tuple, work) -> asyncio.Task:
    """The running or finished job for this request. A failed one is started again."""
    known_request, task = QUESTION_WORK.get(slot) or (None, None)
    has_failed = task is not None and task.done() and (task.cancelled() or task.exception() is not None)
    if known_request == request and not has_failed:
        return task

    async def run():
        try:
            return await work()
        except Exception as error:
            logger.warning("[NEXT] No question request=%s error=%s", request, str(error)[:300])
            raise

    task = asyncio.create_task(run())
    # Reading the error here keeps Python from reporting it again when nobody asks for the result.
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    QUESTION_WORK.pop(slot, None)
    QUESTION_WORK[slot] = (request, task)
    if len(QUESTION_WORK) > QUESTION_WORK_LIMIT:  # sessions that were left unfinished
        QUESTION_WORK.pop(next(iter(QUESTION_WORK)))
    return task


async def question_or_wait(task: asyncio.Task) -> dict:
    """The finished question, or STILL_PREPARING when it needs more time than a request has."""
    await asyncio.wait({task}, timeout=REPLY_WITHIN_SECONDS)
    if not task.done():
        return dict(STILL_PREPARING)
    try:
        return dict(task.result())
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error))


async def _next_session_question(
    *,
    student_id: str,
    course_id: str,
    session_doc: dict | None,
    topic: str,
    difficulty: int,
    source_text: str,
    mode: str,
    target_questions: int,
) -> dict:
    """The next question for a session: from the bank, or new, or the closest one the bank has."""
    question_log = (session_doc or {}).get("question_log") or []
    session_topics = (session_doc or {}).get("session_topics") or [topic]
    request = _question_request(
        student_id=student_id,
        course_id=course_id,
        topic=topic,
        source_text=source_text,
        session_doc=session_doc,
        mode=mode,
        target_questions=target_questions,
    )
    git_challenge = is_git_challenge_scope(course_id, source_text, mode)
    topic, difficulty = apply_git_challenge_runtime_guard(
        topic=topic,
        difficulty=int(difficulty),
        course_id=course_id,
        source_text=source_text,
        mode=mode,
        recent_concepts=request["recent_concepts"],
        recent_families=request["recent_families"],
        session_topics=session_topics,
        question_log=question_log,
    )

    async def write(new_topic: str, new_difficulty: int, allow_dedupe_relaxation: bool = True) -> dict | None:
        logger.info("[NEXT] Writing topic=%s difficulty=%s", new_topic, new_difficulty)
        try:
            return await write_question(
                **request,
                topic=new_topic,
                difficulty=new_difficulty,
                max_live_attempts=GIT_OPENING_CHALLENGE_MAX_LIVE_ATTEMPTS if git_challenge else None,
                max_provider_model_attempts=GIT_CHALLENGE_LIVE_PROVIDER_ATTEMPT_BUDGET if git_challenge else None,
                allow_dedupe_relaxation=allow_dedupe_relaxation,
                question_position=git_challenge_next_question_position(session_doc),
            )
        except ValueError as error:
            logger.warning("[NEXT] Not written topic=%s difficulty=%s error=%s", new_topic, new_difficulty, str(error)[:200])
            return None

    async def from_another_git_topic() -> dict | None:
        for other_topic in git_challenge_fallback_topics(session_topics, topic, source_text, question_log):
            question = await write(other_topic, min(difficulty, 4), False)
            if question:
                return question
        return await write(topic, 3)

    async def from_git_template() -> dict | None:
        try:
            return build_git_template_fallback_question(
                topic,
                difficulty,
                source_text=source_text,
                session_topics=session_topics,
                excluded_hashes=list(await question_bank.seen_hashes(student_id, course_id, topic)),
            )
        except ValueError:
            return None

    question = (
        await bank_question(topic=topic, difficulty=difficulty, **request)
        or await write(topic, difficulty, not git_challenge)
        or await question_bank.closest(
            student_id=student_id,
            course_id=course_id,
            topics=dedupe_keep_order([topic, *session_topics]),
            difficulty=difficulty,
            source_text=source_text,
        )
    )
    if question is None and git_challenge:
        question = await from_another_git_topic() or await from_git_template()
    if question is None:
        raise ValueError("No AI could write a usable question just now.")

    await question_bank.mark_seen(question, student_id=student_id, course_id=course_id)
    logger.info("[NEXT] Ready topic=%s difficulty=%s", question.get("topic"), question.get("difficulty"))
    return question


def prepare_next_question(*, student_id: str, course_id: str, session_doc: dict, topic: str, difficulty: int) -> None:
    """Start on the next question now, while the learner reads the feedback."""
    async def work() -> dict:
        scope = await resolve_content_scope(course_id, session_doc.get("selected_content_ids"))
        return await _next_session_question(
            student_id=student_id,
            course_id=course_id,
            session_doc=session_doc,
            topic=topic,
            difficulty=difficulty,
            source_text=scope["source_text"],
            mode=str(session_doc.get("selected_mode") or "normal_practice"),
            target_questions=int(session_doc.get("target_questions") or 10),
        )

    slot = (student_id, str(session_doc["session_id"]))
    QUESTION_WORK.pop(slot, None)  # the last question has been answered
    question_work(slot, (topic, int(difficulty)), work)


async def next_question(req: GenerateRequest) -> dict:
    session_doc = await load_active_session_doc(req.student_id, req.course_id, req.session_id)

    async def work() -> dict:
        return await _next_session_question(
            student_id=req.student_id,
            course_id=req.course_id,
            session_doc=session_doc,
            topic=req.topic,
            difficulty=req.difficulty,
            source_text=req.source_text,
            mode=str((session_doc or {}).get("selected_mode") or req.mode or "normal_practice"),
            target_questions=int((session_doc or {}).get("target_questions") or req.question_count or 10),
        )

    # Until it is answered, asking again returns the same question. Without a session there is
    # no answer to wait for, so each request is its own job.
    session_id = str((session_doc or {}).get("session_id") or uuid4())
    task = question_work((req.student_id, session_id), (req.topic, int(req.difficulty)), work)
    return await question_or_wait(task)
