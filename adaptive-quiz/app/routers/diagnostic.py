"""The starting level: a few questions about each new lecture."""
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from app.models.quiz import DiagnosticCompleteRequest, DiagnosticGenerateRequest
from app.services import question_bank
from app.services.adaptation import apply_diagnostic_results, make_content_key, plan_diagnostic_question
from app.services.next_question import question_or_wait, question_work
from app.services.question_writer import bank_question, generate_diagnostic_question_with_fallback
from app.services.student_state import load_state, mastery_label, save_state

router = APIRouter(prefix="/api/quiz", tags=["quiz"])


@router.post("/diagnostic/generate")
async def diagnostic_generate(req: DiagnosticGenerateRequest):
    """
    Generate the next diagnostic question using a two-stage plan:
      1. coverage
      2. uncertainty refinement
    """
    topics = req.topics or ([req.topic] if req.topic else [])
    if not topics:
        raise HTTPException(status_code=422, detail="No topics provided for diagnostic generation.")

    results_so_far = [r.model_dump() for r in req.results_so_far]

    try:
        plan = plan_diagnostic_question(
            topics=topics,
            results_so_far=results_so_far,
            question_index=req.question_index,
            target_questions=req.target_questions,
        )
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e))

    async def work() -> dict:
        # Only questions that passed every rule: a wrong difficulty would give a wrong level.
        question = await bank_question(
            student_id=req.student_id,
            course_id=req.course_id,
            topic=plan["topic"],
            difficulty=plan["difficulty"],
            source_text=req.source_text,
            clean_only=True,
        )
        if question is None:
            lecture_text = await question_bank.lecture_text_for(req.course_id, plan["topic"], req.source_text)
            question = await generate_diagnostic_question_with_fallback(
                topic=plan["topic"],
                difficulty=plan["difficulty"],
                source_text=lecture_text,
                course_id=req.course_id,
            )
            await question_bank.add(question, course_id=req.course_id, lecture_text=lecture_text)
        await question_bank.mark_seen(question, student_id=req.student_id, course_id=req.course_id)
        return question

    question = await question_or_wait(question_work(
        (req.student_id, req.course_id, "starting level"),
        (tuple(topics), req.question_index, len(results_so_far)),
        work,
    ))
    if question.get("still_preparing"):
        return question

    return {
        "success": True,
        "question": question,
        "question_index": req.question_index,
        "topic": plan["topic"],
        "difficulty": int(question.get("difficulty", plan["difficulty"])),
        "total_questions": plan["target_questions"],
        "coverage_goal": plan["coverage_goal"],
        "phase": plan["phase"],
        "lecture_baseline_preview": plan["lecture_baseline_preview"],
    }


@router.post("/diagnostic/complete")
async def diagnostic_complete(req: DiagnosticCompleteRequest):
    if not req.topics:
        raise HTTPException(status_code=422, detail="No topics provided.")

    state = await load_state(req.student_id, req.course_id, req.topics)

    results_as_dicts = [r.model_dump() for r in req.results]
    now_iso = datetime.now(timezone.utc).isoformat()

    state = apply_diagnostic_results(
        state=state,
        topics=req.topics,
        results=results_as_dicts,
        content_id=req.content_id,
        source_version=req.source_version,
    )

    content_key = make_content_key(req.content_id, req.source_version)
    state["diagnostic_status_by_content"][content_key]["timestamp"] = now_iso

    await save_state(state)

    status = state["diagnostic_status_by_content"][content_key]

    return {
        "success": True,
        "content_id": req.content_id,
        "content_key": content_key,
        "lecture_baseline": status["mastery"],
        "lecture_label": mastery_label(status["mastery"]),
        "topic_masteries": status["topic_masteries"],
        "topic_evidence_counts": status["topic_evidence_counts"],
        "topic_uncertainty": status["topic_uncertainty"],
        "topic_provisional_bands": status["topic_provisional_bands"],
        "topics_calibrated": req.topics,
        "correct_answers": sum(1 for r in req.results if r.correct),
        "total_questions": len(req.results),
        "expected_questions": status["expected_questions"],
        "coverage_goal": status["coverage_goal"],
    }
