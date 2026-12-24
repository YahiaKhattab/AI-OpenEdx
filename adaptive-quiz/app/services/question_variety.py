"""Keeps a session varied: which ideas came up recently, and when one may come again."""
from app.services import question_bank
from app.services.ai_engine import derive_concept_focus, derive_question_family

CONCEPT_DEDUPE_SESSION_SCAN_LIMIT = 12


def hash_of(question: dict) -> str:
    question_hash = str(question.get("question_hash", "")).strip()
    if question_hash:
        return question_hash
    return question_bank.question_hash(question)


def normalized_concept_focus(value: str | None) -> str:
    return str(value or "").strip().lower()


def normalized_question_family(value: str | None) -> str:
    return str(value or "").strip().lower()


def concept_of(question: dict) -> str | None:
    if not isinstance(question, dict):
        return None

    concept_focus = normalized_concept_focus(question.get("concept_focus"))
    if concept_focus:
        return concept_focus

    concept_focus = normalized_concept_focus(derive_concept_focus(question))
    if concept_focus:
        question["concept_focus"] = concept_focus
        return concept_focus

    return None


def family_of(question: dict, course_id: str | None = None) -> str | None:
    if not isinstance(question, dict):
        return None

    question_family = normalized_question_family(question.get("question_family"))
    if question_family:
        return question_family

    question_family = normalized_question_family(derive_question_family(question, course_id))
    if question_family:
        question["question_family"] = question_family
        return question_family

    return None


def concept_dedupe_policy(
    target_questions: int | None,
    mode: str | None,
) -> dict[str, int | bool]:
    normalized_mode = str(mode or "").strip().lower()
    try:
        total = int(target_questions or 0)
    except (TypeError, ValueError):
        total = 0

    if total <= 0:
        total = 10

    if total <= 5:
        return {
            "recent_window": 3 if normalized_mode == "challenge" else 2,
            "avoid_anywhere": True,
            "live_attempts": 2,
        }

    if total <= 8 or normalized_mode == "challenge":
        return {
            "recent_window": 2,
            "avoid_anywhere": False,
            "live_attempts": 2,
        }

    return {
        "recent_window": 1,
        "avoid_anywhere": False,
        "live_attempts": 1,
    }


def git_family_variety_policy(
    target_questions: int | None,
    mode: str | None,
) -> dict[str, int | bool]:
    normalized_mode = str(mode or "").strip().lower()
    try:
        total = int(target_questions or 0)
    except (TypeError, ValueError):
        total = 0

    if total <= 0:
        total = 10

    if total <= 5:
        return {
            "recent_window": 4 if normalized_mode == "challenge" else 3,
            "avoid_anywhere": True,
            "live_attempts": 3,
        }

    if total <= 8 or normalized_mode == "challenge":
        return {
            "recent_window": 3,
            "avoid_anywhere": False,
            "live_attempts": 2,
        }

    return {
        "recent_window": 2,
        "avoid_anywhere": False,
        "live_attempts": 1,
    }


def recent_concept_focuses_from_question_log(question_log: list[dict] | None) -> list[str]:
    concepts: list[str] = []

    for entry in question_log or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("is_recovery_step") or entry.get("counts_toward_session_score") is False:
            continue

        concept_focus = concept_of(entry)
        if not concept_focus:
            continue
        concepts.append(concept_focus)

    return concepts[-CONCEPT_DEDUPE_SESSION_SCAN_LIMIT:]


def recent_question_families_from_question_log(
    question_log: list[dict] | None,
    *,
    course_id: str | None = None,
) -> list[str]:
    families: list[str] = []

    for entry in question_log or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("is_recovery_step") or entry.get("counts_toward_session_score") is False:
            continue

        question_family = family_of(entry, course_id=course_id)
        if not question_family:
            continue
        families.append(question_family)

    return families[-CONCEPT_DEDUPE_SESSION_SCAN_LIMIT:]


def concept_repeats_too_soon(
    concept_focus: str | None,
    recent_concepts: list[str],
    *,
    target_questions: int | None,
    mode: str | None,
) -> bool:
    concept_focus = normalized_concept_focus(concept_focus)
    if not concept_focus or not recent_concepts:
        return False

    policy = concept_dedupe_policy(target_questions, mode)
    recent_window = int(policy.get("recent_window", 0) or 0)
    avoid_anywhere = bool(policy.get("avoid_anywhere"))

    if avoid_anywhere and concept_focus in recent_concepts:
        return True

    return concept_focus in recent_concepts[-recent_window:] if recent_window > 0 else False


def question_family_repeats_too_soon(
    question_family: str | None,
    recent_families: list[str],
    *,
    target_questions: int | None,
    mode: str | None,
) -> bool:
    question_family = normalized_question_family(question_family)
    if not question_family or not recent_families:
        return False

    policy = git_family_variety_policy(target_questions, mode)
    recent_window = int(policy.get("recent_window", 0) or 0)
    avoid_anywhere = bool(policy.get("avoid_anywhere"))

    if avoid_anywhere and question_family in recent_families:
        return True

    return question_family in recent_families[-recent_window:] if recent_window > 0 else False
