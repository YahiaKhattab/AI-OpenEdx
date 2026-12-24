"""Help after an answer: explanations, guided steps and similar questions."""
import logging
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, HTTPException

from app.db.mongodb import get_db
from app.models.quiz import (
    GenerateRequest,
    RecoveryDeclineRequest,
    RecoveryStartRequest,
    RecoverySubmitRequest,
)
from app.services.adaptation import normalize_confidence_level
from app.services.ai_engine import (
    generate_concept_bridge,
    generate_simple_explanation,
    generate_step_by_step_explanation,
    generate_worked_example_support,
)
from app.services.common import dedupe_keep_order
from app.services.question_variety import concept_of, family_of
from app.services.question_writer import bank_or_new_question
from app.services.recovery import (
    RECOVERY_REASON_THOUGHTFUL,
    activate_recovery_step,
    build_worked_example_fallback,
    build_worked_example_payload,
    clear_recovery_state,
    generate_recovery_practice_question,
    normalize_recovery_time_context,
    recovery_reason_label,
    select_worked_example_question,
    update_recovery_offer_question_log,
)
from app.services.session_history import append_question_log
from app.services.student_state import load_state, save_state, with_topic_level

router = APIRouter(prefix="/api/quiz", tags=["quiz"])
logger = logging.getLogger(__name__)


@router.post("/support/recovery/start")
async def support_recovery_start(req: RecoveryStartRequest):
    if not req.session_id:
        raise HTTPException(status_code=400, detail="Recovery step requires an active session.")

    state = await load_state(req.student_id, req.course_id, [req.topic])
    offer = state.get("pending_recovery_offer") or {}
    if (
        offer.get("session_id") != req.session_id
        or offer.get("topic") != req.topic
    ):
        raise HTTPException(status_code=409, detail="Recovery step is not available for this question.")

    if offer.get("status") == "primer_shown" and isinstance(offer.get("worked_example_primer"), dict):
        return {
            "success": True,
            "worked_example_primer": offer.get("worked_example_primer"),
            "recovery_topic": req.topic,
            "recovery_reason": offer.get("trigger_reason"),
            "recovery_reason_label": recovery_reason_label(offer.get("trigger_reason")),
        }

    if offer.get("status") != "offered":
        raise HTTPException(status_code=409, detail="Recovery step is not available for this question.")

    try:
        example_question, source = await select_worked_example_question(
            state=state,
            course_id=req.course_id,
            topic=req.topic,
            difficulty=int(offer.get("difficulty", req.difficulty)),
            source_text=req.source_text,
        )
    except Exception:
        raise HTTPException(status_code=503, detail="Could not prepare the worked example just now.")

    try:
        support = await generate_worked_example_support(
            topic=req.topic,
            question=str(example_question.get("question") or "").strip(),
            options=example_question.get("options", {}) or {},
            correct_answer=str(example_question.get("correct_answer") or "").strip(),
            explanation=str(example_question.get("explanation") or "").strip(),
        )
    except Exception:
        support = build_worked_example_fallback(example_question)

    worked_example_primer = build_worked_example_payload(example_question, support, source)
    offer["status"] = "primer_shown"
    offer["worked_example_primer"] = worked_example_primer
    offer["primer_shown_at"] = datetime.now(timezone.utc).isoformat()
    state["pending_recovery_offer"] = offer
    await save_state(state)
    await update_recovery_offer_question_log(
        session_id=req.session_id,
        question_logged_at=offer.get("question_logged_at"),
        patch={
            "worked_example_primer_shown": True,
            "worked_example_primer_source": source,
            "worked_example_primer_choice": "primer_viewed",
        },
    )

    logger.info(
        "[RECOVERY] Primer shown session=%s topic=%s source=%s reason=%s",
        req.session_id,
        req.topic,
        source,
        offer.get("trigger_reason"),
    )

    return {
        "success": True,
        "worked_example_primer": worked_example_primer,
        "recovery_topic": req.topic,
        "recovery_reason": offer.get("trigger_reason"),
        "recovery_reason_label": recovery_reason_label(offer.get("trigger_reason")),
    }


@router.post("/support/recovery/decline")
async def support_recovery_decline(req: RecoveryDeclineRequest):
    state = await load_state(req.student_id, req.course_id, [req.topic])
    offer = state.get("pending_recovery_offer") or {}
    if offer.get("session_id") == req.session_id and offer.get("topic") == req.topic:
        if offer.get("status") == "primer_shown":
            await update_recovery_offer_question_log(
                session_id=req.session_id,
                question_logged_at=offer.get("question_logged_at"),
                patch={
                    "worked_example_primer_shown": True,
                    "worked_example_primer_source": (
                        (offer.get("worked_example_primer") or {}).get("source")
                    ),
                    "worked_example_primer_choice": "continue_to_quiz",
                },
            )
        clear_recovery_state(state)
        await save_state(state)
        logger.info("[RECOVERY] Declined session=%s topic=%s", req.session_id, req.topic)

    return {"success": True}


@router.post("/support/recovery/practice")
async def support_recovery_practice(req: RecoveryStartRequest):
    if not req.session_id:
        raise HTTPException(status_code=400, detail="Recovery practice requires an active session.")

    state = await load_state(req.student_id, req.course_id, [req.topic])
    offer = state.get("pending_recovery_offer") or {}
    if (
        offer.get("session_id") != req.session_id
        or offer.get("topic") != req.topic
        or offer.get("status") != "primer_shown"
    ):
        raise HTTPException(status_code=409, detail="Recovery practice is not available for this question.")

    try:
        question, generated_difficulty = await generate_recovery_practice_question(
            state=state,
            offer=offer,
            req=req,
        )
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e))

    guided_explanation = ""
    try:
        guided_explanation = await generate_simple_explanation(
            topic=req.topic,
            question=req.question_text,
            explanation=req.explanation,
        )
    except Exception:
        guided_explanation = (
            "Keep the core idea in mind, compare the choices carefully, and eliminate anything "
            "that does not fit the concept."
        )

    question["recovery_intro_title"] = "Short reminder"
    question["recovery_intro_text"] = guided_explanation

    await update_recovery_offer_question_log(
        session_id=req.session_id,
        question_logged_at=offer.get("question_logged_at"),
        patch={
            "worked_example_primer_shown": True,
            "worked_example_primer_source": ((offer.get("worked_example_primer") or {}).get("source")),
            "worked_example_primer_choice": "practice_one_yourself",
        },
    )
    activate_recovery_step(
        state,
        session_id=req.session_id,
        topic=req.topic,
        trigger_reason=offer.get("trigger_reason", RECOVERY_REASON_THOUGHTFUL),
        recovery_difficulty=generated_difficulty,
        recovery_question_id=str(question.get("question", ""))[:80],
    )
    await save_state(state)

    logger.info(
        "[RECOVERY] Practice started session=%s topic=%s difficulty=%s reason=%s",
        req.session_id,
        req.topic,
        generated_difficulty,
        offer.get("trigger_reason"),
    )

    return {
        "success": True,
        "question": {**question, "topic_mastery": state["topic_mastery"].get(req.topic, 0.5)},
        "recovery_topic": req.topic,
        "recovery_reason": offer.get("trigger_reason"),
        "recovery_reason_label": recovery_reason_label(offer.get("trigger_reason")),
    }


@router.post("/support/recovery/submit")
async def support_recovery_submit(req: RecoverySubmitRequest):
    if not req.session_id:
        raise HTTPException(status_code=400, detail="Recovery answer requires an active session.")

    recovery_topic = str(req.recovery_for_topic or req.topic).strip()
    state = await load_state(req.student_id, req.course_id, [recovery_topic or req.topic])
    active_recovery = state.get("active_recovery_step") or {}
    if (
        active_recovery.get("session_id") != req.session_id
        or active_recovery.get("topic") != recovery_topic
    ):
        raise HTTPException(status_code=409, detail="No active recovery step is available.")

    is_correct = req.selected_answer == req.correct_answer
    normalized_confidence = normalize_confidence_level(req.confidence)
    question_entry = {
        "question_id": req.question_id,
        "question_text": req.question_text or req.question_id,
        "options": req.options or {},
        "explanation": req.explanation or "",
        "topic": req.topic,
        "difficulty": req.difficulty,
        "selected_answer": req.selected_answer,
        "correct_answer": req.correct_answer,
        "is_correct": is_correct,
        "time_spent_ms": req.time_spent_ms,
        "time_context": normalize_recovery_time_context(req.time_context) or "unknown",
        "confidence": normalized_confidence,
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "support_features_shown": [],
        "is_recovery_step": True,
        "recovery_for_topic": recovery_topic,
        "recovery_trigger_reason": active_recovery.get("trigger_reason"),
        "recovery_outcome": "recovered" if is_correct else "still_needs_review",
        "counts_toward_session_score": False,
    }
    question_entry["concept_focus"] = concept_of(question_entry)
    question_entry["question_family"] = family_of(question_entry, course_id=req.course_id)
    await append_question_log(
        session_id=req.session_id,
        question_entry=question_entry,
        is_correct=is_correct,
        time_spent_ms=req.time_spent_ms,
        question_difficulty=req.difficulty,
        end_difficulty=state.get("current_difficulty", req.difficulty),
        counts_toward_session=False,
    )

    clear_recovery_state(state)
    await save_state(state)

    logger.info(
        "[RECOVERY] Completed session=%s topic=%s correct=%s",
        req.session_id,
        recovery_topic,
        is_correct,
    )

    return {
        "success": True,
        "is_correct": is_correct,
        "correct_answer": req.correct_answer,
        "explanation": req.explanation or "",
        "support_features": ["explain_simpler", "explain_step_by_step"],
        "session_complete": False,
        "recovery_step_result": True,
        "recovery_result_message": (
            "That recovery step showed the concept is starting to click. We'll return to the normal quiz now."
            if is_correct
            else "That recovery step still showed some difficulty. We'll return to the quiz and keep this topic in view."
        ),
        "recovery_topic": recovery_topic,
        "recovery_outcome": "recovered" if is_correct else "still_needs_review",
    }


@router.post("/support/explain")
async def support_explain(data: dict):
    """Generate a simpler explanation for a question the student got wrong."""
    topic       = data.get("topic", "this topic")
    question    = data.get("question", "")
    explanation = data.get("explanation", "")

    try:
        simpler = await generate_simple_explanation(
            topic=topic,
            question=question,
            explanation=explanation
        )
        return {"simpler_explanation": simpler}

    except Exception:
        return {
            "simpler_explanation": explanation + "\n\n(Tip: Try breaking this concept into smaller steps.)"
        }


@router.post("/support/explain_step_by_step")
async def support_explain_step_by_step(data: dict):
    """Generate a compact structured step-by-step explanation on demand."""
    topic = data.get("topic", "this topic")
    question = data.get("question", "")
    explanation = data.get("explanation", "")
    options = data.get("options") or {}
    selected_answer = data.get("selected_answer", "")
    correct_answer = data.get("correct_answer", "")

    try:
        step_by_step = await generate_step_by_step_explanation(
            topic=topic,
            question=question,
            explanation=explanation,
            options=options,
            selected_answer=selected_answer,
            correct_answer=correct_answer,
        )
        return {"step_by_step_explanation": step_by_step}

    except Exception:
        return {
            "step_by_step_explanation": {
                "intro": "Here is a clearer way to reason through it:",
                "steps": [
                    {
                        "title": "Identify the concept",
                        "text": "Start with the concept or situation described in the question."
                    },
                    {
                        "title": "Use the key cue",
                        "text": explanation or "Use the main clue in the question and compare it with the answer options."
                    },
                    {
                        "title": "Choose the best option",
                        "text": "The correct answer follows the cue described in the explanation."
                    },
                ],
                "takeaway": "The correct answer follows from the key concept explained above."
            }
        }


def _topic_index(topics: list, topic: str) -> int:
    target = str(topic or "").strip().lower()
    if not target:
        return -1
    for index, item in enumerate(topics or []):
        if str(item or "").strip().lower() == target:
            return index
    return -1


async def _resolve_concept_bridge_content(data: dict) -> dict:
    course_id = str(data.get("course_id") or "").strip()
    from_topic = str(data.get("from_topic") or "").strip()
    to_topic = str(data.get("to_topic") or data.get("topic") or "").strip()
    content_id = str(data.get("content_id") or "").strip()
    selected_content_ids = [
        str(item or "").strip()
        for item in (data.get("selected_content_ids") or [])
        if str(item or "").strip()
    ]
    candidate_ids = dedupe_keep_order(([content_id] if content_id else []) + selected_content_ids)

    if not course_id or not candidate_ids:
        return {}

    db = get_db()
    for candidate_id in candidate_ids:
        try:
            oid = ObjectId(candidate_id)
        except Exception:
            continue

        doc = await db.course_content.find_one({
            "_id": oid,
            "course_id": course_id,
            "active": True,
        })
        if not doc:
            continue

        topics = doc.get("topics") or []
        from_index = _topic_index(topics, from_topic)
        to_index = _topic_index(topics, to_topic)
        if from_index == -1 or to_index == -1 or from_index >= to_index:
            continue

        return {
            "content_id": str(doc["_id"]),
            "content_title": str(doc.get("title") or data.get("content_title") or ""),
            "content_topics": topics,
            "source_text": str(doc.get("source_text") or ""),
        }

    return {}


@router.post("/support/concept_bridge")
async def support_concept_bridge(data: dict):
    """Generate a short on-demand bridge from an earlier selected-content topic to the current mistaken topic."""
    from_topic = str(data.get("from_topic") or "").strip()
    to_topic = str(data.get("to_topic") or data.get("topic") or "this topic").strip()
    resolved_content = await _resolve_concept_bridge_content(data)
    content_title = (
        resolved_content.get("content_title")
        or str(data.get("content_title") or "").strip()
    )

    try:
        bridge = await generate_concept_bridge(
            from_topic=from_topic,
            to_topic=to_topic,
            question=str(data.get("question_text") or data.get("question") or ""),
            explanation=str(data.get("explanation") or ""),
            options=data.get("options") or {},
            selected_answer=str(data.get("selected_answer") or ""),
            correct_answer=str(data.get("correct_answer") or ""),
            source_text=str(resolved_content.get("source_text") or ""),
            content_title=content_title,
        )
        bridge["from_topic"] = bridge.get("from_topic") or from_topic
        bridge["to_topic"] = bridge.get("to_topic") or to_topic
        bridge["content_title"] = bridge.get("content_title") or content_title
        bridge["content_id"] = resolved_content.get("content_id") or str(data.get("content_id") or "")
        return {"concept_bridge": bridge}

    except Exception:
        logger.exception(
            "Concept bridge generation failed course=%s from_topic=%s to_topic=%s",
            data.get("course_id"),
            from_topic,
            to_topic,
        )
        return {
            "concept_bridge": {
                "from_topic": from_topic,
                "to_topic": to_topic,
                "content_title": content_title,
                "intro": "Here is a simple bridge between the earlier idea and this question.",
                "steps": [
                    {
                        "title": "Earlier idea",
                        "text": f"Start with the earlier idea: {from_topic or 'the related earlier concept'}."
                    },
                    {
                        "title": "Connection",
                        "text": f"A useful connection is how that earlier idea helps frame {to_topic or 'the current topic'}."
                    },
                    {
                        "title": "Apply it here",
                        "text": str(data.get("explanation") or "Use the explanation to match the question cue to the correct concept.")
                    },
                ],
                "takeaway": "The current topic becomes easier when this earlier idea is connected to the question cue."
            }
        }


@router.post("/support/similar")
async def support_similar(req: GenerateRequest):
    """Generate a similar question on the same topic — one more like this."""
    try:
        question, _ = await bank_or_new_question(
            state={"student_id": req.student_id},
            course_id=req.course_id,
            topic=req.topic,
            difficulty=req.difficulty,
            source_text=req.source_text,
        )
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e))
    return await with_topic_level(question, req.student_id, req.course_id)
