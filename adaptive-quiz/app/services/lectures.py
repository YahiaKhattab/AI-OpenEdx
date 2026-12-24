"""Reading lectures from the database."""
from bson import ObjectId

from app.db.mongodb import get_db
from app.services.common import dedupe_keep_order


async def resolve_content_scope(
    course_id: str,
    selected_content_ids: list[str] | None,
) -> dict:
    db = get_db()
    resolved_topics: list[str] = []
    resolved_source_text = ""
    resolved_titles: list[str] = []
    resolved_content_ids: list[str] = []

    for content_id in (selected_content_ids or []):
        try:
            oid = ObjectId(content_id)
        except Exception:
            continue

        item = await db.course_content.find_one({
            "_id": oid,
            "course_id": course_id,
            "active": True,
        })
        if not item:
            continue

        resolved_content_ids.append(str(item["_id"]))
        resolved_topics.extend(item.get("topics", []))
        resolved_source_text += "\n\n" + str(item.get("source_text") or "")
        resolved_titles.append(str(item.get("title") or ""))

    return {
        "content_ids": dedupe_keep_order(resolved_content_ids),
        "topics": dedupe_keep_order([
            str(topic).strip()
            for topic in resolved_topics
            if str(topic).strip()
        ]),
        "source_text": resolved_source_text.strip(),
        "titles": dedupe_keep_order([
            str(title).strip()
            for title in resolved_titles
            if str(title).strip()
        ]),
    }


def get_content_source_version(doc: dict) -> str:
    return str(
        doc.get("assessment_version")
        or doc.get("updated_at")
        or doc.get("uploaded_at")
        or doc.get("_id")
        or ""
    )


def serialize_content_item(doc: dict, include_source_text: bool = False) -> dict:
    item = {
        "id": str(doc["_id"]),
        "course_id": doc.get("course_id"),
        "course_name": doc.get("course_name"),
        "week": doc.get("week"),
        "content_type": doc.get("content_type"),
        "title": doc.get("title"),
        "topics": doc.get("topics", []),
        "active": doc.get("active", True),
        "source_version": get_content_source_version(doc),
    }
    if include_source_text:
        item["source_text"] = doc.get("source_text", "")
    return item
