"""A learner's saved state in one course: levels per topic and the session they are in."""
import logging
from datetime import datetime, timezone

from app.db.mongodb import get_db
from app.services.adaptation import get_initial_student_state
from app.services.common import dedupe_keep_order

logger = logging.getLogger(__name__)
SESSION_ORIGIN_STANDARD = "standard"
SESSION_ORIGIN_FOLLOWUP = "followup"


def state_key(student_id: str, course_id: str) -> dict:
    return {"student_id": student_id, "course_id": course_id}


def normalize_session_origin(session_origin: str | None) -> str:
    normalized = str(session_origin or "").strip().lower()
    if normalized == SESSION_ORIGIN_FOLLOWUP:
        return SESSION_ORIGIN_FOLLOWUP
    return SESSION_ORIGIN_STANDARD


def is_followup_origin(session_origin: str | None) -> bool:
    return normalize_session_origin(session_origin) == SESSION_ORIGIN_FOLLOWUP


def is_focused_followup_session(
    mode: str,
    focus_topics: list[str] | None,
    session_origin: str | None,
) -> bool:
    normalized_focus_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (focus_topics or [])
        if str(topic).strip()
    ])
    return (
        mode == "weakness_review"
        and is_followup_origin(session_origin)
        and len(normalized_focus_topics) == 1
    )


def mastery_label(mastery: float) -> str:
    if mastery < 0.30:
        return "Struggling"
    if mastery < 0.50:
        return "Emerging"
    if mastery < 0.65:
        return "Developing"
    if mastery < 0.80:
        return "Proficient"
    return "Mastered"


async def load_state(student_id: str, course_id: str, topics: list[str]) -> dict:
    db = get_db()
    state = await db.student_states.find_one(state_key(student_id, course_id))
    if not state:
        state = get_initial_student_state(student_id, course_id, topics)
        await db.student_states.insert_one(state)
    return state


async def save_state(state: dict) -> None:
    db = get_db()
    state["last_updated"] = datetime.now(timezone.utc).isoformat()
    await db.student_states.update_one(
        state_key(state["student_id"], state["course_id"]),
        {"$set": state},
        upsert=True
    )


def add_missing_topics(state: dict, topics: list[str]) -> None:
    """Topics this learner has not met yet start in the middle."""
    sources = state.setdefault("topic_mastery_source", {})
    for topic in topics:
        state["topic_mastery"].setdefault(topic, 0.5)
        sources.setdefault(topic, "default_prior")


def set_session_followup_state(
    state: dict,
    mode: str,
    focus_topics: list[str] | None,
    focused_topic: str | None,
    session_origin: str | None,
) -> bool:
    normalized_origin = normalize_session_origin(session_origin)
    is_focused_followup = (
        is_focused_followup_session(mode, focus_topics, normalized_origin)
        and focused_topic is not None
    )
    state["current_session_origin"] = normalized_origin
    state["current_is_focused_followup"] = is_focused_followup
    state["current_focus_topic"] = focused_topic if is_focused_followup else None

    if is_focused_followup:
        logger.info(
            "[FOLLOWUP] Focused follow-up detected topic=%s mode=%s origin=%s",
            focused_topic,
            mode,
            normalized_origin,
        )

    return is_focused_followup


async def with_topic_level(question: dict, student_id: str, course_id: str) -> dict:
    """Add the learner's level in the question's topic, so the page can show it before the answer."""
    state = await get_db().student_states.find_one(
        {"student_id": student_id, "course_id": course_id}, {"topic_mastery": 1})
    levels = (state or {}).get("topic_mastery") or {}
    return {**question, "topic_mastery": levels.get(question.get("topic"), 0.5)}
