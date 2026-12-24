"""Guided steps: an example and one practice question when a learner is stuck on a topic."""
from datetime import datetime, timezone

from app.db.mongodb import get_db
from app.models.quiz import RecoveryStartRequest
from app.services.adaptation import normalize_confidence_level
from app.services.question_writer import bank_or_new_question
from app.services.student_state import SESSION_ORIGIN_STANDARD, normalize_session_origin

RECOVERY_SUPPORT_MESSAGE = (
    "You seem to be struggling with this concept. I can simplify it and give you one focused "
    "recovery question before we continue."
)
RECOVERY_THOUGHTFUL_RESPONSE_MS = 90_000
RECOVERY_REASON_THOUGHTFUL = "thoughtful_wrong_answer"
RECOVERY_REASON_REPEATED = "repeated_wrong_topic"
RECOVERY_CONFIDENCE_TIME_THRESHOLDS_MS = {
    "low": 105_000,
    "medium": 75_000,
    "high": 45_000,
}


def clear_recovery_state(state: dict) -> None:
    state["pending_recovery_offer"] = None
    state["active_recovery_step"] = None


def build_worked_example_fallback(example_question: dict) -> dict:
    correct_key = str(example_question.get("correct_answer") or "").strip()
    options = example_question.get("options", {}) if isinstance(example_question.get("options"), dict) else {}
    correct_text = str(options.get(correct_key) or "").strip()
    explanation = str(example_question.get("explanation") or "").strip()
    fallback_steps = [
        "Start by identifying the key idea the question is testing.",
        explanation or "Use the explanation to connect the concept to the correct choice.",
    ]
    if correct_text:
        fallback_steps.append(f"That makes {correct_text} the best answer in this example.")

    return {
        "intro_text": "Here’s a solved example before you try again.",
        "worked_steps": fallback_steps[:3],
        "tempting_note": None,
    }


def build_worked_example_payload(example_question: dict, support: dict, source: str) -> dict:
    options = example_question.get("options", {}) if isinstance(example_question.get("options"), dict) else {}
    correct_key = str(example_question.get("correct_answer") or "").strip()
    correct_text = str(options.get(correct_key) or "").strip()
    return {
        "title": "Worked example",
        "intro_text": str(
            (support or {}).get("intro_text") or "Here’s a solved example before you try again."
        ).strip(),
        "question_text": str(example_question.get("question") or "").strip(),
        "options": {
            key: str(options.get(key) or "").strip()
            for key in ["A", "B", "C", "D"]
            if str(options.get(key) or "").strip()
        },
        "correct_answer": {
            "key": correct_key,
            "text": correct_text,
        },
        "worked_steps": [
            str(step or "").strip()
            for step in ((support or {}).get("worked_steps") or [])
            if str(step or "").strip()
        ],
        "tempting_note": str((support or {}).get("tempting_note") or "").strip() or None,
        "topic": str(example_question.get("topic") or "").strip(),
        "difficulty": int(example_question.get("difficulty", 1) or 1),
        "source": source,
    }


async def update_recovery_offer_question_log(
    *,
    session_id: str,
    question_logged_at: str | None,
    patch: dict,
) -> None:
    if not session_id or not question_logged_at or not patch:
        return

    await get_db().student_session_history.update_one(
        {
            "session_id": session_id,
            "question_log": {"$elemMatch": {"logged_at": question_logged_at, "is_recovery_step": False}},
        },
        {"$set": {f"question_log.$.{key}": value for key, value in patch.items()}},
    )


async def select_worked_example_question(
    *,
    state: dict,
    course_id: str,
    topic: str,
    difficulty: int,
    source_text: str,
) -> tuple[dict, str]:
    example_difficulty = max(1, int(difficulty) - 1)
    question, source = await bank_or_new_question(
        state=state,
        course_id=course_id,
        topic=topic,
        difficulty=example_difficulty,
        source_text=source_text,
    )
    return question, source


async def generate_recovery_practice_question(
    *,
    state: dict,
    offer: dict,
    req: RecoveryStartRequest,
) -> tuple[dict, int]:
    recovery_difficulty = max(1, int(offer.get("difficulty", req.difficulty)) - 1)
    question, _ = await bank_or_new_question(
        state=state,
        course_id=req.course_id,
        topic=req.topic,
        difficulty=recovery_difficulty,
        source_text=req.source_text,
    )

    generated_difficulty = min(
        int(question.get("difficulty", recovery_difficulty)),
        int(offer.get("difficulty", req.difficulty)),
    )
    question["difficulty"] = generated_difficulty
    question["is_recovery_step"] = True
    question["recovery_for_topic"] = req.topic
    question["recovery_trigger_reason"] = offer.get("trigger_reason")
    question["recovery_intro_title"] = "Guided recovery practice"
    question["recovery_intro_text"] = "You’ve seen a solved example. Now try one yourself on the same topic."

    return question, generated_difficulty


def normalize_recovery_time_context(value: str | None) -> str | None:
    normalized = str(value or "").strip().lower()
    if normalized in {"thinking", "distracted", "unknown"}:
        return normalized
    return None


def _is_recovery_supported_session(mode: str | None, session_origin: str | None) -> bool:
    normalized_mode = str(mode or "").strip().lower()
    return (
        normalize_session_origin(session_origin) == SESSION_ORIGIN_STANDARD
        and normalized_mode in {"normal_practice", "weakness_review"}
    )


def _session_wrong_attempt_count(question_log: list[dict] | None, topic: str) -> int:
    if not question_log:
        return 0
    return sum(
        1
        for entry in question_log
        if (
            entry.get("topic") == topic
            and not entry.get("is_recovery_step")
            and not entry.get("is_correct")
        )
    )


def _session_has_recovery_for_topic(question_log: list[dict] | None, topic: str) -> bool:
    if not question_log:
        return False
    return any(
        (
            entry.get("topic") == topic or entry.get("recovery_for_topic") == topic
        )
        and (
            entry.get("is_recovery_step")
            or entry.get("recovery_step_available")
        )
        for entry in question_log
    )


def detect_recovery_trigger(
    *,
    current_mode: str | None,
    session_origin: str | None,
    session_complete: bool,
    is_correct: bool,
    topic: str,
    time_spent_ms: int,
    time_context: str | None,
    confidence: str | None,
    question_log: list[dict] | None,
) -> str | None:
    if is_correct or session_complete or not _is_recovery_supported_session(current_mode, session_origin):
        return None

    normalized_mode = str(current_mode or "").strip().lower()
    if normalized_mode == "weakness_review" and _session_has_recovery_for_topic(question_log, topic):
        return None

    if _session_wrong_attempt_count(question_log, topic) >= 1:
        return RECOVERY_REASON_REPEATED

    normalized_time_context = normalize_recovery_time_context(time_context)
    if normalized_time_context == "distracted":
        return None

    if normalized_time_context == "thinking":
        return RECOVERY_REASON_THOUGHTFUL

    normalized_confidence = normalize_confidence_level(confidence)
    thoughtful_threshold = RECOVERY_CONFIDENCE_TIME_THRESHOLDS_MS.get(
        normalized_confidence,
        RECOVERY_THOUGHTFUL_RESPONSE_MS,
    )
    if time_spent_ms >= thoughtful_threshold:
        return RECOVERY_REASON_THOUGHTFUL

    return None


def set_pending_recovery_offer(
    state: dict,
    *,
    session_id: str,
    topic: str,
    difficulty: int,
    trigger_reason: str,
    question_id: str | None,
    question_logged_at: str | None = None,
) -> None:
    state["pending_recovery_offer"] = {
        "session_id": session_id,
        "topic": topic,
        "difficulty": int(difficulty),
        "trigger_reason": trigger_reason,
        "question_id": str(question_id or "").strip(),
        "question_logged_at": str(question_logged_at or "").strip() or None,
        "status": "offered",
        "offered_at": datetime.now(timezone.utc).isoformat(),
        "worked_example_primer": None,
    }
    state["active_recovery_step"] = None


def activate_recovery_step(
    state: dict,
    *,
    session_id: str,
    topic: str,
    trigger_reason: str,
    recovery_difficulty: int,
    recovery_question_id: str,
) -> None:
    state["pending_recovery_offer"] = None
    state["active_recovery_step"] = {
        "session_id": session_id,
        "topic": topic,
        "trigger_reason": trigger_reason,
        "recovery_difficulty": int(recovery_difficulty),
        "recovery_question_id": recovery_question_id,
        "accepted_at": datetime.now(timezone.utc).isoformat(),
    }


def recovery_reason_label(reason: str | None) -> str | None:
    if reason == RECOVERY_REASON_REPEATED:
        return "repeated same-topic errors"
    if reason == RECOVERY_REASON_THOUGHTFUL:
        return "long thoughtful struggle"
    return None
