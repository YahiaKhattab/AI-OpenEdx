"""Lectures: reading a PDF, adding, changing and listing them."""
import asyncio
import logging
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, HTTPException

from app.db.mongodb import get_db
from app.models.quiz import ContentItem, ContentToggleRequest, ContentUpdateRequest
from app.services.ai_engine import extract_content_metadata
from app.services.lectures import get_content_source_version, serialize_content_item
from app.services.next_question import REPLY_WITHIN_SECONDS
from app.services.pdf_parser import extract_text_from_pdf_base64

router = APIRouter(prefix="/api/quiz", tags=["quiz"])
logger = logging.getLogger(__name__)


def _parse_object_id(content_id: str) -> ObjectId:
    try:
        return ObjectId(content_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid content ID.")


@router.post("/content/parse")
async def parse_content(data: dict):
    """
    Parse a PDF (base64) or pasted lecture text and extract structured metadata.

    Phase 1 rules:
    - lecture only
    - source_text comes from deterministic extraction, not the LLM
    - LLM only suggests course name, title, week, topics, summary
    """
    pdf_base64 = data.get("pdf_base64", "")
    raw_text_input = data.get("raw_text", "")

    raw_text = ""
    sample_text = ""
    page_count = 0

    if pdf_base64:
        try:
            result = extract_text_from_pdf_base64(pdf_base64)
        except RuntimeError as e:
            raise HTTPException(status_code=422, detail=str(e))

        if result["is_empty"]:
            raise HTTPException(
                status_code=422,
                detail=(
                    "This PDF appears to be image-based or scanned — no extractable text was found. "
                    "OCR is not supported yet. Please upload a text-based PDF or paste the lecture text directly."
                )
            )

        raw_text = result["raw_text"]
        sample_text = result["sample_text"]
        page_count = result["page_count"]

    elif raw_text_input:
        raw_text = raw_text_input.strip()
        sample_text = raw_text[:12000]
        page_count = 0

    if not raw_text or len(raw_text.strip()) < 50:
        raise HTTPException(
            status_code=422,
            detail="Not enough text content to work with. The PDF may be image-only or the pasted text is too short."
        )

    # The text is the part that matters. Without an AI, the instructor types the title and topics.
    try:
        metadata = await asyncio.wait_for(extract_content_metadata(sample_text), REPLY_WITHIN_SECONDS)
    except (ValueError, asyncio.TimeoutError) as e:
        logger.warning("[CONTENT] No AI suggestions for the lecture: %s", e or "too slow")
        metadata = {}

    return {
        "success": True,
        "ai_failed": not metadata,
        "extracted": {
            "course_name": metadata.get("course_name", ""),
            "suggested_title": metadata.get("suggested_title", ""),
            "suggested_week": metadata.get("suggested_week", 1),
            "suggested_content_type": "lecture",
            "topics": metadata.get("topics", []),
            "summary": metadata.get("summary", ""),
            "source_text": raw_text,
        },
        "page_count": page_count,
        "char_count": len(raw_text),
        "sample_used": len(sample_text),
    }


@router.post("/content/add")
async def add_content(item: ContentItem):
    """Instructor adds a content item (paste text + metadata)."""
    db = get_db()
    now_iso = datetime.now(timezone.utc).isoformat()
    doc = item.model_dump(exclude={"require_reassessment"})
    doc["uploaded_at"] = now_iso
    doc["assessment_version"] = now_iso
    await db.course_content.insert_one(doc)
    return {"success": True, "message": f"Content '{item.title}' added."}


@router.post("/content/update")
async def update_content_item(req: ContentUpdateRequest):
    db = get_db()
    oid = _parse_object_id(req.content_id)
    existing_doc = await db.course_content.find_one({"_id": oid})
    if not existing_doc:
        raise HTTPException(status_code=404, detail="Content item not found.")

    now_iso = datetime.now(timezone.utc).isoformat()
    current_assessment_version = get_content_source_version(existing_doc)
    next_assessment_version = now_iso if req.require_reassessment else current_assessment_version

    await db.course_content.update_one(
        {"_id": oid},
        {
            "$set": {
                "course_id": req.course_id,
                "course_name": req.course_name,
                "week": req.week,
                "content_type": "lecture",
                "title": req.title,
                "topics": req.topics,
                "source_text": req.source_text,
                "active": req.active,
                "updated_at": now_iso,
                "assessment_version": next_assessment_version,
            }
        }
    )

    return {"success": True, "message": "Content item updated successfully."}


@router.post("/content/toggle")
async def toggle_content_item(req: ContentToggleRequest):
    db = get_db()
    oid = _parse_object_id(req.content_id)

    result = await db.course_content.update_one(
        {"_id": oid},
        {"$set": {"active": req.active}}
    )

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Content item not found.")

    return {
        "success": True,
        "message": "Content item activated." if req.active else "Content item deactivated."
    }


@router.get("/content/item/{content_id}")
async def get_content_item(content_id: str):
    db = get_db()
    oid = _parse_object_id(content_id)

    doc = await db.course_content.find_one({"_id": oid})
    if not doc:
        raise HTTPException(status_code=404, detail="Content item not found.")

    return {
        "success": True,
        "item": serialize_content_item(doc, include_source_text=True)
    }


@router.get("/content/{course_id}")
async def get_content(course_id: str, include_inactive: bool = False):
    db = get_db()

    query = {"course_id": course_id}
    if not include_inactive:
        query["active"] = True

    docs = await db.course_content.find(query).sort([
        ("week", 1),
        ("title", 1),
    ]).to_list(length=None)

    return {
        "course_id": course_id,
        "items": [serialize_content_item(doc) for doc in docs]
    }


@router.get("/courses")
async def list_courses():
    """Return all available courses with friendly names if available."""
    db = get_db()

    docs = await db.course_content.find(
        {"active": True},
        {"_id": 0, "course_id": 1, "course_name": 1}
    ).to_list(500)

    seen = {}
    for doc in docs:
        cid = doc.get("course_id")
        if not cid:
            continue

        cname = doc.get("course_name") or cid
        if cid not in seen:
            seen[cid] = {
                "course_id": cid,
                "course_name": cname
            }

    courses = sorted(seen.values(), key=lambda x: x["course_id"])
    return {"courses": courses}
