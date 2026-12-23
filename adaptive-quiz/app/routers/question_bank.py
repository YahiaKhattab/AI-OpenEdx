"""What instructors do with saved questions, and the reports students send."""
import re

from fastapi import APIRouter, HTTPException

from app.db.mongodb import get_db
from app.models.question_bank import QuestionEdit, QuestionId, QuestionReport, QuestionVisibility
from app.services import question_bank

router = APIRouter(prefix="/api/quiz/bank", tags=["question bank"])

PAGE_SIZE = 10


def _require(found: bool) -> dict:
    if not found:
        raise HTTPException(status_code=404, detail="This question is no longer in the bank.")
    return {"success": True}


@router.get("/{course_id}")
async def list_questions(
    course_id: str,
    lecture_id: str = "",
    status: str = "",
    search: str = "",
    page: int = 1,
):
    """One page of the questions in use, reported ones first, with counts for the whole course."""
    db = get_db()
    lectures = await question_bank.lectures_in_use(course_id)
    in_use = {"course_id": course_id, "version": question_bank.BANK_VERSION,
              "lecture_key": {"$in": [key for lecture in lectures for key in lecture["keys"]]}}
    statuses = {"reported": {"open_reports": {"$gt": 0}}, "hidden": {"hidden": True}}

    query = {**in_use, **statuses.get(status, {})}
    if lecture_id:
        chosen = next((lecture for lecture in lectures if lecture["id"] == lecture_id), {"keys": [], "topics": []})
        query["lecture_key"] = {"$in": chosen["keys"]}
        query["topic"] = {"$in": chosen["topics"]}
    if search.strip():
        query["question"] = {"$regex": re.escape(search.strip()), "$options": "i"}

    total = await db.question_bank.count_documents(query)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, page), pages)
    items = await (
        db.question_bank.find(query)
        .sort([("open_reports", -1), ("created_at", -1)])
        .skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE).to_list(PAGE_SIZE)
    )
    reports = await db.question_reports.find(
        {"question_id": {"$in": [item["_id"] for item in items]}, "resolved": False}).to_list(500)

    return {
        "success": True,
        "total": total,
        "page": page,
        "pages": pages,
        "counts": {
            "all": await db.question_bank.count_documents(in_use),
            **{name: await db.question_bank.count_documents({**in_use, **extra}) for name, extra in statuses.items()},
        },
        "lectures": {
            lecture["id"]: await db.question_bank.count_documents(
                {**in_use, "lecture_key": {"$in": lecture["keys"]}, "topic": {"$in": lecture["topics"]}})
            for lecture in lectures
        },
        "questions": [
            {
                "id": item["_id"],
                **{field: item.get(field) for field in
                   ("question", "options", "correct_answer", "explanation", "topic", "difficulty", "times_shown")},
                "hidden": bool(item.get("hidden")),
                "edited": bool(item.get("edited_at")),
                # Who reported it stays private.
                "reports": [report["reason"] for report in reports if report["question_id"] == item["_id"]],
            }
            for item in items
        ],
    }


@router.post("/update")
async def update_question(edit: QuestionEdit):
    return _require(await question_bank.update(edit.question_id, edit.model_dump(exclude={"question_id"})))


@router.post("/visibility")
async def set_visibility(req: QuestionVisibility):
    return _require(await question_bank.set_hidden(req.question_id, req.hidden))


@router.post("/resolve-reports")
async def resolve_reports(req: QuestionId):
    return _require(await question_bank.resolve_reports(req.question_id))


@router.post("/report")
async def report_question(report: QuestionReport):
    await question_bank.report(report.question, student_id=report.student_id, course_id=report.course_id,
                               reason=report.reason)
    return {"success": True}
