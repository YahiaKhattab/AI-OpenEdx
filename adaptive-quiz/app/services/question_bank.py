"""Checked questions, kept so other learners can use them without another AI call.

Three collections:
- question_bank:    one document per question and lecture text.
- seen_questions:   which learner has already been shown which question.
- question_reports: what learners say is wrong with a question, one report per learner and question.

A question belongs to the exact text of its lecture. When the text changes, the old
questions are no longer found, because they may not match the lecture any more.
"""
import hashlib
import json
from datetime import datetime, timezone

from pymongo.errors import DuplicateKeyError

from app.db.mongodb import get_db

# Raise this when the prompts or the checks change enough that old questions should not be reused.
BANK_VERSION = "bank-v1"

# What a learner's quiz needs. Everything else in the document is bookkeeping.
QUESTION_FIELDS = (
    "question", "options", "correct_answer", "explanation", "topic", "difficulty",
    "concept_focus", "question_family", "question_hash", "verified",
    "accepted_via_last_resort", "validation_reasons_at_accept",
)


def _tidy(text) -> str:
    return " ".join(str(text or "").split())


def question_hash(question: dict) -> str:
    """The same question gets the same hash, whatever the order of its options.

    The right answer is left out on purpose: the hash can reach the browser.
    """
    options = sorted(_tidy(text) for text in (question.get("options") or {}).values())
    content = json.dumps([_tidy(question.get("question")), options], ensure_ascii=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def lecture_key(text: str) -> str:
    return hashlib.sha256(_tidy(text).encode("utf-8")).hexdigest()[:16]


async def lecture_text_for(course_id: str, topic: str, source_text: str) -> str:
    """The text of the chosen lecture that teaches this topic.

    source_text holds every lecture the learner chose, joined together. Using one lecture
    lets learners who chose different lectures share the questions of the ones in common.
    """
    chosen = _tidy(source_text)
    texts = []
    async for item in get_db().course_content.find({"course_id": course_id, "active": True}):
        text = str(item.get("source_text") or "")
        topics = {_tidy(name) for name in item.get("topics") or []}
        if _tidy(topic) in topics and _tidy(text) and _tidy(text) in chosen:
            texts.append(text)
    return "\n\n".join(texts) or source_text


async def seen_hashes(student_id: str, course_id: str, topic: str) -> set[str]:
    query = {"student_id": student_id, "course_id": course_id, "topic": topic}
    return {seen["question_hash"] async for seen in get_db().seen_questions.find(query, {"question_hash": 1})}


async def candidates(
    *,
    student_id: str,
    course_id: str,
    topic: str,
    difficulty: int,
    lecture_text: str,
    clean_only: bool = False,
) -> list[dict]:
    """Questions this learner has never been shown, the least used first."""
    query = {
        "course_id": course_id,
        "topic": topic,
        "difficulty": int(difficulty),
        "lecture_key": lecture_key(lecture_text),
        "version": BANK_VERSION,
        "hidden": {"$ne": True},
        "question_hash": {"$nin": list(await seen_hashes(student_id, course_id, topic))},
    }
    if clean_only:
        query["accepted_via_last_resort"] = False
    found = get_db().question_bank.find(query).sort([("accepted_via_last_resort", 1), ("times_shown", 1), ("created_at", 1)])
    return [
        {field: item[field] for field in QUESTION_FIELDS if field in item}
        async for item in found.limit(50)
    ]


async def closest(
    *,
    student_id: str,
    course_id: str,
    topics: list[str],
    difficulty: int,
    source_text: str,
) -> dict | None:
    """When no AI can help: an unseen question on these topics, the first topic and nearest difficulty first."""
    db = get_db()
    chosen = _tidy(source_text)
    lectures = [
        str(item.get("source_text") or "")
        async for item in db.course_content.find({"course_id": course_id, "active": True})
    ]
    seen = [
        item["question_hash"]
        async for item in db.seen_questions.find({"student_id": student_id, "course_id": course_id, "topic": {"$in": topics}})
    ]
    found = [item async for item in db.question_bank.find({
        "course_id": course_id,
        "topic": {"$in": topics},
        "lecture_key": {"$in": [lecture_key(text) for text in lectures if _tidy(text) and _tidy(text) in chosen]},
        "version": BANK_VERSION,
        "hidden": {"$ne": True},
        "question_hash": {"$nin": seen},
    })]
    if not found:
        return None
    best = min(found, key=lambda item: (
        topics.index(item["topic"]) > 0,
        abs(item["difficulty"] - int(difficulty)),
        item["accepted_via_last_resort"],
        item["times_shown"],
    ))
    return {field: best[field] for field in QUESTION_FIELDS if field in best}


async def add(question: dict, *, course_id: str, lecture_text: str, hidden: bool = False) -> bool:
    """Keep a new question. One that no second model could check is only kept hidden, for the instructor."""
    question["question_hash"] = question_hash(question)
    if question.get("verified") is False and not hidden:
        return False
    key = lecture_key(lecture_text)
    item = {field: question[field] for field in QUESTION_FIELDS if field in question}
    item.update({
        "_id": f"{key}-{question['question_hash']}",
        "course_id": course_id,
        "lecture_key": key,
        "version": BANK_VERSION,
        "difficulty": int(question["difficulty"]),
        "accepted_via_last_resort": bool(question.get("accepted_via_last_resort")),
        "times_shown": 0,
        "open_reports": 0,
        "hidden": hidden,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    try:
        await get_db().question_bank.insert_one(item)
    except DuplicateKeyError:
        return False
    return True


async def mark_seen(question: dict, *, student_id: str, course_id: str) -> None:
    """Remember that this learner was shown the question."""
    db = get_db()
    shown = question.get("question_hash") or question_hash(question)
    try:
        result = await db.seen_questions.update_one(
            {"_id": f"{student_id}|{course_id}|{shown}"},
            {"$setOnInsert": {
                "student_id": student_id,
                "course_id": course_id,
                "topic": question.get("topic"),
                "question_hash": shown,
                "seen_at": datetime.now(timezone.utc).isoformat(),
            }},
            upsert=True,
        )
    except DuplicateKeyError:  # shown twice at the same moment
        return
    if result.upserted_id is not None:
        await db.question_bank.update_many(
            {"course_id": course_id, "question_hash": shown}, {"$inc": {"times_shown": 1}})


# ── Instructor review and student reports ──────────────────────────────────

async def lectures_in_use(course_id: str) -> list[dict]:
    """Every lecture of the course with its topics and the keys its questions are stored under."""
    lectures = [
        {"id": str(item["_id"]), "text": str(item.get("source_text") or ""), "active": item.get("active", True),
         "topics": [str(name).strip() for name in item.get("topics") or []]}
        async for item in get_db().course_content.find({"course_id": course_id})
    ]
    for lecture in lectures:
        lecture["keys"] = [lecture_key(lecture["text"])]
        # A topic taught in two lectures has questions about both texts together.
        for topic in lecture["topics"]:
            texts = [other["text"] for other in lectures if other["active"] and topic in other["topics"]]
            if len(texts) > 1:
                lecture["keys"].append(lecture_key("\n\n".join(texts)))
    return lectures


async def update(question_id: str, changes: dict) -> bool:
    """Save the instructor's version. The hash stays, so learners who saw the old one do not get it again."""
    result = await get_db().question_bank.update_one({"_id": question_id}, {"$set": {
        **changes, "verified": True, "edited_at": datetime.now(timezone.utc).isoformat()}})
    return bool(result.matched_count) and await resolve_reports(question_id)


async def set_hidden(question_id: str, hidden: bool) -> bool:
    result = await get_db().question_bank.update_one({"_id": question_id}, {"$set": {"hidden": hidden}})
    return bool(result.matched_count)


async def resolve_reports(question_id: str) -> bool:
    db = get_db()
    await db.question_reports.update_many({"question_id": question_id}, {"$set": {"resolved": True}})
    result = await db.question_bank.update_one({"_id": question_id}, {"$set": {"open_reports": 0}})
    return bool(result.matched_count)


async def report(question: dict, *, student_id: str, course_id: str, reason: str) -> None:
    """Store a learner's report. Reporting the same question again replaces the first report."""
    db = get_db()
    shown = question.get("question_hash") or question_hash(question)
    same_question = {"course_id": course_id, "question_hash": shown}
    item = await db.question_bank.find_one(same_question)
    if item is None:
        # Shown but never kept. The instructor still gets to see it.
        topic = str(question.get("topic") or "")
        text = next((lecture["text"] for lecture in await lectures_in_use(course_id) if topic in lecture["topics"]), "")
        await add(dict(question), course_id=course_id, lecture_text=text, hidden=True)
        item = await db.question_bank.find_one(same_question) or {"_id": ""}

    await db.question_reports.replace_one({"_id": f"{student_id}|{course_id}|{shown}"}, {
        "question_id": item["_id"], "course_id": course_id, "student_id": student_id,
        "reason": reason, "resolved": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }, upsert=True)
    waiting = await db.question_reports.count_documents({"question_id": item["_id"], "resolved": False})
    await db.question_bank.update_one({"_id": item["_id"]}, {"$set": {"open_reports": waiting}})
