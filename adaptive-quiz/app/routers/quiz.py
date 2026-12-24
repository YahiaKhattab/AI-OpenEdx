"""Questions, answers and the learner's current level."""
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from app.config import MASTERY_RULE
from app.db.mongodb import get_db
from app.models.quiz import GenerateRequest, MasteryResponse, SubmitRequest, SubmitResponse
from app.services.adaptation import (
    explain_mastery_change,
    normalize_confidence_level,
    process_answer,
    select_difficulty,
    select_next_topic,
)
from app.services.answer_feedback import build_narrative_bridge
from app.services.next_question import next_question, prepare_next_question
from app.services.question_variety import concept_of, family_of
from app.services.recovery import (
    RECOVERY_SUPPORT_MESSAGE,
    clear_recovery_state,
    detect_recovery_trigger,
    normalize_recovery_time_context,
    set_pending_recovery_offer,
)
from app.services.session_history import (
    append_question_log,
    compute_overall_stats,
    find_logged_answer,
    is_finished_session_doc,
)
from app.services.session_summary import finalize_session_history
from app.services.student_state import (
    load_state,
    mastery_label,
    normalize_session_origin,
    save_state,
    state_key,
    with_topic_level,
)

router = APIRouter(prefix="/api/quiz", tags=["quiz"])


@router.post("/generate")
async def generate(req: GenerateRequest):
    question = await next_question(req)
    if question.get("still_preparing"):
        return question
    return await with_topic_level(question, req.student_id, req.course_id)


# Parts of a finished session's summary that the page gets under the same name.
SUMMARY_FIELDS = (
    "recommendation_code", "recommendation_title", "recommendation_text",
    "weakest_topic_this_session", "strongest_topic_this_session", "avg_time_spent_ms",
    "lectures_practised_count", "topics_practised_count", "content_mastery_summaries",
    "recommended_review_topic", "recommended_review_topics", "selected_content_ids", "course_id",
    "focused_topic_mastery_summary", "followup_topics_practised", "followup_topic_mastery_summaries",
)


@router.post("/submit", response_model=SubmitResponse)
async def submit(req: SubmitRequest):
    """Submit an answer, update mastery, log session analytics, return next parameters.

    Sending the same question again returns the same outcome and changes nothing.
    """
    state = await load_state(req.student_id, req.course_id, [req.topic])
    if req.topic not in state["topic_mastery"]:
        if req.topic not in (state.get("session_topics") or []):
            raise HTTPException(status_code=422, detail="This topic is not part of the course content.")
        state["topic_mastery"][req.topic] = 0.5

    sessions = get_db().student_session_history
    session_before = await sessions.find_one({"session_id": req.session_id}) if req.session_id else None
    earlier_entry = find_logged_answer(session_before, req.question_uid)
    if earlier_entry:
        outcome = {key: earlier_entry.get(key) for key in ("is_correct", "mastery_change", "mastery_reason")}
        outcome["is_correct"] = bool(outcome["is_correct"])
    elif is_finished_session_doc(session_before):
        raise HTTPException(status_code=409, detail="This session is already finished.")
    else:
        state, outcome = _apply_answer(state, req)

    topics = state.get("session_topics") or list(state["topic_mastery"].keys()) or [req.topic]
    levels = {topic: state["topic_mastery"].get(topic, 0.5) for topic in topics}
    next_topic, next_mode = select_next_topic(
        levels,
        mode=state.get("current_session_mode", "normal_practice"),
        recent_answers=state.get("recent_answers", []),
        total_answers=state.get("total_answers", 0),
    )
    next_difficulty = select_difficulty(state["topic_mastery"].get(next_topic, 0.5))
    state["current_difficulty"] = next_difficulty

    support_features = ["explain_simpler", "explain_step_by_step", "one_more_like_this"]
    if not outcome["is_correct"]:
        support_features.append("explanation")
    narrative_bridge = _next_step_sentence(state, req, outcome["is_correct"], next_topic, next_mode, next_difficulty)

    session_complete, summary, offer = False, {}, None
    if earlier_entry:
        offer = _offer_made_after(state, req.session_id, earlier_entry)
        session_complete = is_finished_session_doc(session_before)
        if session_complete:
            summary = session_before
            if session_before.get("ended_at") is None:
                # The first attempt stopped before the summary was written.
                summary = await finalize_session_history(req.session_id, levels)
    else:
        session = None
        entry = None
        if req.session_id:
            entry = _log_entry(req, state, session_before, outcome, support_features)
            was_logged = await append_question_log(
                session_id=req.session_id,
                question_entry=entry,
                is_correct=outcome["is_correct"],
                time_spent_ms=req.time_spent_ms,
                question_difficulty=req.difficulty,
                end_difficulty=next_difficulty,
                counts_toward_session=True,
            )
            if not was_logged and session_before:
                # The same answer arrived twice at once and the other request won.
                return await submit(req)
            session = await sessions.find_one({"session_id": req.session_id})

        clear_recovery_state(state)
        if session:
            session_complete = session.get("questions_answered", 0) >= session.get("target_questions", 10)
            if entry["recovery_trigger_reason"] and not session_complete:
                set_pending_recovery_offer(
                    state,
                    session_id=req.session_id,
                    topic=req.topic,
                    difficulty=req.difficulty,
                    trigger_reason=entry["recovery_trigger_reason"],
                    question_id=req.question_id,
                    question_logged_at=entry["logged_at"],
                )
                offer = state["pending_recovery_offer"]
        await save_state(state)
        if session_complete:
            summary = await finalize_session_history(req.session_id, levels)
        elif session_before:
            prepare_next_question(
                student_id=req.student_id,
                course_id=req.course_id,
                session_doc=session,
                topic=next_topic,
                difficulty=next_difficulty,
            )

    return SubmitResponse(
        **outcome,
        explanation="See the question explanation field.",
        updated_mastery=state["topic_mastery"].get(req.topic, 0.5),
        next_difficulty=next_difficulty,
        next_topic=next_topic,
        next_mode=next_mode,
        support_features=support_features,
        narrative_bridge=narrative_bridge,
        session_complete=session_complete,
        session_recommendation=summary.get("recommendation"),
        session_accuracy=summary.get("accuracy"),
        session_origin=summary.get("session_origin", normalize_session_origin(state.get("current_session_origin"))),
        **{field: summary.get(field) for field in SUMMARY_FIELDS},
        recovery_step_available=offer is not None,
        recovery_message=RECOVERY_SUPPORT_MESSAGE if offer else None,
        recovery_reason=offer.get("trigger_reason") if offer else None,
        recovery_topic=offer.get("topic") if offer else None,
    )


def _apply_answer(state: dict, req: SubmitRequest) -> tuple[dict, dict]:
    """The learner's state after this answer, and how much the level moved and why."""
    level_before = state["topic_mastery"][req.topic]
    evidence = {
        "correct": req.selected_answer == req.correct_answer,
        "time_ms": req.time_spent_ms,
        "time_context": req.time_context,
        "confidence": normalize_confidence_level(req.confidence),
        "difficulty": max(1, min(5, req.difficulty)),
        "rule": MASTERY_RULE,
    }
    state = process_answer(state=state, topic=req.topic, **evidence)
    return state, {
        "is_correct": evidence["correct"],
        "mastery_change": round(state["topic_mastery"][req.topic] - level_before, 4),
        "mastery_reason": explain_mastery_change(level_before, **evidence),
    }


def _next_step_sentence(state, req, is_correct, next_topic, next_mode, next_difficulty) -> str | None:
    consecutive_wrong = 0
    for recent in reversed(state["recent_answers"]):
        if recent["correct"]:
            break
        consecutive_wrong += 1
    return build_narrative_bridge(
        is_correct=is_correct,
        current_topic=req.topic,
        next_topic=next_topic,
        next_mode=next_mode,
        session_origin=normalize_session_origin(state.get("current_session_origin")),
        current_difficulty=req.difficulty,
        next_difficulty=next_difficulty,
        consecutive_wrong=consecutive_wrong,
        current_topic_mastery=state["topic_mastery"].get(req.topic, 0.5),
        next_topic_mastery=state["topic_mastery"].get(next_topic, 0.5),
    )


def _offer_made_after(state: dict, session_id: str, entry: dict) -> dict | None:
    """The guided steps offered after this logged answer, when they are still open."""
    offer = state.get("pending_recovery_offer") or {}
    is_same = offer.get("session_id") == session_id and offer.get("question_logged_at") == entry.get("logged_at")
    return offer if is_same else None


def _log_entry(
    req: SubmitRequest,
    state: dict,
    session: dict | None,
    outcome: dict,
    support_features: list[str],
) -> dict:
    """This answer as it is kept in the session's history."""
    session = session or {}
    confidence = normalize_confidence_level(req.confidence)
    recovery_reason = detect_recovery_trigger(
        current_mode=state.get("current_session_mode", "normal_practice"),
        session_origin=normalize_session_origin(state.get("current_session_origin")),
        session_complete=int(session.get("questions_answered", 0)) + 1 >= int(session.get("target_questions", 10)),
        is_correct=outcome["is_correct"],
        topic=req.topic,
        time_spent_ms=req.time_spent_ms,
        time_context=req.time_context,
        confidence=confidence,
        question_log=session.get("question_log", []),
    )
    entry = {
        "question_uid": req.question_uid,
        "question_id": req.question_id,
        "question_text": req.question_text or req.question_id,
        "options": req.options or {},
        "explanation": req.explanation or "",
        "topic": req.topic,
        "difficulty": req.difficulty,
        "selected_answer": req.selected_answer,
        "correct_answer": req.correct_answer,
        **outcome,
        "time_spent_ms": req.time_spent_ms,
        "time_context": normalize_recovery_time_context(req.time_context) or "unknown",
        "confidence": confidence,
        "support_features_shown": support_features,
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "is_recovery_step": False,
        "counts_toward_session_score": True,
        "recovery_step_available": bool(recovery_reason),
        "recovery_trigger_reason": recovery_reason,
    }
    entry["concept_focus"] = concept_of(entry)
    entry["question_family"] = family_of(entry, course_id=req.course_id)
    return entry


@router.get("/state/{student_id}/{course_id}")
async def get_state(student_id: str, course_id: str):
    """Fetch current adaptive state for a student."""
    db = get_db()
    state = await db.student_states.find_one(
        state_key(student_id, course_id),
        {"_id": 0}
    )
    if not state:
        raise HTTPException(status_code=404, detail="Student state not found")

    stats = await compute_overall_stats(student_id, course_id)
    state["completed_sessions"] = stats["completed_sessions"]
    state["completed_questions_answered"] = stats["completed_questions_answered"]
    state["completed_correct_answers"] = stats["completed_correct_answers"]
    state["overall_accuracy"] = stats["overall_accuracy"]
    state["overall_avg_time_spent_ms"] = stats["overall_avg_time_spent_ms"]

    return state


@router.get("/mastery/{student_id}/{course_id}", response_model=MasteryResponse)
async def get_mastery(student_id: str, course_id: str):
    """Full mastery breakdown for progress dashboard."""
    db = get_db()
    state = await db.student_states.find_one(
        state_key(student_id, course_id),
        {"_id": 0}
    )
    if not state:
        raise HTTPException(status_code=404, detail="Student state not found")

    mastery = state["topic_mastery"]
    topic_labels = {
        topic: mastery_label(value)
        for topic, value in mastery.items()
    }

    weak_topics = [
    t for t, lbl in topic_labels.items()
    if lbl in {"Struggling", "Emerging"}
    ]

    strong_topics = [
        t for t, lbl in topic_labels.items()
        if lbl in {"Proficient", "Mastered"}
    ]

    return MasteryResponse(
        student_id=student_id,
        course_id=course_id,
        topic_mastery=mastery,
        topic_labels=topic_labels,
        weak_topics=weak_topics,
        strong_topics=strong_topics
    )
