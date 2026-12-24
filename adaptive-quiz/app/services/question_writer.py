"""Gets one question: from the question bank, or written by an AI and then saved there."""
import logging
import time

from app.services import question_bank
from app.services.ai_engine import (
    ensure_question_concept_focus,
    generate_question,
    generate_question_with_metadata,
)
from app.services.question_variety import (
    concept_dedupe_policy,
    concept_of,
    concept_repeats_too_soon,
    family_of,
    git_family_variety_policy,
    hash_of,
    question_family_repeats_too_soon,
)

logger = logging.getLogger(__name__)
LIVE_DEDUPE_MAX_ATTEMPTS = 3
LIVE_RETRY_TIME_LIMIT_SECONDS = 15  # after this, a similar question beats a longer wait
DIAGNOSTIC_FAST_PATH_MAX_ATTEMPTS = 3


def _hash_preview(question_hash: str) -> str:
    return question_hash[:12] if question_hash else "unknown"


async def _generate_question_with_soft_dedupe(
    topic: str,
    difficulty: int,
    source_text: str,
    course_id: str,
    recent_hashes: list[str],
    recent_concepts: list[str] | None = None,
    recent_families: list[str] | None = None,
    target_questions: int | None = None,
    mode: str | None = None,
    git_workflow_scope: bool = False,
    max_live_attempts: int | None = None,
    max_provider_model_attempts: int | None = None,
    allow_last_resort: bool = True,
    allow_dedupe_relaxation: bool = True,
    question_position: int | None = None,
) -> dict:
    recent_hash_set = set(recent_hashes)
    concept_policy = concept_dedupe_policy(target_questions, mode)
    concept_attempts = int(concept_policy.get("live_attempts", 1) or 1) if recent_concepts else 1
    family_policy = git_family_variety_policy(target_questions, mode)
    family_attempts = int(family_policy.get("live_attempts", 1) or 1) if git_workflow_scope and recent_families else 1
    attempts = max(LIVE_DEDUPE_MAX_ATTEMPTS if recent_hash_set else 1, concept_attempts, family_attempts)
    if max_live_attempts is not None:
        attempts = max(1, min(attempts, int(max_live_attempts)))
    generation_profile = (
        "git_challenge"
        if git_workflow_scope and str(mode or "").strip().lower() == "challenge"
        else "default"
    )

    started_at = time.monotonic()
    for attempt in range(1, attempts + 1):
        question = await generate_question(
            topic=topic,
            difficulty=difficulty,
            source_text=source_text,
            course_id=course_id,
            generation_profile=generation_profile,
            max_provider_model_attempts=max_provider_model_attempts,
            allow_last_resort=allow_last_resort,
        )
        question = ensure_question_concept_focus(question, course_id=course_id)
        question_hash = hash_of(question)
        concept_focus = concept_of(question)
        question_family = family_of(question, course_id=course_id)
        hash_duplicate = question_hash in recent_hash_set
        concept_duplicate = concept_repeats_too_soon(
            concept_focus,
            recent_concepts or [],
            target_questions=target_questions,
            mode=mode,
        )
        family_duplicate = git_workflow_scope and question_family_repeats_too_soon(
            question_family,
            recent_families or [],
            target_questions=target_questions,
            mode=mode,
        )

        if not hash_duplicate and not concept_duplicate and not family_duplicate:
            return question

        if hash_duplicate:
            logger.info(
                "[DEDUPE] Live repeat detected course=%s topic=%s difficulty=%s attempt=%s hash=%s",
                course_id,
                topic,
                difficulty,
                attempt,
                _hash_preview(question_hash),
            )

        if concept_duplicate:
            logger.info(
                "[CONCEPT] Live concept repeat course=%s topic=%s difficulty=%s attempt=%s concept=%s",
                course_id,
                topic,
                difficulty,
                attempt,
                concept_focus or "unknown",
            )

        if family_duplicate:
            logger.info(
                "[FAMILY] Live Git family repeat course=%s topic=%s difficulty=%s attempt=%s family=%s",
                course_id,
                topic,
                difficulty,
                attempt,
                question_family or "unknown",
            )

        if generation_profile == "git_challenge" and not hash_duplicate:
            if concept_duplicate or family_duplicate:
                logger.info(
                    "[CHALLENGE] Git accepting repeated family for reliability topic=%s family=%s question_position=%s",
                    topic,
                    question_family or concept_focus or "unknown",
                    question_position or "unknown",
                )
            return question

        if attempt < attempts and time.monotonic() - started_at < LIVE_RETRY_TIME_LIMIT_SECONDS:
            retry_reason = "hash_concept_or_family"
            logger.info(
                "[DEDUPE] Live retry course=%s topic=%s difficulty=%s attempt=%s reason=%s",
                course_id,
                topic,
                difficulty,
                attempt + 1,
                retry_reason,
            )
            continue

        if generation_profile == "git_challenge" and hash_duplicate:
            logger.info(
                "[DEDUPE] Git live exact duplicate blocked course=%s topic=%s difficulty=%s attempts=%s hash=%s",
                course_id,
                topic,
                difficulty,
                attempts,
                _hash_preview(question_hash),
            )
            raise ValueError("Exact duplicate Git question blocked before fallback.")

        if not allow_dedupe_relaxation:
            logger.info(
                "[DEDUPE] Live dedupe blocked pending Git topic fallback course=%s topic=%s difficulty=%s attempts=%s concept=%s family=%s",
                course_id,
                topic,
                difficulty,
                attempts,
                concept_focus or "unknown",
                question_family or "unknown",
            )
            raise ValueError("Live dedupe repeat blocked before Git topic fallback.")
        logger.info(
            "[DEDUPE] Live dedupe relaxed course=%s topic=%s difficulty=%s attempts=%s concept=%s family=%s",
            course_id,
            topic,
            difficulty,
            attempts,
            concept_focus or "unknown",
            question_family or "unknown",
        )
        return question

    raise RuntimeError("Soft dedupe generation exhausted unexpectedly.")


async def bank_question(
    *,
    student_id: str,
    course_id: str,
    topic: str,
    difficulty: int,
    source_text: str,
    recent_concepts: list[str] | None = None,
    recent_families: list[str] | None = None,
    target_questions: int | None = None,
    mode: str | None = None,
    git_workflow_scope: bool = False,
    clean_only: bool = False,
) -> dict | None:
    """A checked question this learner has never been shown, or None."""
    lecture_text = await question_bank.lecture_text_for(course_id, topic, source_text)
    for question in await question_bank.candidates(
        student_id=student_id,
        course_id=course_id,
        topic=topic,
        difficulty=difficulty,
        lecture_text=lecture_text,
        clean_only=clean_only,
    ):
        if concept_repeats_too_soon(
            concept_of(question),
            recent_concepts or [],
            target_questions=target_questions,
            mode=mode,
        ):
            continue
        if git_workflow_scope and question_family_repeats_too_soon(
            family_of(question, course_id=course_id),
            recent_families or [],
            target_questions=target_questions,
            mode=mode,
        ):
            continue
        logger.info("[BANK] Reused topic=%s difficulty=%s", topic, difficulty)
        return question

    logger.info("[BANK] Nothing new for this learner topic=%s difficulty=%s", topic, difficulty)
    return None


async def write_question(
    *,
    student_id: str,
    course_id: str,
    topic: str,
    source_text: str,
    **options,
) -> dict:
    """Ask the AI for a new question and keep it in the bank."""
    lecture_text = await question_bank.lecture_text_for(course_id, topic, source_text)
    question = await _generate_question_with_soft_dedupe(
        topic=topic,
        source_text=lecture_text,
        course_id=course_id,
        recent_hashes=list(await question_bank.seen_hashes(student_id, course_id, topic)),
        **options,
    )
    is_kept = await question_bank.add(question, course_id=course_id, lecture_text=lecture_text)
    logger.info("[BANK] %s topic=%s difficulty=%s", "Added" if is_kept else "Not added", topic, question.get("difficulty"))
    return question


async def bank_or_new_question(
    *,
    state: dict,
    course_id: str,
    topic: str,
    difficulty: int,
    source_text: str,
) -> tuple[dict, str]:
    """One more question on a topic, for guided steps and similar questions."""
    request = {
        "student_id": state["student_id"],
        "course_id": course_id,
        "topic": topic,
        "difficulty": difficulty,
        "source_text": source_text,
    }
    question = await bank_question(**request)
    source = "bank" if question else "generated"
    if question is None:
        try:
            question = await write_question(**request)
        except ValueError:
            question = await question_bank.closest(
                student_id=state["student_id"], course_id=course_id, topics=[topic],
                difficulty=difficulty, source_text=source_text)
            if question is None:
                raise
            source = "bank"
    await question_bank.mark_seen(question, student_id=state["student_id"], course_id=course_id)
    return question, source


async def generate_diagnostic_question_with_fallback(
    topic: str,
    difficulty: int,
    source_text: str,
    course_id: str | None = None,
) -> dict:
    async def _attempt_with_budget(target_difficulty: int) -> tuple[str, dict | None, dict | None]:
        try:
            question, metadata = await generate_question_with_metadata(
                topic=topic,
                difficulty=target_difficulty,
                source_text=source_text,
                course_id=course_id,
                max_provider_model_attempts=DIAGNOSTIC_FAST_PATH_MAX_ATTEMPTS,
                allow_internal_fallback=False,
                generation_profile="diagnostic",
            )
        except ValueError:
            logger.info(
                "[DIAG] Planned difficulty budget exhausted topic=%s difficulty=%s",
                topic,
                target_difficulty,
            )
            return "failure", None, None

        is_clean = not metadata.get("used_last_resort")
        logger.info(
            "[DIAG] Diagnostic fast-path success topic=%s difficulty=%s clean=%s",
            topic,
            int(question.get("difficulty", target_difficulty)),
            is_clean,
        )
        return ("clean" if is_clean else "reserve"), question, metadata

    planned_outcome, planned_question, planned_metadata = await _attempt_with_budget(int(difficulty))
    if planned_outcome == "clean" and planned_question is not None:
        return planned_question

    lower_difficulty = max(1, int(difficulty) - 1)
    if lower_difficulty < int(difficulty):
        retry_reason = "last_resort" if planned_outcome == "reserve" else "budget_exhausted"
        logger.info(
            "[DIAG] Retrying lower difficulty topic=%s from=%s to=%s reason=%s",
            topic,
            difficulty,
            lower_difficulty,
            retry_reason,
        )
        lower_outcome, lower_question, lower_metadata = await _attempt_with_budget(lower_difficulty)
        if lower_outcome == "clean" and lower_question is not None:
            logger.info(
                "[DIAG] Lower-difficulty fallback succeeded topic=%s difficulty=%s",
                topic,
                int(lower_question.get("difficulty", lower_difficulty)),
            )
            return lower_question
        if lower_outcome == "reserve" and lower_question is not None:
            logger.info(
                "[DIAG] Using reserve candidate topic=%s difficulty=%s source=%s",
                topic,
                int(lower_question.get("difficulty", lower_difficulty)),
                (lower_metadata or {}).get("source", "unknown"),
            )
            return lower_question

    if planned_outcome == "reserve" and planned_question is not None:
        logger.info(
            "[DIAG] Using reserve candidate topic=%s difficulty=%s source=%s",
            topic,
            int(planned_question.get("difficulty", difficulty)),
            (planned_metadata or {}).get("source", "unknown"),
        )
        return planned_question

    raise ValueError(f"Diagnostic generation failed at difficulty {difficulty}.")
