"""The list of mistakes on the learner's progress page."""
from fastapi import APIRouter, HTTPException

from app.services.mistakes import build_mistake_journal, serialize_mistake_journal_summary

router = APIRouter(prefix="/api/quiz", tags=["quiz"])


@router.get("/mistake-journal/{student_id}/{course_id}")
async def get_mistake_journal(student_id: str, course_id: str):
    groups = await build_mistake_journal(student_id, course_id)
    return {
        "success": True,
        "course_id": course_id,
        "groups": serialize_mistake_journal_summary(groups),
    }


@router.get("/mistake-journal/review/{student_id}/{course_id}")
async def get_mistake_journal_review(
    student_id: str,
    course_id: str,
    lecture_key: str,
    topic: str,
):
    groups = await build_mistake_journal(student_id, course_id)

    matching_group = next(
        (group for group in groups if str(group.get("lecture_key") or "") == str(lecture_key or "")),
        None,
    )
    if not matching_group:
        raise HTTPException(status_code=404, detail="Mistake lecture group not found.")

    matching_topic = next(
        (
            topic_group for topic_group in (matching_group.get("topics") or [])
            if str(topic_group.get("topic") or "") == str(topic or "")
        ),
        None,
    )
    if not matching_topic:
        raise HTTPException(status_code=404, detail="Mistake topic group not found.")

    return {
        "success": True,
        "course_id": course_id,
        "lecture": {
            "lecture_key": matching_group.get("lecture_key"),
            "lecture_title": matching_group.get("lecture_title"),
            "lecture_scope_kind": matching_group.get("lecture_scope_kind"),
            "lecture_week": matching_group.get("lecture_week"),
        },
        "topic": matching_topic.get("topic"),
        "mistake_count": matching_topic.get("mistake_count", 0),
        "latest_at": matching_topic.get("latest_at"),
        "entries": matching_topic.get("entries", []),
    }
