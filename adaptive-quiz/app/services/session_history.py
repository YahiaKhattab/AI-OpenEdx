"""Quiz sessions in the database: create, log answers, find, and prepare for the page."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.db.mongodb import get_db
from app.services.common import dedupe_keep_order, parse_iso_datetime
from app.services.lectures import resolve_content_scope
from app.services.student_state import normalize_session_origin

SESSION_RESUME_WINDOW = timedelta(days=7)


def is_resumable_session_doc(doc: dict | None) -> bool:
    if not doc:
        return False
    if doc.get("ended_at") is not None:
        return False
    if doc.get("abandoned_at"):
        return False

    selected_mode = str(doc.get("selected_mode") or "").strip().lower()
    if selected_mode not in {"normal_practice", "weakness_review", "challenge"}:
        return False

    try:
        target_questions = int(doc.get("target_questions", 0) or 0)
        questions_answered = int(doc.get("questions_answered", 0) or 0)
    except (TypeError, ValueError):
        return False

    if target_questions <= 0 or questions_answered >= target_questions:
        return False

    started_at = parse_iso_datetime(doc.get("started_at"))
    if not started_at:
        return False

    if datetime.now(timezone.utc) - started_at > SESSION_RESUME_WINDOW:
        return False

    return True


def is_finished_session_doc(doc: dict | None) -> bool:
    if not doc:
        return False
    if doc.get("ended_at") is not None:
        return True
    return int(doc.get("questions_answered", 0) or 0) >= int(doc.get("target_questions", 10) or 10)


def find_logged_answer(doc: dict | None, question_uid: str | None) -> dict | None:
    """The earlier answer to this exact question, if the learner already gave one."""
    if not doc or not question_uid:
        return None
    return next(
        (entry for entry in doc.get("question_log", []) if entry.get("question_uid") == question_uid),
        None,
    )


def serialize_resumable_session(doc: dict, resolved_titles: list[str]) -> dict:
    selected_titles = dedupe_keep_order([
        str(title).strip()
        for title in ((doc.get("selected_content_titles") or []) + (resolved_titles or []))
        if str(title).strip()
    ])
    target_questions = int(doc.get("target_questions", 0) or 0)
    questions_answered = int(doc.get("questions_answered", 0) or 0)
    return {
        "session_id": doc.get("session_id"),
        "selected_mode": doc.get("selected_mode", "normal_practice"),
        "session_origin": normalize_session_origin(doc.get("session_origin")),
        "selected_content_ids": doc.get("selected_content_ids", []),
        "selected_content_titles": selected_titles,
        "questions_answered": questions_answered,
        "target_questions": target_questions,
        "remaining_questions": max(target_questions - questions_answered, 0),
        "started_at": doc.get("started_at"),
    }


async def find_latest_resumable_session(student_id: str, course_id: str) -> tuple[dict | None, dict | None]:
    db = get_db()
    docs = await db.student_session_history.find(
        {
            "student_id": student_id,
            "course_id": course_id,
            "ended_at": None,
            "abandoned_at": {"$exists": False},
        }
    ).sort("started_at", -1).to_list(length=10)

    for doc in docs:
        if not is_resumable_session_doc(doc):
            continue

        expected_content_ids = dedupe_keep_order([
            str(content_id).strip()
            for content_id in (doc.get("selected_content_ids") or [])
            if str(content_id).strip()
        ])
        scope = await resolve_content_scope(course_id, doc.get("selected_content_ids") or [])
        if (
            not scope.get("topics")
            or not scope.get("source_text")
            or not scope.get("content_ids")
            or len(scope.get("content_ids") or []) != len(expected_content_ids)
        ):
            continue

        return doc, scope

    return None, None


async def load_active_session_doc(
    student_id: str,
    course_id: str,
    session_id: str | None = None,
) -> dict | None:
    db = get_db()
    session_id = str(session_id or "").strip()

    if session_id:
        doc = await db.student_session_history.find_one({"session_id": session_id})
        return doc if is_resumable_session_doc(doc) else None

    docs = await db.student_session_history.find(
        {
            "student_id": student_id,
            "course_id": course_id,
            "ended_at": None,
            "abandoned_at": {"$exists": False},
        }
    ).sort("started_at", -1).to_list(length=3)

    for doc in docs:
        if is_resumable_session_doc(doc):
            return doc

    return None


async def compute_overall_stats(student_id: str, course_id: str) -> dict:
    db = get_db()

    pipeline = [
        {
            "$match": {
                "student_id": student_id,
                "course_id": course_id,
                "ended_at": {"$ne": None},
            }
        },
        {
            "$group": {
                "_id": None,
                "completed_sessions": {"$sum": 1},
                "completed_questions_answered": {"$sum": "$questions_answered"},
                "completed_correct_answers": {"$sum": "$correct_answers"},
                "completed_total_time_spent_ms": {"$sum": "$total_time_spent_ms"},
            }
        }
    ]

    stats = await db.student_session_history.aggregate(pipeline).to_list(1)
    if not stats:
        return {
            "completed_sessions": 0,
            "completed_questions_answered": 0,
            "completed_correct_answers": 0,
            "overall_accuracy": None,
            "overall_avg_time_spent_ms": None,
        }

    row = stats[0]
    total_answered = row.get("completed_questions_answered", 0)
    total_correct = row.get("completed_correct_answers", 0)
    total_time = row.get("completed_total_time_spent_ms", 0)

    overall_accuracy = None
    overall_avg_time_spent_ms = None

    if total_answered > 0:
        overall_accuracy = round(total_correct / total_answered, 4)
        overall_avg_time_spent_ms = int(total_time / total_answered)

    return {
        "completed_sessions": row.get("completed_sessions", 0),
        "completed_questions_answered": total_answered,
        "completed_correct_answers": total_correct,
        "overall_accuracy": overall_accuracy,
        "overall_avg_time_spent_ms": overall_avg_time_spent_ms,
    }


async def create_session_history(
    student_id: str,
    course_id: str,
    session_topics: list[str],
    mastery_before: dict,
    start_difficulty: int,
    target_questions: int,
    selected_content_ids: list[str],
    selected_content_titles: list[str],
    selected_mode: str,
    session_origin: str,
) -> str:
    db = get_db()
    now = datetime.now(timezone.utc).isoformat()
    session_id = str(uuid4())

    doc = {
        "session_id": session_id,
        "student_id": student_id,
        "course_id": course_id,
        "started_at": now,
        "ended_at": None,
        "target_questions": target_questions,
        "questions_answered": 0,
        "correct_answers": 0,
        "accuracy": 0.0,
        "selected_content_ids": selected_content_ids,
        "selected_content_titles": selected_content_titles,
        "session_topics": session_topics,
        "start_difficulty": start_difficulty,
        "end_difficulty": start_difficulty,
        "difficulty_path": [],
        "topic_mastery_before": mastery_before,
        "topic_mastery_after": {},
        "question_log": [],
        "avg_time_spent_ms": 0,
        "total_time_spent_ms": 0,
        "weakest_topic_this_session": None,
        "strongest_topic_this_session": None,
        "recommended_review_topic": None,
        "recommended_review_topics": [],
        "review_pressure_by_topic": {},
        "followup_topics_practised": [],
        "followup_topic_mastery_summaries": [],
        "recommendation": None,
        "selected_mode": selected_mode,
        "session_origin": session_origin,
    }

    await db.student_session_history.insert_one(doc)
    return session_id


async def append_question_log(
    session_id: str,
    question_entry: dict,
    is_correct: bool,
    time_spent_ms: int,
    question_difficulty: int,
    end_difficulty: int,
    counts_toward_session: bool = True,
) -> bool:
    """Add one answer to the session. Returns False if this question was already logged."""
    db = get_db()
    update_doc: dict = {
        "$push": {
            "question_log": question_entry,
        },
        "$set": {
            "end_difficulty": end_difficulty,
        }
    }

    if counts_toward_session:
        update_doc["$push"]["difficulty_path"] = question_difficulty
        update_doc["$inc"] = {
            "questions_answered": 1,
            "correct_answers": 1 if is_correct else 0,
            "total_time_spent_ms": time_spent_ms,
        }

    query: dict = {"session_id": session_id}
    if question_entry.get("question_uid"):
        query["question_log.question_uid"] = {"$ne": question_entry["question_uid"]}
    result = await db.student_session_history.update_one(query, update_doc)
    return result.modified_count == 1


def serialize_session(doc: dict, include_questions: bool = False) -> dict:
    item = {
        "session_id": doc.get("session_id"),
        "course_id": doc.get("course_id"),
        "started_at": doc.get("started_at"),
        "ended_at": doc.get("ended_at"),
        "target_questions": doc.get("target_questions", 0),
        "questions_answered": doc.get("questions_answered", 0),
        "correct_answers": doc.get("correct_answers", 0),
        "accuracy": doc.get("accuracy", 0.0),
        "avg_time_spent_ms": doc.get("avg_time_spent_ms", 0),
        "total_time_spent_ms": doc.get("total_time_spent_ms", 0),
        "weakest_topic_this_session": doc.get("weakest_topic_this_session"),
        "strongest_topic_this_session": doc.get("strongest_topic_this_session"),
        "recommended_review_topic": (
            doc.get("recommended_review_topic")
            or doc.get("weakest_topic_this_session")
        ),
        "recommended_review_topics": (
            doc.get("recommended_review_topics")
            or ([doc.get("recommended_review_topic")] if doc.get("recommended_review_topic") else [])
        ),
        "recommendation": doc.get("recommendation"),
        "recommendation_code": doc.get("recommendation_code"),
        "recommendation_title": doc.get("recommendation_title"),
        "recommendation_text": doc.get("recommendation_text"),
        "end_difficulty": doc.get("end_difficulty", 3),
        "practiced_topics": doc.get("practiced_topics", []),
        "lectures_practised_count": doc.get("lectures_practised_count"),
        "topics_practised_count": doc.get("topics_practised_count"),
        "content_mastery_summaries": doc.get("content_mastery_summaries", []),
        "focused_topic_mastery_summary": doc.get("focused_topic_mastery_summary"),
        "followup_topics_practised": doc.get("followup_topics_practised", []),
        "followup_topic_mastery_summaries": doc.get("followup_topic_mastery_summaries", []),
        "selected_mode": doc.get("selected_mode", "normal_practice"),
        "session_origin": normalize_session_origin(doc.get("session_origin")),
        "selected_content_ids": doc.get("selected_content_ids", []),
        "selected_content_titles": doc.get("selected_content_titles", []),
    }

    if include_questions:
        item["question_log"] = doc.get("question_log", [])

    return item
