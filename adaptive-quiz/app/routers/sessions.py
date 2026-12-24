"""Starting, finishing, resuming and listing quiz sessions."""
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from app.db.mongodb import get_db
from app.models.quiz import (
    GenerateRequest,
    SessionFinalizeRequest,
    SessionResumeRequest,
    SessionRetireRequest,
)
from app.routers.quiz import generate
from app.services.adaptation import (
    diagnostic_coverage_goal,
    diagnostic_target_question_count,
    select_next_topic,
)
from app.services.common import dedupe_keep_order
from app.services.lectures import get_content_source_version, resolve_content_scope
from app.services.recovery import clear_recovery_state
from app.services.session_history import (
    find_latest_resumable_session,
    is_resumable_session_doc,
    serialize_resumable_session,
    serialize_session,
)
from app.services.session_start import lecture_topics, needs_starting_level, plan_session, selected_lectures
from app.services.student_state import (
    add_missing_topics,
    is_focused_followup_session,
    is_followup_origin,
    load_state,
    normalize_session_origin,
    save_state,
    set_session_followup_state,
)

router = APIRouter(prefix="/api/quiz", tags=["quiz"])


@router.post("/session/start")
async def session_start(req: GenerateRequest):
    """
    Resolve content, check diagnostic status, and decide what happens next.

    If all selected content items have already been diagnosed at their current
    version -> create session immediately and return session metadata.

    If any item is new or has been updated since last diagnostic ->
    do NOT create session_history yet. Return diagnostic metadata only.
    The XBlock runs the diagnostic, then calls /session/finalize.
    """
    if not req.content_ids:
        raise HTTPException(status_code=422, detail="Please select at least one content item.")

    lectures = await selected_lectures(req.course_id, req.content_ids)
    if not lecture_topics(lectures):
        raise HTTPException(status_code=404, detail="No active content found for the selected items.")

    plan = await plan_session(req, lectures, step="start")
    if plan.refusal:
        return plan.refusal
    plan.choose_start()
    await save_state(plan.state)

    reply = {
        "topics": plan.topics,
        "resolved_source_text": plan.source_text,
        "selected_mode": plan.mode,
        "session_origin": plan.origin,
        "effective_mode": plan.effective_mode,
        "current_difficulty": plan.state["current_difficulty"],
    }
    new_lectures = [_starting_level_plan(lecture) for lecture in lectures if needs_starting_level(plan.state, lecture)]
    if new_lectures:
        return {
            "diagnostic_needed": True,
            "diagnostic_items": new_lectures,
            "diagnostic_questions_per_item": max(item["diagnostic_target_questions"] for item in new_lectures),
            "all_content_ids": req.content_ids,
            "question_count": req.question_count,
            **reply,
        }

    return {
        "diagnostic_needed": False,
        "session_id": await plan.create_session(),
        "topic_mastery": plan.state["topic_mastery"],
        "irt_active": plan.state["irt_active"],
        "cache_filling": False,
        **reply,
    }


def _starting_level_plan(lecture: dict) -> dict:
    topics = lecture.get("topics", [])
    target_questions = diagnostic_target_question_count(len(topics))
    return {
        "content_id": str(lecture["_id"]),
        "title": lecture.get("title", ""),
        "topics": topics,
        "source_text": lecture.get("source_text", ""),
        "source_version": get_content_source_version(lecture),
        "diagnostic_target_questions": target_questions,
        "diagnostic_coverage_goal": diagnostic_coverage_goal(len(topics), target_questions),
    }


@router.post("/session/finalize")
async def session_finalize(req: SessionFinalizeRequest):
    """Create the session once the starting level of every selected lecture is known."""
    lectures = await selected_lectures(req.course_id, req.content_ids)
    if not lecture_topics(lectures):
        raise HTTPException(status_code=404, detail="No active content found.")

    plan = await plan_session(req, lectures, step="finalize")
    if plan.refusal:
        return plan.refusal
    if any(needs_starting_level(plan.state, lecture) for lecture in lectures):
        raise HTTPException(status_code=422, detail="Diagnostic incomplete for one or more selected lectures.")
    plan.choose_start()

    return {
        "success": True,
        "session_id": await plan.create_session(),
        "topics": plan.topics,
        "resolved_source_text": plan.source_text,
        "current_difficulty": plan.state["current_difficulty"],
        "topic_mastery": plan.state["topic_mastery"],
        "irt_active": plan.state["irt_active"],
        "selected_mode": plan.mode,
        "session_origin": plan.origin,
        "effective_mode": plan.effective_mode,
    }


@router.get("/sessions/{student_id}/{course_id}")
async def get_session_history(
    student_id: str,
    course_id: str,
    limit: int = 5,
    include_questions: bool = False,
):
    """Return completed sessions for dashboard preview or full history view."""
    db = get_db()

    limit = max(1, min(limit, 100))

    cursor = db.student_session_history.find(
        {
            "student_id": student_id,
            "course_id": course_id,
            "ended_at": {"$ne": None},
        }
    ).sort("started_at", -1)

    docs = await cursor.to_list(limit)

    sessions = [
        serialize_session(doc, include_questions=include_questions)
        for doc in docs
    ]
    return {"sessions": sessions}


@router.get("/session/{student_id}/{course_id}/{session_id}")
async def get_session_detail(
    student_id: str,
    course_id: str,
    session_id: str,
):
    db = get_db()
    doc = await db.student_session_history.find_one(
        {
            "student_id": student_id,
            "course_id": course_id,
            "session_id": session_id,
            "ended_at": {"$ne": None},
        }
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found.")

    return {"success": True, "session": serialize_session(doc, include_questions=True)}


@router.get("/session-resumable/{student_id}/{course_id}")
async def get_resumable_session(student_id: str, course_id: str):
    doc, scope = await find_latest_resumable_session(student_id, course_id)
    if not doc or not scope:
        return {"success": True, "session": None}

    return {
        "success": True,
        "session": serialize_resumable_session(doc, scope.get("titles", [])),
    }


@router.post("/session/retire")
async def retire_session(req: SessionRetireRequest):
    db = get_db()
    doc = await db.student_session_history.find_one({
        "session_id": req.session_id,
        "student_id": req.student_id,
        "course_id": req.course_id,
    })
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found.")

    if is_resumable_session_doc(doc):
        await db.student_session_history.update_one(
            {"session_id": req.session_id},
            {
                "$set": {
                    "abandoned_at": datetime.now(timezone.utc).isoformat(),
                    "abandoned_reason": "superseded_new_session",
                }
            }
        )

    return {"success": True}


@router.post("/session/resume")
async def resume_session(req: SessionResumeRequest):
    db = get_db()
    doc = await db.student_session_history.find_one({
        "session_id": req.session_id,
        "student_id": req.student_id,
        "course_id": req.course_id,
    })
    if not is_resumable_session_doc(doc):
        raise HTTPException(status_code=404, detail="Resumable session not found.")

    expected_content_ids = dedupe_keep_order([
        str(content_id).strip()
        for content_id in (doc.get("selected_content_ids") or [])
        if str(content_id).strip()
    ])
    scope = await resolve_content_scope(req.course_id, doc.get("selected_content_ids") or [])
    if (
        not scope.get("content_ids")
        or not scope.get("topics")
        or not scope.get("source_text")
        or len(scope.get("content_ids") or []) != len(expected_content_ids)
    ):
        raise HTTPException(status_code=409, detail="Session can no longer be resumed.")

    session_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (doc.get("session_topics") or [])
        if str(topic).strip() and str(topic).strip() in scope["topics"]
    ]) or scope["topics"]

    state = await load_state(req.student_id, req.course_id, session_topics)
    add_missing_topics(state, session_topics)

    selected_mode = str(doc.get("selected_mode") or "normal_practice").strip().lower() or "normal_practice"
    session_origin = normalize_session_origin(doc.get("session_origin"))
    focused_topic = session_topics[0] if is_focused_followup_session(selected_mode, session_topics, session_origin) else None

    state["session_topics"] = session_topics
    state["current_session_mode"] = selected_mode
    clear_recovery_state(state)
    set_session_followup_state(
        state=state,
        mode=selected_mode,
        focus_topics=session_topics if is_followup_origin(session_origin) else None,
        focused_topic=focused_topic,
        session_origin=session_origin,
    )

    current_difficulty = int(doc.get("end_difficulty", doc.get("start_difficulty", state.get("current_difficulty", 3))) or 3)
    current_difficulty = max(1, min(5, current_difficulty))
    state["current_difficulty"] = current_difficulty

    scoped_mastery = {
        topic: state["topic_mastery"].get(topic, 0.5)
        for topic in session_topics
    }
    next_topic, effective_mode = select_next_topic(
        scoped_mastery,
        mode=selected_mode,
        recent_answers=state.get("recent_answers", []),
        total_answers=state.get("total_answers", 0),
    )

    await save_state(state)

    question = await generate(GenerateRequest(
        student_id=req.student_id,
        course_id=req.course_id,
        topic=next_topic,
        difficulty=current_difficulty,
        source_text=scope["source_text"],
        mode=selected_mode,
        session_origin=session_origin,
        content_ids=scope["content_ids"],
        session_id=req.session_id,
    ))
    if question.get("still_preparing"):
        return question

    return {
        "success": True,
        "session_id": req.session_id,
        "question": question,
        "questions_seen": int(doc.get("questions_answered", 0) or 0),
        "session_score": int(doc.get("correct_answers", 0) or 0),
        "max_questions": int(doc.get("target_questions", 0) or 0),
        "current_difficulty": current_difficulty,
        "next_topic": next_topic,
        "topics": session_topics,
        "resolved_source_text": scope["source_text"],
        "selected_mode": selected_mode,
        "effective_mode": effective_mode,
        "session_origin": session_origin,
        "selected_content_ids": scope["content_ids"],
    }
