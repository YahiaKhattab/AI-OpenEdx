from fastapi import APIRouter, HTTPException
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import asyncio
import hashlib
import logging
import time
from bson import ObjectId
from app.models.quiz import (
    GenerateRequest, SubmitRequest, SubmitResponse, MasteryResponse,
    ContentItem, ContentListResponse, ContentUpdateRequest, ContentToggleRequest,
    DiagnosticGenerateRequest, DiagnosticCompleteRequest,
    DiagnosticItem, SessionFinalizeRequest, RecoveryStartRequest,
    RecoveryDeclineRequest, RecoverySubmitRequest, SessionResumeRequest,
    SessionRetireRequest,
)
from app.services.adaptation import (
    get_initial_student_state,
    explain_mastery_change,
    process_answer,
    normalize_confidence_level,
    select_next_topic,
    select_difficulty,
    make_content_key,
    is_content_diagnosed,
    apply_diagnostic_results,
    diagnostic_target_question_count,
    diagnostic_coverage_goal,
    plan_diagnostic_question,
    select_session_start_difficulty,
    TARGET_BAND,
)
from app.services.ai_engine import (
    generate_question,
    generate_question_with_metadata,
    generate_concept_bridge,
    generate_simple_explanation,
    generate_step_by_step_explanation,
    generate_worked_example_support,
    extract_content_metadata,
    derive_concept_focus,
    derive_question_family,
    ensure_question_concept_focus,
    is_csen603_git_workflow_scope,
)
from app.services import question_bank
from app.config import MASTERY_RULE
from app.services.pdf_parser import extract_text_from_pdf_base64
from app.db.mongodb import get_db

router = APIRouter(prefix="/api/quiz", tags=["quiz"])
SESSION_ORIGIN_STANDARD = "standard"
SESSION_ORIGIN_FOLLOWUP = "followup"
logger = logging.getLogger(__name__)
# Questions being found or written, by learner and session. Open edX's web server gives up on a
# request after about 60 seconds, so a slow question outlives the request that asked for it:
# the reply says "still preparing", the page asks again, and it gets this same question.
_QUESTION_WORK: dict[tuple, tuple[tuple, asyncio.Task]] = {}
QUESTION_WORK_LIMIT = 500
REPLY_WITHIN_SECONDS = 40
STILL_PREPARING = {"success": False, "still_preparing": True}
LIVE_DEDUPE_MAX_ATTEMPTS = 3
LIVE_RETRY_TIME_LIMIT_SECONDS = 15  # after this, a similar question beats a longer wait
CONCEPT_DEDUPE_SESSION_SCAN_LIMIT = 12
CHALLENGE_READY_AVG_MASTERY = TARGET_BAND[0]
CHALLENGE_NOT_READY_ERROR = "challenge_not_ready"
DIAGNOSTIC_FAST_PATH_MAX_ATTEMPTS = 3
GIT_OPENING_CHALLENGE_SAFE_BUCKET_ORDER = (
    "local_vs_remote",
    "git_workflow_basics",
    "distributed_vcs",
    "commit_quality",
    "ci_cd_fundamentals",
    "merge_conflicts",
    "branching_and_merging",
)
GIT_OPENING_CHALLENGE_MAX_LIVE_ATTEMPTS = 1
GIT_CHALLENGE_LIVE_PROVIDER_ATTEMPT_BUDGET = 6
GIT_CHALLENGE_CONCEPT_REPEAT_TOKEN = "local_vs_remote_repo"
GIT_CHALLENGE_FRAGILE_FALLBACK_BUCKETS = {
    "commit_quality",
    "ci_cd_fundamentals",
    "merge_conflicts",
}
RECOVERY_SUPPORT_MESSAGE = (
    "You seem to be struggling with this concept. I can simplify it and give you one focused "
    "recovery question before we continue."
)
RECOVERY_THOUGHTFUL_RESPONSE_MS = 90_000
RECOVERY_REASON_THOUGHTFUL = "thoughtful_wrong_answer"
RECOVERY_REASON_REPEATED = "repeated_wrong_topic"
RECOVERY_REVIEW_PRESSURE_THRESHOLD = 1.0
SESSION_RESUME_WINDOW = timedelta(days=7)
RECOVERY_CONFIDENCE_TIME_THRESHOLDS_MS = {
    "low": 105_000,
    "medium": 75_000,
    "high": 45_000,
}


def _state_key(student_id: str, course_id: str) -> dict:
    return {"student_id": student_id, "course_id": course_id}


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


async def _resolve_content_scope(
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
        "content_ids": _dedupe_keep_order(resolved_content_ids),
        "topics": _dedupe_keep_order([
            str(topic).strip()
            for topic in resolved_topics
            if str(topic).strip()
        ]),
        "source_text": resolved_source_text.strip(),
        "titles": _dedupe_keep_order([
            str(title).strip()
            for title in resolved_titles
            if str(title).strip()
        ]),
    }


def _is_resumable_session_doc(doc: dict | None) -> bool:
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

    started_at = _parse_iso_datetime(doc.get("started_at"))
    if not started_at:
        return False

    if datetime.now(timezone.utc) - started_at > SESSION_RESUME_WINDOW:
        return False

    return True


def _is_finished_session_doc(doc: dict | None) -> bool:
    if not doc:
        return False
    if doc.get("ended_at") is not None:
        return True
    return int(doc.get("questions_answered", 0) or 0) >= int(doc.get("target_questions", 10) or 10)


def _find_logged_answer(doc: dict | None, question_uid: str | None) -> dict | None:
    """The earlier answer to this exact question, if the learner already gave one."""
    if not doc or not question_uid:
        return None
    return next(
        (entry for entry in doc.get("question_log", []) if entry.get("question_uid") == question_uid),
        None,
    )


def _serialize_resumable_session(doc: dict, resolved_titles: list[str]) -> dict:
    selected_titles = _dedupe_keep_order([
        str(title).strip()
        for title in ((doc.get("selected_content_titles") or []) + (resolved_titles or []))
        if str(title).strip()
    ])
    target_questions = int(doc.get("target_questions", 0) or 0)
    questions_answered = int(doc.get("questions_answered", 0) or 0)
    return {
        "session_id": doc.get("session_id"),
        "selected_mode": doc.get("selected_mode", "normal_practice"),
        "session_origin": _normalize_session_origin(doc.get("session_origin")),
        "selected_content_ids": doc.get("selected_content_ids", []),
        "selected_content_titles": selected_titles,
        "questions_answered": questions_answered,
        "target_questions": target_questions,
        "remaining_questions": max(target_questions - questions_answered, 0),
        "started_at": doc.get("started_at"),
    }


async def _find_latest_resumable_session(student_id: str, course_id: str) -> tuple[dict | None, dict | None]:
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
        if not _is_resumable_session_doc(doc):
            continue

        expected_content_ids = _dedupe_keep_order([
            str(content_id).strip()
            for content_id in (doc.get("selected_content_ids") or [])
            if str(content_id).strip()
        ])
        scope = await _resolve_content_scope(course_id, doc.get("selected_content_ids") or [])
        if (
            not scope.get("topics")
            or not scope.get("source_text")
            or not scope.get("content_ids")
            or len(scope.get("content_ids") or []) != len(expected_content_ids)
        ):
            continue

        return doc, scope

    return None, None


def _question_hash_for_tracking(question: dict) -> str:
    question_hash = str(question.get("question_hash", "")).strip()
    if question_hash:
        return question_hash
    return question_bank.question_hash(question)


def _hash_preview(question_hash: str) -> str:
    return question_hash[:12] if question_hash else "unknown"


def _normalized_concept_focus(value: str | None) -> str:
    return str(value or "").strip().lower()


def _normalized_question_family(value: str | None) -> str:
    return str(value or "").strip().lower()


def _question_concept_focus(question: dict) -> str | None:
    if not isinstance(question, dict):
        return None

    concept_focus = _normalized_concept_focus(question.get("concept_focus"))
    if concept_focus:
        return concept_focus

    concept_focus = _normalized_concept_focus(derive_concept_focus(question))
    if concept_focus:
        question["concept_focus"] = concept_focus
        return concept_focus

    return None


def _question_family(question: dict, course_id: str | None = None) -> str | None:
    if not isinstance(question, dict):
        return None

    question_family = _normalized_question_family(question.get("question_family"))
    if question_family:
        return question_family

    question_family = _normalized_question_family(derive_question_family(question, course_id))
    if question_family:
        question["question_family"] = question_family
        return question_family

    return None


def _git_topic_bucket(topic: str) -> str | None:
    normalized = str(topic or "").strip().lower()
    if not normalized:
        return None

    if any(token in normalized for token in ("local vs remote", "local remote", "remote repository", "working copy")):
        return "local_vs_remote"
    if "merge conflict" in normalized:
        return "merge_conflicts"
    if any(token in normalized for token in ("branching and merging", "branching", "merging", "mainline", "trunk")):
        return "branching_and_merging"
    if any(token in normalized for token in ("commit quality", "commit message", "commit messages")):
        return "commit_quality"
    if "distributed version control" in normalized:
        return "distributed_vcs"
    if any(token in normalized for token in ("ci and cd", "continuous integration", "continuous delivery", "continuous deployment", "ci/cd")):
        return "ci_cd_fundamentals"
    if any(token in normalized for token in ("git workflow basics", "git workflow", "git basics")):
        return "git_workflow_basics"
    return None


def _is_git_challenge_scope(course_id: str, source_text: str, mode: str | None) -> bool:
    return str(mode or "").strip().lower() == "challenge" and is_csen603_git_workflow_scope(
        course_id,
        "Git workflow challenge",
        source_text,
    )


def _git_challenge_safe_generation_difficulty(topic: str, difficulty: int) -> int:
    return min(int(difficulty), 4)


def _git_challenge_opening_topic_candidates(
    topics: list[str],
    *,
    difficulty: int,
) -> list[str]:
    ordered_topics = _dedupe_keep_order([str(topic).strip() for topic in topics if str(topic).strip()])
    if not ordered_topics:
        return []

    prioritized: list[str] = []
    for bucket in GIT_OPENING_CHALLENGE_SAFE_BUCKET_ORDER:
        for topic in ordered_topics:
            if topic in prioritized:
                continue
            if _git_topic_bucket(topic) == bucket:
                prioritized.append(topic)
                break

    return prioritized + [topic for topic in ordered_topics if topic not in prioritized]


def _git_challenge_topic_key(topic: str | None) -> str:
    return str(topic or "").strip().lower()


def _git_topic_has_source_support(topic: str, source_text: str | None) -> bool:
    text = str(source_text or "").strip().lower()
    if not text:
        return False

    topic_bucket = _git_topic_bucket(topic)
    support_terms = {
        "local_vs_remote": ("local", "remote", "repository", "repositories", "clone", "distributed"),
        "distributed_vcs": ("local", "remote", "repository", "repositories", "clone", "distributed"),
        "git_workflow_basics": ("local", "remote", "repository", "repositories", "clone", "distributed", "branch", "merge", "commit"),
        "branching_and_merging": ("branch", "branches", "merge", "merging"),
        "commit_quality": ("commit", "message", "meaningful", "atomic", "changes"),
        "ci_cd_fundamentals": ("ci", "cd", "continuous integration", "continuous delivery", "pipeline", "build", "test"),
        "merge_conflicts": ("conflict", "merge conflict", "resolve", "same file"),
    }
    terms = support_terms.get(topic_bucket)
    if not terms:
        return False
    return any(term in text for term in terms)


def _git_template_topic(
    requested_topic: str,
    session_topics: list[str] | None,
    source_text: str | None,
) -> str:
    scoped_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in ([requested_topic] + list(session_topics or []))
        if str(topic).strip()
    ])
    for topic in scoped_topics:
        if _git_topic_has_source_support(topic, source_text):
            return topic
    for topic in scoped_topics:
        if _git_topic_bucket(topic) in {"local_vs_remote", "distributed_vcs", "git_workflow_basics"}:
            return topic
    return requested_topic or "Distributed Version Control"


def build_git_template_fallback_question(
    topic: str,
    difficulty: int,
    source_text: str | None = None,
    session_topics: list[str] | None = None,
    excluded_hashes: list[str] | None = None,
) -> dict:
    safe_difficulty = min(int(difficulty or 3), 3)

    templates = {
        "local_vs_remote": {
            "question": "In Git, what is the best description of the difference between a local repository and a remote repository?",
            "correct": "The local repository is the developer's own copy, while the remote repository is shared with others.",
            "options": [
                "The local repository is the developer's own copy, while the remote repository is shared with others.",
                "The local repository stores only issues, while the remote repository stores only source files.",
                "The local repository is read-only, while the remote repository is used for editing files.",
                "The local repository exists only after pushing, while the remote repository exists before cloning.",
            ],
        },
        "distributed_vcs": {
            "question": "What does distributed version control allow each developer to have?",
            "correct": "A complete local copy of the repository history.",
            "options": [
                "A complete local copy of the repository history.",
                "Only the latest file versions without previous commits.",
                "Access to change the remote repository without committing locally.",
                "A central server that stores all history while local copies store none.",
            ],
        },
        "branching_and_merging": {
            "question": "Why would a developer create a branch before changing code?",
            "correct": "To work on changes separately before merging them back.",
            "options": [
                "To work on changes separately before merging them back.",
                "To permanently delete the main version of the code.",
                "To publish changes to every remote repository automatically.",
                "To prevent Git from recording commits for the work.",
            ],
        },
        "merge_conflicts": {
            "question": "When does a merge conflict usually happen?",
            "correct": "When different changes affect the same part of a file and Git cannot combine them automatically.",
            "options": [
                "When different changes affect the same part of a file and Git cannot combine them automatically.",
                "When a developer creates a branch before making any commits.",
                "When a repository is cloned from a remote server for the first time.",
                "When a commit message is shorter than the file name.",
            ],
        },
        "commit_quality": {
            "question": "What makes a commit useful in a Git workflow?",
            "correct": "A focused change with a meaningful message.",
            "options": [
                "A focused change with a meaningful message.",
                "A large set of unrelated changes with a vague message.",
                "A change that is saved locally without being recorded by Git.",
                "A remote branch that replaces the need for commit history.",
            ],
        },
        "ci_cd_fundamentals": {
            "question": "What is the main role of CI in a development workflow?",
            "correct": "To automatically check integrated changes through builds or tests.",
            "options": [
                "To automatically check integrated changes through builds or tests.",
                "To manually resolve every merge conflict before a branch is created.",
                "To replace Git commits with project-management tickets.",
                "To make the local repository different from the remote repository.",
            ],
        },
    }

    candidate_topics = _dedupe_keep_order([
        _git_template_topic(topic, session_topics, source_text),
        *[
            str(candidate).strip()
            for candidate in (session_topics or [])
            if str(candidate).strip()
        ],
        "Distributed Version Control",
        "Local vs Remote Repository",
    ])
    excluded_hash_set = set(excluded_hashes or [])
    fallback_question = None

    for template_topic in candidate_topics:
        topic_bucket = _git_topic_bucket(template_topic)
        selected = templates.get(topic_bucket or "")
        if not selected:
            continue
        if topic_bucket in GIT_CHALLENGE_FRAGILE_FALLBACK_BUCKETS and not _git_topic_has_source_support(template_topic, source_text):
            continue

        options = dict(zip(("A", "B", "C", "D"), selected["options"]))
        question = {
            "question": selected["question"],
            "options": options,
            "correct_answer": "A",
            "explanation": selected["correct"],
            "topic": template_topic,
            "difficulty": safe_difficulty,
            "generation_profile": "git_challenge",
            "generation_fallback": "git_template",
        }
        question = ensure_question_concept_focus(question, course_id="CSEN603")
        question["question_family"] = _question_family(question, course_id="CSEN603") or _git_challenge_topic_family_hint(template_topic)
        if fallback_question is None:
            fallback_question = question
        if _question_hash_for_tracking(question) not in excluded_hash_set:
            return question

    if fallback_question is not None:
        return fallback_question

    raise ValueError("No Git template fallback could be built.")


def _git_challenge_question_log_entries(question_log: list[dict] | None) -> list[dict]:
    entries: list[dict] = []
    for entry in question_log or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("is_recovery_step") or entry.get("counts_toward_session_score") is False:
            continue
        entries.append(entry)
    return entries


def _git_challenge_recent_topic_counts(question_log: list[dict] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in _git_challenge_question_log_entries(question_log):
        topic_key = _git_challenge_topic_key(entry.get("topic"))
        if not topic_key:
            continue
        counts[topic_key] = counts.get(topic_key, 0) + 1
    return counts


def _git_challenge_recent_family_counts(question_log: list[dict] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in _git_challenge_question_log_entries(question_log):
        family_key = _normalized_question_family(entry.get("question_family"))
        if not family_key:
            family_key = _normalized_question_family(_question_family(entry))
        if not family_key:
            continue
        counts[family_key] = counts.get(family_key, 0) + 1
    return counts


def _git_challenge_recent_bucket_counts(question_log: list[dict] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in _git_challenge_question_log_entries(question_log):
        bucket = _git_topic_bucket(str(entry.get("topic") or ""))
        if not bucket:
            continue
        counts[bucket] = counts.get(bucket, 0) + 1
    return counts


def _git_challenge_topic_family_hint(topic: str) -> str:
    bucket = _git_topic_bucket(topic)
    if bucket == "local_vs_remote":
        return GIT_CHALLENGE_CONCEPT_REPEAT_TOKEN
    return str(bucket or "").strip()


def _git_challenge_previous_topic_bucket_and_family(
    question_log: list[dict] | None,
) -> tuple[str | None, str | None, str | None]:
    entries = _git_challenge_question_log_entries(question_log)
    if not entries:
        return None, None, None

    previous = entries[-1]
    previous_topic = _git_challenge_topic_key(previous.get("topic")) or None
    previous_bucket = _git_topic_bucket(str(previous.get("topic") or ""))
    previous_family = _normalized_question_family(previous.get("question_family"))
    if not previous_family:
        previous_family = _normalized_question_family(_question_family(previous))
    return previous_topic, previous_bucket, previous_family or None


def _git_challenge_topic_variety_score(
    topic: str,
    *,
    index: int,
    topic_counts: dict[str, int],
    bucket_counts: dict[str, int],
    family_counts: dict[str, int],
    previous_topic: str | None,
    previous_bucket: str | None,
    previous_family: str | None,
    has_non_local_candidate: bool,
) -> tuple[int, int]:
    topic_key = _git_challenge_topic_key(topic)
    family_hint = _git_challenge_topic_family_hint(topic)
    bucket = _git_topic_bucket(topic)
    topic_count = topic_counts.get(topic_key, 0)
    bucket_count = bucket_counts.get(bucket or "", 0)
    family_count = family_counts.get(family_hint, 0) if family_hint else 0

    score = topic_count * 20 + bucket_count * 12 + family_count * 10
    if topic_count > 1:
        score += 40
    if bucket_count > 1:
        score += 25
    if family_count > 1:
        score += 20
    if previous_topic and topic_key == previous_topic:
        score += 30
    if previous_bucket and bucket and bucket == previous_bucket:
        score += 20
    if previous_family and family_hint and family_hint == previous_family:
        score += 20
    if has_non_local_candidate and bucket == "local_vs_remote" and topic_count >= 1:
        score += 25
    if has_non_local_candidate and bucket == "git_workflow_basics" and family_counts.get(GIT_CHALLENGE_CONCEPT_REPEAT_TOKEN, 0):
        score += 15

    return score, index


def _git_challenge_topics_by_variety(
    requested_topic: str,
    session_topics: list[str] | None,
    question_log: list[dict] | None,
    difficulty: int,
) -> list[str]:
    scoped_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (session_topics or [])
        if str(topic).strip()
    ])
    requested_topic = str(requested_topic or "").strip()
    if requested_topic and (not scoped_topics or requested_topic in scoped_topics):
        scoped_topics = _dedupe_keep_order([requested_topic] + scoped_topics)
    if not scoped_topics and requested_topic:
        scoped_topics = [requested_topic]

    candidates = [
        topic
        for topic in _git_challenge_opening_topic_candidates(scoped_topics, difficulty=difficulty)
        if _git_topic_bucket(topic)
    ]
    if not candidates:
        return [requested_topic] if requested_topic else []

    topic_counts = _git_challenge_recent_topic_counts(question_log)
    bucket_counts = _git_challenge_recent_bucket_counts(question_log)
    family_counts = _git_challenge_recent_family_counts(question_log)
    previous_topic, previous_bucket, previous_family = _git_challenge_previous_topic_bucket_and_family(question_log)
    has_non_local_candidate = any(_git_topic_bucket(topic) != "local_vs_remote" for topic in candidates)

    indexed_candidates = list(enumerate(candidates))
    indexed_candidates.sort(
        key=lambda item: _git_challenge_topic_variety_score(
            item[1],
            index=item[0],
            topic_counts=topic_counts,
            bucket_counts=bucket_counts,
            family_counts=family_counts,
            previous_topic=previous_topic,
            previous_bucket=previous_bucket,
            previous_family=previous_family,
            has_non_local_candidate=has_non_local_candidate,
        )
    )
    return [topic for _, topic in indexed_candidates]


def _choose_git_challenge_topic_with_variety(
    requested_topic: str,
    session_topics: list[str] | None,
    question_log: list[dict] | None,
    difficulty: int,
) -> str:
    ordered = _git_challenge_topics_by_variety(requested_topic, session_topics, question_log, difficulty)
    return ordered[0] if ordered else requested_topic


def _git_challenge_fallback_topics(
    session_topics: list[str] | None,
    failed_topic: str,
    source_text: str | None,
    question_log: list[dict] | None = None,
) -> list[str]:
    ordered = _git_challenge_topics_by_variety(failed_topic, session_topics, question_log, difficulty=4)
    failed_key = _git_challenge_topic_key(failed_topic)
    fallback_topics: list[str] = []
    for topic in ordered:
        if _git_challenge_topic_key(topic) == failed_key:
            continue

        topic_bucket = _git_topic_bucket(topic)
        has_support = _git_topic_has_source_support(topic, source_text)
        if not has_support:
            logger.info(
                "[CHALLENGE] Git fallback topic skipped unsupported topic=%s reason=insufficient_source_support",
                topic,
            )
            continue
        if topic_bucket in GIT_CHALLENGE_FRAGILE_FALLBACK_BUCKETS and topic not in (session_topics or []):
            logger.info(
                "[CHALLENGE] Git fallback topic skipped unsupported topic=%s reason=not_in_selected_scope",
                topic,
            )
            continue
        fallback_topics.append(topic)
    return fallback_topics


def _git_opening_generation_difficulty(topic: str, difficulty: int) -> int:
    return _git_challenge_safe_generation_difficulty(topic, difficulty)


def _apply_git_challenge_opening_guard(
    topics: list[str],
    *,
    difficulty: int,
    course_id: str,
    source_text: str,
    mode: str | None,
) -> tuple[list[str], int]:
    ordered_topics = _dedupe_keep_order(topics)
    if not _is_git_challenge_scope(course_id, source_text, mode):
        return ordered_topics, difficulty

    opening_candidates = _git_challenge_opening_topic_candidates(
        ordered_topics,
        difficulty=difficulty,
    )
    if not opening_candidates:
        return ordered_topics, difficulty

    guarded_topics = opening_candidates + [topic for topic in ordered_topics if topic not in opening_candidates]
    guarded_difficulty = _git_opening_generation_difficulty(guarded_topics[0], difficulty)
    if guarded_topics != ordered_topics or guarded_difficulty != difficulty:
        logger.info(
            "[CHALLENGE] Git opening topic plan adjusted first_topic=%s->%s difficulty=%s->%s",
            ordered_topics[0] if ordered_topics else "none",
            guarded_topics[0] if guarded_topics else "none",
            difficulty,
            guarded_difficulty,
        )
    return guarded_topics, guarded_difficulty


def _git_recent_local_remote_repeat(
    recent_concepts: list[str] | None,
    recent_families: list[str] | None,
) -> bool:
    normalized_recent_concepts = {
        _normalized_concept_focus(value)
        for value in (recent_concepts or [])
        if _normalized_concept_focus(value)
    }
    normalized_recent_families = {
        _normalized_question_family(value)
        for value in (recent_families or [])
        if _normalized_question_family(value)
    }
    return (
        GIT_CHALLENGE_CONCEPT_REPEAT_TOKEN in normalized_recent_concepts
        or GIT_CHALLENGE_CONCEPT_REPEAT_TOKEN in normalized_recent_families
    )


def _git_challenge_alternate_topic(
    session_topics: list[str] | None,
    *,
    current_topic: str,
) -> str | None:
    preferred_buckets = (
        "local_vs_remote",
        "git_workflow_basics",
        "distributed_vcs",
        "commit_quality",
        "ci_cd_fundamentals",
        "merge_conflicts",
        "branching_and_merging",
    )
    normalized_topics = _dedupe_keep_order([str(topic).strip() for topic in (session_topics or []) if str(topic).strip()])
    for bucket in preferred_buckets:
        for topic in normalized_topics:
            if topic == current_topic:
                continue
            if _git_topic_bucket(topic) == bucket:
                return topic
    return None


def _apply_git_challenge_runtime_guard(
    *,
    topic: str,
    difficulty: int,
    course_id: str,
    source_text: str,
    mode: str | None,
    recent_concepts: list[str] | None = None,
    recent_families: list[str] | None = None,
    session_topics: list[str] | None = None,
    question_log: list[dict] | None = None,
) -> tuple[str, int]:
    if not _is_git_challenge_scope(course_id, source_text, mode):
        return topic, difficulty

    varied_topic = _choose_git_challenge_topic_with_variety(
        requested_topic=topic,
        session_topics=session_topics,
        question_log=question_log,
        difficulty=difficulty,
    )
    if varied_topic and varied_topic != topic:
        return varied_topic, _git_challenge_safe_generation_difficulty(varied_topic, difficulty)

    topic_bucket = _git_topic_bucket(topic)
    local_remote_repeat = _git_recent_local_remote_repeat(recent_concepts, recent_families)
    guarded_difficulty = _git_challenge_safe_generation_difficulty(topic, difficulty)

    if topic_bucket == "git_workflow_basics" and local_remote_repeat:
        alternate_topic = _git_challenge_alternate_topic(session_topics, current_topic=topic)
        if alternate_topic:
            return alternate_topic, _git_challenge_safe_generation_difficulty(alternate_topic, difficulty)
        return topic, min(guarded_difficulty, 4)

    if topic_bucket == "local_vs_remote" and difficulty >= 5 and local_remote_repeat:
        return topic, 4

    return topic, guarded_difficulty


def _concept_dedupe_policy(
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


def _git_family_variety_policy(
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


def _recent_concept_focuses_from_question_log(question_log: list[dict] | None) -> list[str]:
    concepts: list[str] = []

    for entry in question_log or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("is_recovery_step") or entry.get("counts_toward_session_score") is False:
            continue

        concept_focus = _question_concept_focus(entry)
        if not concept_focus:
            continue
        concepts.append(concept_focus)

    return concepts[-CONCEPT_DEDUPE_SESSION_SCAN_LIMIT:]


def _recent_question_families_from_question_log(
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

        question_family = _question_family(entry, course_id=course_id)
        if not question_family:
            continue
        families.append(question_family)

    return families[-CONCEPT_DEDUPE_SESSION_SCAN_LIMIT:]


def _concept_repeats_too_soon(
    concept_focus: str | None,
    recent_concepts: list[str],
    *,
    target_questions: int | None,
    mode: str | None,
) -> bool:
    concept_focus = _normalized_concept_focus(concept_focus)
    if not concept_focus or not recent_concepts:
        return False

    policy = _concept_dedupe_policy(target_questions, mode)
    recent_window = int(policy.get("recent_window", 0) or 0)
    avoid_anywhere = bool(policy.get("avoid_anywhere"))

    if avoid_anywhere and concept_focus in recent_concepts:
        return True

    return concept_focus in recent_concepts[-recent_window:] if recent_window > 0 else False


def _question_family_repeats_too_soon(
    question_family: str | None,
    recent_families: list[str],
    *,
    target_questions: int | None,
    mode: str | None,
) -> bool:
    question_family = _normalized_question_family(question_family)
    if not question_family or not recent_families:
        return False

    policy = _git_family_variety_policy(target_questions, mode)
    recent_window = int(policy.get("recent_window", 0) or 0)
    avoid_anywhere = bool(policy.get("avoid_anywhere"))

    if avoid_anywhere and question_family in recent_families:
        return True

    return question_family in recent_families[-recent_window:] if recent_window > 0 else False


async def _load_active_session_doc(
    student_id: str,
    course_id: str,
    session_id: str | None = None,
) -> dict | None:
    db = get_db()
    session_id = str(session_id or "").strip()

    if session_id:
        doc = await db.student_session_history.find_one({"session_id": session_id})
        return doc if _is_resumable_session_doc(doc) else None

    docs = await db.student_session_history.find(
        {
            "student_id": student_id,
            "course_id": course_id,
            "ended_at": None,
            "abandoned_at": {"$exists": False},
        }
    ).sort("started_at", -1).to_list(length=3)

    for doc in docs:
        if _is_resumable_session_doc(doc):
            return doc

    return None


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
    concept_policy = _concept_dedupe_policy(target_questions, mode)
    concept_attempts = int(concept_policy.get("live_attempts", 1) or 1) if recent_concepts else 1
    family_policy = _git_family_variety_policy(target_questions, mode)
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
        question_hash = _question_hash_for_tracking(question)
        concept_focus = _question_concept_focus(question)
        question_family = _question_family(question, course_id=course_id)
        hash_duplicate = question_hash in recent_hash_set
        concept_duplicate = _concept_repeats_too_soon(
            concept_focus,
            recent_concepts or [],
            target_questions=target_questions,
            mode=mode,
        )
        family_duplicate = git_workflow_scope and _question_family_repeats_too_soon(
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


def _normalize_session_origin(session_origin: str | None) -> str:
    normalized = str(session_origin or "").strip().lower()
    if normalized == SESSION_ORIGIN_FOLLOWUP:
        return SESSION_ORIGIN_FOLLOWUP
    return SESSION_ORIGIN_STANDARD


def _is_followup_origin(session_origin: str | None) -> bool:
    return _normalize_session_origin(session_origin) == SESSION_ORIGIN_FOLLOWUP


def _clear_recovery_state(state: dict) -> None:
    state["pending_recovery_offer"] = None
    state["active_recovery_step"] = None


def _build_worked_example_fallback(example_question: dict) -> dict:
    correct_key = str(example_question.get("correct_answer") or "").strip()
    options = example_question.get("options", {}) if isinstance(example_question.get("options"), dict) else {}
    correct_text = str(options.get(correct_key) or "").strip()
    explanation = str(example_question.get("explanation") or "").strip()
    fallback_steps = [
        "Start by identifying the key idea the question is testing.",
        explanation or "Use the explanation to connect the concept to the correct choice.",
    ]
    if correct_text:
        fallback_steps.append(f"That makes {correct_text} the best answer in this example.")

    return {
        "intro_text": "Here’s a solved example before you try again.",
        "worked_steps": fallback_steps[:3],
        "tempting_note": None,
    }


def _build_worked_example_payload(example_question: dict, support: dict, source: str) -> dict:
    options = example_question.get("options", {}) if isinstance(example_question.get("options"), dict) else {}
    correct_key = str(example_question.get("correct_answer") or "").strip()
    correct_text = str(options.get(correct_key) or "").strip()
    return {
        "title": "Worked example",
        "intro_text": str(
            (support or {}).get("intro_text") or "Here’s a solved example before you try again."
        ).strip(),
        "question_text": str(example_question.get("question") or "").strip(),
        "options": {
            key: str(options.get(key) or "").strip()
            for key in ["A", "B", "C", "D"]
            if str(options.get(key) or "").strip()
        },
        "correct_answer": {
            "key": correct_key,
            "text": correct_text,
        },
        "worked_steps": [
            str(step or "").strip()
            for step in ((support or {}).get("worked_steps") or [])
            if str(step or "").strip()
        ],
        "tempting_note": str((support or {}).get("tempting_note") or "").strip() or None,
        "topic": str(example_question.get("topic") or "").strip(),
        "difficulty": int(example_question.get("difficulty", 1) or 1),
        "source": source,
    }


async def _update_recovery_offer_question_log(
    *,
    session_id: str,
    question_logged_at: str | None,
    patch: dict,
) -> None:
    if not session_id or not question_logged_at or not patch:
        return

    db = get_db()
    set_doc = {
        f"question_log.$[entry].{key}": value
        for key, value in patch.items()
    }
    await db.student_session_history.update_one(
        {"session_id": session_id},
        {"$set": set_doc},
        array_filters=[{
            "entry.logged_at": question_logged_at,
            "entry.is_recovery_step": False,
        }],
    )


async def _select_worked_example_question(
    *,
    state: dict,
    course_id: str,
    topic: str,
    difficulty: int,
    source_text: str,
) -> tuple[dict, str]:
    example_difficulty = max(1, int(difficulty) - 1)
    question, source = await _bank_or_new_question(
        state=state,
        course_id=course_id,
        topic=topic,
        difficulty=example_difficulty,
        source_text=source_text,
    )
    return question, source


async def _generate_recovery_practice_question(
    *,
    state: dict,
    offer: dict,
    req: RecoveryStartRequest,
) -> tuple[dict, int]:
    recovery_difficulty = max(1, int(offer.get("difficulty", req.difficulty)) - 1)
    question, _ = await _bank_or_new_question(
        state=state,
        course_id=req.course_id,
        topic=req.topic,
        difficulty=recovery_difficulty,
        source_text=req.source_text,
    )

    generated_difficulty = min(
        int(question.get("difficulty", recovery_difficulty)),
        int(offer.get("difficulty", req.difficulty)),
    )
    question["difficulty"] = generated_difficulty
    question["is_recovery_step"] = True
    question["recovery_for_topic"] = req.topic
    question["recovery_trigger_reason"] = offer.get("trigger_reason")
    question["recovery_intro_title"] = "Guided recovery practice"
    question["recovery_intro_text"] = "You’ve seen a solved example. Now try one yourself on the same topic."

    return question, generated_difficulty


def _normalize_recovery_time_context(value: str | None) -> str | None:
    normalized = str(value or "").strip().lower()
    if normalized in {"thinking", "distracted", "unknown"}:
        return normalized
    return None


def _is_recovery_supported_session(mode: str | None, session_origin: str | None) -> bool:
    normalized_mode = str(mode or "").strip().lower()
    return (
        _normalize_session_origin(session_origin) == SESSION_ORIGIN_STANDARD
        and normalized_mode in {"normal_practice", "weakness_review"}
    )


def _session_wrong_attempt_count(question_log: list[dict] | None, topic: str) -> int:
    if not question_log:
        return 0
    return sum(
        1
        for entry in question_log
        if (
            entry.get("topic") == topic
            and not entry.get("is_recovery_step")
            and not entry.get("is_correct")
        )
    )


def _session_has_recovery_for_topic(question_log: list[dict] | None, topic: str) -> bool:
    if not question_log:
        return False
    return any(
        (
            entry.get("topic") == topic or entry.get("recovery_for_topic") == topic
        )
        and (
            entry.get("is_recovery_step")
            or entry.get("recovery_step_available")
        )
        for entry in question_log
    )


def _detect_recovery_trigger(
    *,
    current_mode: str | None,
    session_origin: str | None,
    session_complete: bool,
    is_correct: bool,
    topic: str,
    time_spent_ms: int,
    time_context: str | None,
    confidence: str | None,
    question_log: list[dict] | None,
) -> str | None:
    if is_correct or session_complete or not _is_recovery_supported_session(current_mode, session_origin):
        return None

    normalized_mode = str(current_mode or "").strip().lower()
    if normalized_mode == "weakness_review" and _session_has_recovery_for_topic(question_log, topic):
        return None

    if _session_wrong_attempt_count(question_log, topic) >= 1:
        return RECOVERY_REASON_REPEATED

    normalized_time_context = _normalize_recovery_time_context(time_context)
    if normalized_time_context == "distracted":
        return None

    if normalized_time_context == "thinking":
        return RECOVERY_REASON_THOUGHTFUL

    normalized_confidence = normalize_confidence_level(confidence)
    thoughtful_threshold = RECOVERY_CONFIDENCE_TIME_THRESHOLDS_MS.get(
        normalized_confidence,
        RECOVERY_THOUGHTFUL_RESPONSE_MS,
    )
    if time_spent_ms >= thoughtful_threshold:
        return RECOVERY_REASON_THOUGHTFUL

    return None


def _set_pending_recovery_offer(
    state: dict,
    *,
    session_id: str,
    topic: str,
    difficulty: int,
    trigger_reason: str,
    question_id: str | None,
    question_logged_at: str | None = None,
) -> None:
    state["pending_recovery_offer"] = {
        "session_id": session_id,
        "topic": topic,
        "difficulty": int(difficulty),
        "trigger_reason": trigger_reason,
        "question_id": str(question_id or "").strip(),
        "question_logged_at": str(question_logged_at or "").strip() or None,
        "status": "offered",
        "offered_at": datetime.now(timezone.utc).isoformat(),
        "worked_example_primer": None,
    }
    state["active_recovery_step"] = None


def _activate_recovery_step(
    state: dict,
    *,
    session_id: str,
    topic: str,
    trigger_reason: str,
    recovery_difficulty: int,
    recovery_question_id: str,
) -> None:
    state["pending_recovery_offer"] = None
    state["active_recovery_step"] = {
        "session_id": session_id,
        "topic": topic,
        "trigger_reason": trigger_reason,
        "recovery_difficulty": int(recovery_difficulty),
        "recovery_question_id": recovery_question_id,
        "accepted_at": datetime.now(timezone.utc).isoformat(),
    }


def _recovery_reason_label(reason: str | None) -> str | None:
    if reason == RECOVERY_REASON_REPEATED:
        return "repeated same-topic errors"
    if reason == RECOVERY_REASON_THOUGHTFUL:
        return "long thoughtful struggle"
    return None


def _is_focused_followup_session(
    mode: str,
    focus_topics: list[str] | None,
    session_origin: str | None,
) -> bool:
    normalized_focus_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (focus_topics or [])
        if str(topic).strip()
    ])
    return (
        mode == "weakness_review"
        and _is_followup_origin(session_origin)
        and len(normalized_focus_topics) == 1
    )


def _git_challenge_next_question_position(session_doc: dict | None) -> int:
    try:
        answered = int((session_doc or {}).get("questions_answered", 0) or 0)
    except (TypeError, ValueError):
        answered = 0
    return answered + 1


def _mastery_label(mastery: float) -> str:
    if mastery < 0.30:
        return "Struggling"
    if mastery < 0.50:
        return "Emerging"
    if mastery < 0.65:
        return "Developing"
    if mastery < 0.80:
        return "Proficient"
    return "Mastered"


def _build_challenge_readiness(topic_mastery: dict, scoped_topics: list[str]) -> dict:
    normalized_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (scoped_topics or [])
        if str(topic).strip()
    ])
    if not normalized_topics:
        return {
            "ready": False,
            "scoped_topic_count": 0,
            "avg_mastery": 0.0,
            "proficient_topic_count": 0,
            "required_proficient_topics": 0,
        }

    scoped_scores = [
        float(topic_mastery.get(topic, 0.5))
        for topic in normalized_topics
    ]
    avg_mastery = sum(scoped_scores) / len(scoped_scores)
    proficient_topic_count = sum(
        1 for score in scoped_scores
        if _mastery_label(score) in {"Proficient", "Mastered"}
    )
    required_proficient_topics = 1 if len(normalized_topics) == 1 else (len(normalized_topics) + 1) // 2

    if len(normalized_topics) == 1:
        ready = scoped_scores[0] >= CHALLENGE_READY_AVG_MASTERY
    else:
        ready = (
            avg_mastery >= CHALLENGE_READY_AVG_MASTERY
            and proficient_topic_count >= required_proficient_topics
        )

    return {
        "ready": ready,
        "scoped_topic_count": len(normalized_topics),
        "avg_mastery": round(avg_mastery, 4),
        "proficient_topic_count": proficient_topic_count,
        "required_proficient_topics": required_proficient_topics,
    }


def _challenge_not_ready_response(readiness: dict) -> dict:
    return {
        "success": False,
        "error": CHALLENGE_NOT_READY_ERROR,
        "message": "Challenge mode is not available for this lecture yet.",
        "challenge_readiness": readiness,
    }

def _difficulty_label(diff: int) -> str:
    return {
        1: "very easy",
        2: "easy",
        3: "medium",
        4: "hard",
        5: "very hard",
    }.get(diff, "medium")


def _build_narrative_bridge(
    is_correct: bool,
    current_topic: str,
    next_topic: str,
    next_mode: str,
    session_origin: str | None,
    current_difficulty: int,
    next_difficulty: int,
    consecutive_wrong: int,
    current_topic_mastery: float,
    next_topic_mastery: float,
) -> str:
    current_diff_label = _difficulty_label(current_difficulty)
    next_diff_label = _difficulty_label(next_difficulty)

    mode = (next_mode or "normal_practice").lower()

    def _topic_relation() -> str:
        if next_topic == current_topic:
            return "the same topic"
        return next_topic

    if _is_followup_origin(session_origin):
        if is_correct:
            if next_topic == current_topic:
                if next_difficulty > current_difficulty:
                    return (
                        f"You are improving on {current_topic}, so this follow-up stays focused there "
                        f"and raises the challenge from {current_diff_label} to {next_diff_label}."
                    )
                return (
                    f"You answered correctly, and this follow-up keeps reinforcing {current_topic} "
                    f"so you can stabilise it through focused practice."
                )
            return (
                f"You answered correctly, and this follow-up now continues on {next_topic} "
                f"to keep reinforcing the same weak area from a slightly different angle."
            )

        if consecutive_wrong >= 2:
            return (
                f"This follow-up keeps the focus on {current_topic} because repeated errors suggest "
                f"the concept still needs steady, step-by-step reinforcement."
            )

        if next_topic != current_topic:
            return (
                f"This follow-up now shifts to {next_topic} to keep reinforcing the same area of weakness."
            )

        if next_difficulty < current_difficulty:
            return (
                f"This follow-up stays on {current_topic} and lowers the difficulty from "
                f"{current_diff_label} to {next_diff_label} so you can rebuild confidence."
            )

        return (
            f"This follow-up keeps the focus on {current_topic} so you can strengthen it before moving on."
        )

    if mode == "weakness_review":
        if is_correct:
            if next_topic == current_topic:
                if next_difficulty > current_difficulty:
                    return (
                        f"You are improving on {current_topic}, so weakness review keeps you there "
                        f"and raises the challenge from {current_diff_label} to {next_diff_label}."
                    )
                return (
                    f"You answered correctly, and weakness review keeps the focus on {current_topic} "
                    f"to stabilise it through guided repetition."
                )
            return (
                f"You answered correctly, and weakness review now rotates to {next_topic} "
                f"because it is another area that still needs reinforcement."
            )

        if consecutive_wrong >= 2:
            return (
                f"Weakness review is staying close to {current_topic} because repeated errors suggest "
                f"this concept still needs step-by-step support."
            )

        if next_topic != current_topic:
            return (
                f"This answer suggests {next_topic} also needs reinforcement, so weakness review rotates there next."
            )

        if next_difficulty < current_difficulty:
            return (
                f"Weakness review keeps you on {current_topic} and lowers the difficulty from "
                f"{current_diff_label} to {next_diff_label} to rebuild confidence."
            )

        return (
            f"Weakness review keeps the focus on {current_topic} so you can strengthen it before moving on."
        )

    if mode == "challenge":
        if is_correct:
            if next_topic != current_topic:
                return (
                    f"You handled {current_topic} well, so challenge mode now pushes you toward {next_topic}, "
                    f"one of your stronger areas, at a {next_diff_label} level."
                )
            if next_difficulty > current_difficulty:
                return (
                    f"You answered correctly, so challenge mode keeps you on {current_topic} "
                    f"and increases the difficulty from {current_diff_label} to {next_diff_label}."
                )
            return (
                f"You answered correctly, so challenge mode continues on {current_topic} "
                f"to stretch your understanding at a {next_diff_label} level."
            )

        if next_topic != current_topic:
            return (
                f"Even though that one was difficult, challenge mode keeps the session ambitious "
                f"by moving to {_topic_relation()}."
            )

        if next_difficulty < current_difficulty:
            return (
                f"Challenge mode is still pushing your stronger path, but it eases from "
                f"{current_diff_label} to {next_diff_label} so the stretch stays productive."
            )

        return (
            f"Challenge mode keeps the pressure on {current_topic} so you continue working at the edge of mastery."
        )

    # normal_practice / auto-resolved normal
    if is_correct:
        if next_topic != current_topic:
            if next_topic_mastery > 0.70:
                return f"Next: {next_topic}, to keep it fresh."
            if next_topic_mastery < 0.45:
                return f"Next: {next_topic}, because it still looks weaker."
            return f"Next: {next_topic}, a good place to grow."

        if next_difficulty > current_difficulty:
            return (
                f"You answered correctly, so normal practice keeps the focus on {current_topic} "
                f"and increases the challenge from {current_diff_label} to {next_diff_label}."
            )

        return (
            f"You answered correctly, so normal practice stays on {current_topic} "
            f"to consolidate it at a {next_diff_label} level."
        )

    if consecutive_wrong >= 2:
        return (
            f"Normal practice is slowing down around {current_topic} because repeated errors suggest "
            f"this concept needs more guided reinforcement before moving on."
        )

    if next_topic != current_topic:
        if next_topic_mastery > 0.70:
            return (
                f"Normal practice now shifts to {next_topic} as a spaced-review checkpoint, "
                f"so the session stays balanced instead of drilling one area too long."
            )
        if next_topic_mastery < 0.45:
            return (
                f"This answer suggests {next_topic} needs attention, so normal practice redirects there next."
            )
        return (
            f"Normal practice now moves to {next_topic} because it is the most useful next topic for progress."
        )

    if next_difficulty < current_difficulty:
        return (
            f"This concept still needs support, so normal practice stays on {current_topic} "
            f"and lowers the difficulty from {current_diff_label} to {next_diff_label}."
        )

    return (
        f"Normal practice keeps the focus on {current_topic} so you can strengthen it before the session moves on."
    )

async def _compute_overall_stats(student_id: str, course_id: str) -> dict:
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

async def _get_state(student_id: str, course_id: str, topics: list[str]) -> dict:
    db = get_db()
    state = await db.student_states.find_one(_state_key(student_id, course_id))
    if not state:
        state = get_initial_student_state(student_id, course_id, topics)
        await db.student_states.insert_one(state)
    return state


async def _save_state(state: dict) -> None:
    db = get_db()
    state["last_updated"] = datetime.now(timezone.utc).isoformat()
    await db.student_states.update_one(
        _state_key(state["student_id"], state["course_id"]),
        {"$set": state},
        upsert=True
    )

async def _create_session_history(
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


async def _append_question_log(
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


def _compute_topic_session_stats(question_log: list[dict]) -> dict[str, dict]:
    stats: dict[str, dict] = {}

    for entry in question_log:
        if entry.get("is_recovery_step") or entry.get("counts_toward_session_score") is False:
            continue

        topic = entry.get("topic")
        if not topic:
            continue

        if topic not in stats:
            stats[topic] = {
                "attempts": 0,
                "correct": 0,
                "wrong": 0,
                "total_time_spent_ms": 0,
                "accuracy": 0.0,
                "avg_time_spent_ms": 0,
            }

        stats[topic]["attempts"] += 1
        stats[topic]["total_time_spent_ms"] += int(entry.get("time_spent_ms", 0) or 0)

        if entry.get("is_correct"):
            stats[topic]["correct"] += 1
        else:
            stats[topic]["wrong"] += 1

    for topic, s in stats.items():
        attempts = s["attempts"]
        s["accuracy"] = round(s["correct"] / attempts, 4) if attempts > 0 else 0.0
        s["avg_time_spent_ms"] = int(s["total_time_spent_ms"] / attempts) if attempts > 0 else 0

    return stats


def _compute_topic_review_pressure(question_log: list[dict]) -> dict[str, dict]:
    pressure_by_topic: dict[str, dict] = {}

    for entry in question_log:
        topic = (
            str(entry.get("recovery_for_topic") or "").strip()
            if entry.get("is_recovery_step")
            else str(entry.get("topic") or "").strip()
        )
        if not topic:
            continue

        topic_pressure = pressure_by_topic.setdefault(topic, {
            "pressure": 0.0,
            "recovery_attempted": False,
            "recovery_successes": 0,
            "recovery_failures": 0,
            "weak_events": 0,
        })

        if entry.get("is_recovery_step"):
            topic_pressure["recovery_attempted"] = True
            if entry.get("is_correct"):
                topic_pressure["recovery_successes"] += 1
                topic_pressure["pressure"] = max(0.0, topic_pressure["pressure"] - 1.0)
            else:
                topic_pressure["recovery_failures"] += 1
                topic_pressure["pressure"] += 1.0
            continue

        if entry.get("is_correct"):
            continue

        base_pressure = 1.0
        if _normalize_recovery_time_context(entry.get("time_context")) == "thinking":
            base_pressure += 0.25
        if entry.get("recovery_trigger_reason") == RECOVERY_REASON_REPEATED:
            base_pressure += 0.5
        elif entry.get("recovery_trigger_reason") == RECOVERY_REASON_THOUGHTFUL:
            base_pressure += 0.25

        topic_pressure["pressure"] += base_pressure
        topic_pressure["weak_events"] += 1

    for topic_data in pressure_by_topic.values():
        topic_data["pressure"] = round(max(0.0, topic_data["pressure"]), 4)

    return pressure_by_topic


def _select_recommended_review_topics(
    topic_session_stats: dict[str, dict],
    review_pressure_by_topic: dict[str, dict] | None = None,
    max_topics: int = 2,
) -> list[str]:
    review_pressure_by_topic = review_pressure_by_topic or {}
    all_topics = set(topic_session_stats) | set(review_pressure_by_topic)
    if not all_topics:
        return []

    review_candidates = []
    for topic in all_topics:
        stats = topic_session_stats.get(topic, {})
        pressure = (review_pressure_by_topic.get(topic) or {}).get("pressure", 0.0)
        recovery_failures = (review_pressure_by_topic.get(topic) or {}).get("recovery_failures", 0)
        multiple_weak_signals = (
            stats.get("wrong", 0) >= 2
            or (stats.get("attempts", 0) >= 2 and stats.get("accuracy", 1.0) < 0.6)
            or recovery_failures >= 1
        )
        isolated_weak_signal = stats.get("wrong", 0) >= 1 or pressure >= RECOVERY_REVIEW_PRESSURE_THRESHOLD

        if (
            pressure >= 1.5
            or (pressure >= RECOVERY_REVIEW_PRESSURE_THRESHOLD and isolated_weak_signal)
            or (multiple_weak_signals and pressure >= 0.75)
        ):
            review_candidates.append(topic)

    ranked = sorted(
        review_candidates,
        key=lambda topic: (
            -float((review_pressure_by_topic.get(topic) or {}).get("pressure", 0.0)),
            topic_session_stats.get(topic, {}).get("accuracy", 1.0),
            -topic_session_stats.get(topic, {}).get("wrong", 0),
            -topic_session_stats.get(topic, {}).get("attempts", 0),
            -topic_session_stats.get(topic, {}).get("avg_time_spent_ms", 0),
            topic,
        ),
    )
    return ranked[:max(0, max_topics)]


def _get_practiced_topics_from_doc(doc: dict) -> list[str]:
    practiced_topics = _dedupe_keep_order([
        str(entry.get("topic", "")).strip()
        for entry in (doc.get("question_log") or [])
        if str(entry.get("topic", "")).strip()
    ])
    if practiced_topics:
        return practiced_topics

    return _dedupe_keep_order([
        str(topic).strip()
        for topic in (doc.get("practiced_topics") or [])
        if str(topic).strip()
    ])


def _build_followup_topic_mastery_summaries(doc: dict, topic_mastery_after: dict) -> list[dict]:
    if not _is_followup_origin(doc.get("session_origin")):
        return []

    topic_mastery_before = doc.get("topic_mastery_before", {}) or {}
    summaries: list[dict] = []

    for topic in _get_practiced_topics_from_doc(doc)[:2]:
        if topic not in topic_mastery_before or topic not in topic_mastery_after:
            continue

        before = float(topic_mastery_before[topic])
        after = float(topic_mastery_after[topic])
        summaries.append({
            "topic": topic,
            "mastery_before": round(before, 4),
            "mastery_after": round(after, 4),
            "mastery_delta": round(after - before, 4),
        })

    return summaries

def _join_topics(topics: list[str]) -> str:
    if not topics:
        return ""
    if len(topics) == 1:
        return topics[0]
    if len(topics) == 2:
        return f"{topics[0]} and {topics[1]}"
    return ", ".join(topics[:-1]) + f", and {topics[-1]}"


def _make_recommendation_payload(code: str, title: str, text: str) -> dict[str, str]:
    return {
        "code": code,
        "title": title,
        "text": text,
        "legacy_text": text,
    }


async def _get_selected_scope_topics(doc: dict) -> list[str]:
    db = get_db()
    selected_content_ids = doc.get("selected_content_ids", []) or []
    course_id = doc.get("course_id")

    if selected_content_ids and course_id:
        object_ids = []
        for content_id in selected_content_ids:
            try:
                object_ids.append(ObjectId(content_id))
            except Exception:
                continue

        if object_ids:
            content_docs = await db.course_content.find({
                "_id": {"$in": object_ids},
                "course_id": course_id,
            }).to_list(length=len(object_ids))

            scoped_topics: list[str] = []
            for item in content_docs:
                scoped_topics.extend(item.get("topics", []) or [])

            deduped_topics = _dedupe_keep_order([
                str(topic).strip()
                for topic in scoped_topics
                if str(topic).strip()
            ])
            if deduped_topics:
                return deduped_topics

    fallback_topics = doc.get("session_topics") or doc.get("practiced_topics") or []
    return _dedupe_keep_order([
        str(topic).strip()
        for topic in fallback_topics
        if str(topic).strip()
    ])


def _build_session_recommendation(
    *,
    accuracy: float,
    review_topics: list[str] | None,
    strongest_topic: str | None,
    selected_mode: str | None,
    session_origin: str | None,
    followup_topics: list[str] | None = None,
    scoped_topics: list[str] | None = None,
    topic_session_stats: dict[str, dict] | None = None,
    review_pressure_by_topic: dict[str, dict] | None = None,
    challenge_ready: bool = False,
    challenge_scope_topic_count: int = 0,
) -> dict[str, str] | None:
    normalized_review_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (review_topics or [])
        if str(topic).strip()
    ])
    followup_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (followup_topics or [])
        if str(topic).strip()
    ])
    scoped_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (scoped_topics or [])
        if str(topic).strip()
    ])
    topic_session_stats = topic_session_stats or {}
    review_pressure_by_topic = review_pressure_by_topic or {}

    normalized_mode = str(selected_mode or "").strip().lower() or "normal_practice"
    is_followup = _is_followup_origin(session_origin)
    is_challenge = normalized_mode == "challenge"
    is_weakness_review = normalized_mode == "weakness_review"

    practiced_topic_count = max(len(topic_session_stats), len(scoped_topics))
    poor_topics: list[str] = []
    recovery_failures_total = 0

    for topic, stats in topic_session_stats.items():
        pressure = review_pressure_by_topic.get(topic, {}) or {}
        recovery_failures = int(pressure.get("recovery_failures", 0) or 0)
        recovery_failures_total += recovery_failures
        if (
            stats.get("wrong", 0) >= 2
            or stats.get("accuracy", 1.0) < 0.6
            or float(pressure.get("pressure", 0.0) or 0.0) >= 1.5
            or recovery_failures >= 1
        ):
            poor_topics.append(topic)

    focus_topics = (followup_topics or normalized_review_topics)[:2] if is_followup else normalized_review_topics[:2]
    focus_topic_text = _join_topics(focus_topics)
    primary_focus_topic = focus_topics[0] if focus_topics else None
    primary_focus_stats = topic_session_stats.get(primary_focus_topic or "", {})
    primary_focus_pressure = review_pressure_by_topic.get(primary_focus_topic or "", {}) or {}
    primary_focus_failures = int(primary_focus_pressure.get("recovery_failures", 0) or 0)
    primary_focus_successes = int(primary_focus_pressure.get("recovery_successes", 0) or 0)
    primary_focus_pressure_value = float(primary_focus_pressure.get("pressure", 0.0) or 0.0)

    broad_topic_threshold = 2 if practiced_topic_count <= 2 else (practiced_topic_count + 1) // 2
    broad_weakness = (
        len(poor_topics) >= 2
        and (
            accuracy < 0.6
            or len(poor_topics) >= broad_topic_threshold
            or len(normalized_review_topics) >= broad_topic_threshold
            or recovery_failures_total >= 2
        )
    )
    isolated_recovery_stabilized = (
        len(focus_topics) == 1
        and primary_focus_successes >= 1
        and primary_focus_failures == 0
        and accuracy >= 0.6
        and primary_focus_pressure_value < 1.5
    )
    focused_followup_justified = bool(focus_topics) and not broad_weakness and not isolated_recovery_stabilized
    strong_session = accuracy >= 0.8
    no_repair_signal = not normalized_review_topics and not poor_topics
    challenge_recommendable = challenge_ready and strong_session and no_repair_signal and not is_challenge

    if is_challenge:
        if broad_weakness or accuracy < 0.55:
            topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
            return _make_recommendation_payload(
                "revisit_lecture_content",
                "Recommended next step: Revisit this lecture first",
                (
                    f"This challenge exposed gaps across {topic_text}, so revisiting the lecture before another quiz is the best next step."
                ) if topic_text else
                "This challenge exposed broader gaps in this lecture, so revisiting the lecture before another quiz is the best next step."
            )
        if focused_followup_justified and focus_topic_text:
            return _make_recommendation_payload(
                "focused_follow_up",
                "Recommended next step: Do a focused follow-up",
                f"Challenge mode exposed the most difficulty in {focus_topic_text}, so a short targeted follow-up there is the best next step."
            )
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            "You handled this challenge well, so returning to normal practice is the best next step to keep building breadth."
        )

    if is_followup:
        if broad_weakness or accuracy < 0.55:
            if (
                focused_followup_justified
                and len(focus_topics) == 1
                and (primary_focus_pressure_value >= 1.5 or primary_focus_failures >= 1 or primary_focus_stats.get("wrong", 0) >= 2)
            ):
                return _make_recommendation_payload(
                    "focused_follow_up",
                    "Recommended next step: Do a focused follow-up",
                    f"{focus_topic_text} still needs concentrated work, so one more short focused follow-up there is the best next step."
                )
            topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
            return _make_recommendation_payload(
                "revisit_lecture_content",
                "Recommended next step: Revisit this lecture first",
                (
                    f"This follow-up still showed gaps across {topic_text}, so rereading the lecture before another quiz will help more than repeating the same practice loop."
                ) if topic_text else
                "This follow-up still showed broader gaps, so rereading the lecture before another quiz will help more than repeating the same practice loop."
            )
        if challenge_recommendable:
            return _make_recommendation_payload(
                "try_challenge_mode",
                "Recommended next step: Try challenge mode",
                f"This follow-up was strong, and challenge mode is unlocked for this lecture scope, so a more demanding session is the best next step."
            )
        if focused_followup_justified and len(focus_topics) == 1 and accuracy < 0.75 and (
            primary_focus_pressure_value >= 1.5 or primary_focus_failures >= 1 or primary_focus_stats.get("wrong", 0) >= 2
        ):
            return _make_recommendation_payload(
                "focused_follow_up",
                "Recommended next step: Do a focused follow-up",
                f"{focus_topic_text} still needs a little more reinforcement, so a short focused follow-up there is the best next step."
            )
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            "This follow-up showed steadier performance, so returning to normal practice is the best next step."
        )

    if is_weakness_review:
        if broad_weakness:
            topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
            return _make_recommendation_payload(
                "revisit_lecture_content",
                "Recommended next step: Revisit this lecture first",
                (
                    f"Your mistakes were spread across {topic_text}, so revisiting the lecture before another quiz will help more than pushing further right now."
                ) if topic_text else
                "Your mistakes were spread across several topics, so revisiting the lecture before another quiz will help more than pushing further right now."
            )
        if focused_followup_justified and focus_topic_text:
            return _make_recommendation_payload(
                "focused_follow_up",
                "Recommended next step: Do a focused follow-up",
                f"{focus_topic_text} still needs concentrated reinforcement, so a short focused follow-up there is the best next step."
            )
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            "You stabilized this weak area without one dominant repair signal, so returning to normal practice is the best next step."
        )

    if broad_weakness:
        topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
        return _make_recommendation_payload(
            "revisit_lecture_content",
            "Recommended next step: Revisit this lecture first",
            (
                f"Your mistakes were spread across {topic_text}, so rereading the lecture before another quiz will likely help more than jumping straight into more questions."
            ) if topic_text else
            "Your mistakes were spread across several topics, so rereading the lecture before another quiz will likely help more than jumping straight into more questions."
        )

    if focused_followup_justified and focus_topic_text:
        return _make_recommendation_payload(
            "focused_follow_up",
            "Recommended next step: Do a focused follow-up",
            (
                f"You struggled most with {focus_topic_text}, so a short targeted follow-up there will help more than switching topics now."
            ) if len(focus_topics) == 1 else
            f"You struggled most with {focus_topic_text}, so a short targeted follow-up on those topics is the best next step."
        )

    if challenge_recommendable:
        return _make_recommendation_payload(
            "try_challenge_mode",
            "Recommended next step: Try challenge mode",
            "Your performance in this lecture is strong and stable enough to try a more demanding practice path."
        )

    if strong_session and strongest_topic:
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            f"You are improving without one dominant weak topic, so another normal session is the best way to keep building momentum from {strongest_topic}."
        )

    return _make_recommendation_payload(
        "continue_normal_practice",
        "Recommended next step: Continue normal practice",
        "You are improving without one dominant weak topic, so another normal session is the best way to keep building momentum."
    )


async def _build_content_mastery_summaries(doc: dict, topic_mastery_after: dict) -> list[dict]:
    db = get_db()

    selected_content_ids = doc.get("selected_content_ids", [])
    selected_content_titles = doc.get("selected_content_titles", [])
    course_id = doc.get("course_id")
    topic_mastery_before = doc.get("topic_mastery_before", {}) or {}

    if not selected_content_ids or not course_id:
        return []

    title_by_id = {}
    for idx, content_id in enumerate(selected_content_ids):
        if idx < len(selected_content_titles):
            title_by_id[content_id] = selected_content_titles[idx]

    object_ids = []
    for content_id in selected_content_ids:
        try:
            object_ids.append(ObjectId(content_id))
        except Exception:
            continue

    docs_by_id = {}
    if object_ids:
        content_docs = await db.course_content.find({
            "_id": {"$in": object_ids},
            "course_id": course_id,
        }).to_list(length=len(object_ids))
        docs_by_id = {str(item["_id"]): item for item in content_docs}

    summaries = []
    for content_id in selected_content_ids:
        content_doc = docs_by_id.get(content_id)
        topics = content_doc.get("topics", []) if content_doc else []
        matched_topics = [
            topic for topic in topics
            if topic in topic_mastery_before and topic in topic_mastery_after
        ]

        if not matched_topics:
            continue

        avg_before = sum(topic_mastery_before[topic] for topic in matched_topics) / len(matched_topics)
        avg_after = sum(topic_mastery_after[topic] for topic in matched_topics) / len(matched_topics)

        summaries.append({
            "content_id": content_id,
            "title": (
                (content_doc or {}).get("title")
                or title_by_id.get(content_id)
                or "Selected Lecture"
            ),
            "avg_mastery_before": round(avg_before, 4),
            "avg_mastery_after": round(avg_after, 4),
            "mastery_delta": round(avg_after - avg_before, 4),
            "topic_count": len(matched_topics),
        })

    return summaries


def _build_focused_topic_mastery_summary(doc: dict, topic_mastery_after: dict) -> dict | None:
    summaries = _build_followup_topic_mastery_summaries(doc, topic_mastery_after)
    if len(summaries) != 1:
        return None
    return summaries[0]

async def _finalize_session_history(session_id: str, topic_mastery_after: dict) -> dict:
    db = get_db()
    doc = await db.student_session_history.find_one({"session_id": session_id})
    if not doc:
        return {}

    questions_answered = doc.get("questions_answered", 0)
    correct_answers = doc.get("correct_answers", 0)
    total_time_spent_ms = doc.get("total_time_spent_ms", 0)

    accuracy = (correct_answers / questions_answered) if questions_answered > 0 else 0.0
    avg_time = int(total_time_spent_ms / questions_answered) if questions_answered > 0 else 0

    question_log = doc.get("question_log", [])
    practiced_topics = _get_practiced_topics_from_doc(doc)

    lectures_practised_count = len(doc.get("selected_content_ids", []) or [])
    topics_practised_count = len(practiced_topics)
    content_mastery_summaries = await _build_content_mastery_summaries(doc, topic_mastery_after)
    followup_topic_mastery_summaries = _build_followup_topic_mastery_summaries(doc, topic_mastery_after)
    focused_topic_mastery_summary = _build_focused_topic_mastery_summary(doc, topic_mastery_after)
    followup_topics_practised = [summary["topic"] for summary in followup_topic_mastery_summaries]
    scoped_topics = await _get_selected_scope_topics(doc)
    challenge_readiness = _build_challenge_readiness(topic_mastery_after, scoped_topics)

    topic_session_stats = _compute_topic_session_stats(question_log)
    review_pressure_by_topic = _compute_topic_review_pressure(question_log)

    weakest_topic = None
    strongest_topic = None
    recommended_review_topics: list[str] = []

    if topic_session_stats:
        # strongest = best session-local performance, preferring more evidence
        strongest_topic = max(
            topic_session_stats,
            key=lambda t: (
                topic_session_stats[t]["accuracy"],
                topic_session_stats[t]["attempts"],
                -topic_session_stats[t]["avg_time_spent_ms"],
            )
        )

        recommended_review_topics = _select_recommended_review_topics(
            topic_session_stats,
            review_pressure_by_topic=review_pressure_by_topic,
        )
        if recommended_review_topics:
            weakest_topic = recommended_review_topics[0]

    recommended_review_topic = weakest_topic

    recommendation_payload = _build_session_recommendation(
        accuracy=accuracy,
        review_topics=recommended_review_topics,
        strongest_topic=strongest_topic,
        selected_mode=doc.get("selected_mode"),
        session_origin=doc.get("session_origin"),
        followup_topics=followup_topics_practised,
        scoped_topics=scoped_topics,
        topic_session_stats=topic_session_stats,
        review_pressure_by_topic=review_pressure_by_topic,
        challenge_ready=bool(challenge_readiness.get("ready")),
        challenge_scope_topic_count=int(challenge_readiness.get("scoped_topic_count", 0) or 0),
    )
    recommendation = (recommendation_payload or {}).get("legacy_text")

    ended_at = datetime.now(timezone.utc).isoformat()

    await db.student_session_history.update_one(
        {"session_id": session_id},
        {
            "$set": {
                "ended_at": ended_at,
                "accuracy": accuracy,
                "avg_time_spent_ms": avg_time,
                "topic_mastery_after": topic_mastery_after,
                "practiced_topics": practiced_topics,
                "lectures_practised_count": lectures_practised_count,
                "topics_practised_count": topics_practised_count,
                "content_mastery_summaries": content_mastery_summaries,
                "focused_topic_mastery_summary": focused_topic_mastery_summary,
                "followup_topics_practised": followup_topics_practised,
                "followup_topic_mastery_summaries": followup_topic_mastery_summaries,
                "weakest_topic_this_session": weakest_topic,
                "strongest_topic_this_session": strongest_topic,
                "recommended_review_topic": recommended_review_topic,
                "recommended_review_topics": recommended_review_topics,
                "recommendation": recommendation,
                "recommendation_code": (recommendation_payload or {}).get("code"),
                "recommendation_title": (recommendation_payload or {}).get("title"),
                "recommendation_text": (recommendation_payload or {}).get("text"),
                "review_pressure_by_topic": review_pressure_by_topic,
            }
        }
    )

    return {
        "ended_at": ended_at,
        "accuracy": accuracy,
        "avg_time_spent_ms": avg_time,
        "practiced_topics": practiced_topics,
        "lectures_practised_count": lectures_practised_count,
        "topics_practised_count": topics_practised_count,
        "content_mastery_summaries": content_mastery_summaries,
        "focused_topic_mastery_summary": focused_topic_mastery_summary,
        "followup_topics_practised": followup_topics_practised,
        "followup_topic_mastery_summaries": followup_topic_mastery_summaries,
        "weakest_topic_this_session": weakest_topic,
        "strongest_topic_this_session": strongest_topic,
        "recommended_review_topic": recommended_review_topic,
        "recommended_review_topics": recommended_review_topics,
        "selected_content_ids": doc.get("selected_content_ids", []),
        "course_id": doc.get("course_id"),
        "recommendation": recommendation,
        "recommendation_code": (recommendation_payload or {}).get("code"),
        "recommendation_title": (recommendation_payload or {}).get("title"),
        "recommendation_text": (recommendation_payload or {}).get("text"),
        "session_origin": _normalize_session_origin(doc.get("session_origin")),
    }


def _serialize_session(doc: dict, include_questions: bool = False) -> dict:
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
        "session_origin": _normalize_session_origin(doc.get("session_origin")),
        "selected_content_ids": doc.get("selected_content_ids", []),
        "selected_content_titles": doc.get("selected_content_titles", []),
    }

    if include_questions:
        item["question_log"] = doc.get("question_log", [])

    return item


def _format_logged_answer(options: dict | None, answer_key: str | None) -> str:
    key = str(answer_key or "").strip()
    if not key:
        return "—"

    if not isinstance(options, dict):
        return key

    option_text = str(options.get(key) or "").strip()
    return f"{key} — {option_text}" if option_text else key


def _build_mistake_scope_key(parts: list[str]) -> str:
    normalized_parts = [str(part or "").strip() for part in parts if str(part or "").strip()]
    if not normalized_parts:
        normalized_parts = ["mistake-scope"]
    payload = "||".join(normalized_parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _build_session_content_refs(doc: dict, content_by_id: dict[str, dict]) -> list[dict]:
    selected_content_ids = [
        str(content_id or "").strip()
        for content_id in (doc.get("selected_content_ids") or [])
        if str(content_id or "").strip()
    ]
    selected_content_titles = [
        str(title or "").strip()
        for title in (doc.get("selected_content_titles") or [])
        if str(title or "").strip()
    ]

    refs: list[dict] = []

    for index, content_id in enumerate(selected_content_ids):
        content_doc = content_by_id.get(content_id) or {}
        fallback_title = selected_content_titles[index] if index < len(selected_content_titles) else ""
        refs.append({
            "content_id": content_id,
            "title": str(content_doc.get("title") or fallback_title or "Untitled Content").strip(),
            "week": content_doc.get("week"),
            "content_type": content_doc.get("content_type"),
            "topics": _dedupe_keep_order([
                str(topic or "").strip()
                for topic in (content_doc.get("topics") or [])
                if str(topic or "").strip()
            ]),
        })

    if refs or not selected_content_titles:
        return refs

    for index, title in enumerate(selected_content_titles):
        refs.append({
            "content_id": "",
            "title": title,
            "week": None,
            "content_type": None,
            "topics": [],
        })

    return refs


def _build_mistake_scope_label(content_refs: list[dict]) -> str:
    titles = _dedupe_keep_order([
        str(ref.get("title") or "").strip()
        for ref in (content_refs or [])
        if str(ref.get("title") or "").strip()
    ])

    if not titles:
        return "Selected content scope"
    if len(titles) == 1:
        return f"Selected content scope: {titles[0]}"
    return f"Selected content scope: {titles[0]} + {len(titles) - 1} more"


def _resolve_mistake_lecture_context(doc: dict, entry: dict, content_by_id: dict[str, dict]) -> dict:
    session_content_refs = _build_session_content_refs(doc, content_by_id)
    topic = str(entry.get("topic") or "").strip()

    matching_refs = [
        ref for ref in session_content_refs
        if topic and topic in (ref.get("topics") or [])
    ]

    if len(matching_refs) == 1:
        ref = matching_refs[0]
        content_id = str(ref.get("content_id") or "").strip()
        return {
            "lecture_key": f"content_{content_id}" if content_id else f"content_{_build_mistake_scope_key([ref.get('title')])}",
            "lecture_title": ref.get("title") or "Untitled Content",
            "lecture_scope_kind": "content",
            "lecture_week": ref.get("week"),
        }

    if len(matching_refs) > 1:
        return {
            "lecture_key": f"scope_{_build_mistake_scope_key([ref.get('content_id') or ref.get('title') for ref in matching_refs])}",
            "lecture_title": _build_mistake_scope_label(matching_refs),
            "lecture_scope_kind": "scope",
            "lecture_week": None,
        }

    if len(session_content_refs) == 1:
        ref = session_content_refs[0]
        content_id = str(ref.get("content_id") or "").strip()
        return {
            "lecture_key": f"content_{content_id}" if content_id else f"content_{_build_mistake_scope_key([ref.get('title')])}",
            "lecture_title": ref.get("title") or "Untitled Content",
            "lecture_scope_kind": "content" if content_id and not str(content_id).startswith("title_only_") else "scope",
            "lecture_week": ref.get("week"),
        }

    if session_content_refs:
        return {
            "lecture_key": f"scope_{_build_mistake_scope_key([ref.get('content_id') or ref.get('title') for ref in session_content_refs])}",
            "lecture_title": _build_mistake_scope_label(session_content_refs),
            "lecture_scope_kind": "scope",
            "lecture_week": None,
        }

    fallback_titles = _dedupe_keep_order([
        str(title or "").strip()
        for title in (doc.get("selected_content_titles") or [])
        if str(title or "").strip()
    ])
    if fallback_titles:
        return {
            "lecture_key": f"scope_{_build_mistake_scope_key(fallback_titles)}",
            "lecture_title": _build_mistake_scope_label([{"title": title} for title in fallback_titles]),
            "lecture_scope_kind": "scope",
            "lecture_week": None,
        }

    return {
        "lecture_key": "scope_unknown",
        "lecture_title": "Selected content scope",
        "lecture_scope_kind": "scope",
        "lecture_week": None,
    }


def _build_mistake_recovery_context(question_log: list[dict], question_index: int) -> dict | None:
    if question_index < 0 or question_index >= len(question_log):
        return None

    entry = question_log[question_index] or {}
    context: dict[str, object] = {}

    if entry.get("recovery_step_available"):
        context["guided_recovery_offered"] = True
        trigger_reason = str(entry.get("recovery_trigger_reason") or "").strip()
        if trigger_reason:
            context["trigger_reason"] = trigger_reason
    if entry.get("worked_example_primer_shown"):
        context["worked_example_primer_used"] = True
        primer_source = str(entry.get("worked_example_primer_source") or "").strip()
        primer_choice = str(entry.get("worked_example_primer_choice") or "").strip()
        if primer_source:
            context["worked_example_primer_source"] = primer_source
        if primer_choice:
            context["worked_example_primer_choice"] = primer_choice

    next_index = question_index + 1
    if next_index < len(question_log):
        next_entry = question_log[next_index] or {}
        same_topic = (
            str(next_entry.get("recovery_for_topic") or next_entry.get("topic") or "").strip()
            == str(entry.get("topic") or "").strip()
        )
        if next_entry.get("is_recovery_step") and same_topic:
            context["guided_recovery_used"] = True
            context["recovery_outcome"] = next_entry.get("recovery_outcome")

    return context or None


def _serialize_mistake_entry(doc: dict, entry: dict, question_index: int, question_log: list[dict]) -> dict:
    options = entry.get("options") if isinstance(entry.get("options"), dict) else {}
    session_id = str(doc.get("session_id") or "").strip()
    session_timestamp = doc.get("ended_at") or doc.get("started_at")

    difficulty = entry.get("difficulty", 3)
    try:
        difficulty = int(difficulty)
    except (TypeError, ValueError):
        difficulty = 3

    return {
        "session_id": session_id,
        "session_ended_at": session_timestamp,
        "session_reference": f"Session {session_id[:8]}" if session_id else "Session",
        "question_id": entry.get("question_id"),
        "question_text": entry.get("question_text") or entry.get("question_id") or "Question unavailable",
        "topic": entry.get("topic") or "General",
        "options": options,
        "selected_answer": entry.get("selected_answer"),
        "selected_answer_text": _format_logged_answer(options, entry.get("selected_answer")),
        "correct_answer": entry.get("correct_answer"),
        "correct_answer_text": _format_logged_answer(options, entry.get("correct_answer")),
        "explanation": entry.get("explanation") or "",
        "difficulty": difficulty,
        "is_correct": False,
        "time_spent_ms": int(entry.get("time_spent_ms", 0) or 0),
        "confidence": entry.get("confidence"),
        "recovery_context": _build_mistake_recovery_context(question_log, question_index),
    }


def _sort_mistake_entries(entries: list[dict]) -> list[dict]:
    return sorted(
        entries,
        key=lambda item: _parse_iso_datetime(item.get("session_ended_at")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )


def _serialize_mistake_journal_summary(groups: list[dict]) -> list[dict]:
    summaries: list[dict] = []

    for group in groups:
        summaries.append({
            "lecture_key": group.get("lecture_key"),
            "lecture_title": group.get("lecture_title"),
            "lecture_scope_kind": group.get("lecture_scope_kind"),
            "lecture_week": group.get("lecture_week"),
            "mistake_count": group.get("mistake_count", 0),
            "topic_count": group.get("topic_count", 0),
            "latest_at": group.get("latest_at"),
            "topics": [
                {
                    "topic": topic_group.get("topic"),
                    "mistake_count": topic_group.get("mistake_count", 0),
                    "latest_at": topic_group.get("latest_at"),
                }
                for topic_group in (group.get("topics") or [])
            ],
        })

    return summaries


async def _build_mistake_journal(student_id: str, course_id: str) -> list[dict]:
    db = get_db()
    content_docs = await db.course_content.find(
        {"course_id": course_id},
        {"_id": 1, "title": 1, "week": 1, "content_type": 1, "topics": 1}
    ).to_list(length=None)
    content_by_id = {
        str(doc.get("_id")): doc
        for doc in content_docs
        if doc.get("_id") is not None
    }

    cursor = db.student_session_history.find(
        {
            "student_id": student_id,
            "course_id": course_id,
            "ended_at": {"$ne": None},
        }
    ).sort("started_at", -1)

    grouped: dict[str, dict] = {}

    async for doc in cursor:
        question_log = doc.get("question_log") or []
        if not isinstance(question_log, list):
            continue

        session_timestamp = doc.get("ended_at") or doc.get("started_at")

        for question_index, entry in enumerate(question_log):
            if not isinstance(entry, dict):
                continue
            if entry.get("is_recovery_step"):
                continue
            if entry.get("counts_toward_session_score") is False:
                continue
            if entry.get("is_correct"):
                continue

            lecture_context = _resolve_mistake_lecture_context(doc, entry, content_by_id)
            lecture_key = lecture_context["lecture_key"]
            topic = str(entry.get("topic") or "").strip() or "General"
            group = grouped.setdefault(
                lecture_key,
                {
                    "lecture_key": lecture_key,
                    "lecture_title": lecture_context["lecture_title"],
                    "lecture_scope_kind": lecture_context["lecture_scope_kind"],
                    "lecture_week": lecture_context.get("lecture_week"),
                    "mistake_count": 0,
                    "latest_at": None,
                    "topics_by_name": {},
                },
            )

            group["mistake_count"] += 1
            if session_timestamp and (
                not group["latest_at"]
                or (_parse_iso_datetime(session_timestamp) or datetime.min.replace(tzinfo=timezone.utc))
                > (_parse_iso_datetime(group["latest_at"]) or datetime.min.replace(tzinfo=timezone.utc))
            ):
                group["latest_at"] = session_timestamp

            topic_group = group["topics_by_name"].setdefault(
                topic,
                {
                    "topic": topic,
                    "mistake_count": 0,
                    "latest_at": None,
                    "entries": [],
                },
            )
            topic_group["mistake_count"] += 1
            if session_timestamp and (
                not topic_group["latest_at"]
                or (_parse_iso_datetime(session_timestamp) or datetime.min.replace(tzinfo=timezone.utc))
                > (_parse_iso_datetime(topic_group["latest_at"]) or datetime.min.replace(tzinfo=timezone.utc))
            ):
                topic_group["latest_at"] = session_timestamp

            topic_group["entries"].append(
                _serialize_mistake_entry(
                    doc=doc,
                    entry=entry,
                    question_index=question_index,
                    question_log=question_log,
                )
            )

    groups: list[dict] = []
    for group in grouped.values():
        topic_groups = list(group.get("topics_by_name", {}).values())
        for topic_group in topic_groups:
            topic_group["entries"] = _sort_mistake_entries(topic_group.get("entries", []))

        topic_groups.sort(key=lambda topic_group: str(topic_group.get("topic") or "").lower())
        topic_groups.sort(
            key=lambda topic_group: _parse_iso_datetime(topic_group.get("latest_at")) or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        topic_groups.sort(key=lambda topic_group: int(topic_group.get("mistake_count", 0)), reverse=True)

        groups.append({
            "lecture_key": group.get("lecture_key"),
            "lecture_title": group.get("lecture_title"),
            "lecture_scope_kind": group.get("lecture_scope_kind"),
            "lecture_week": group.get("lecture_week"),
            "mistake_count": group.get("mistake_count", 0),
            "topic_count": len(topic_groups),
            "latest_at": group.get("latest_at"),
            "topics": topic_groups,
        })

    groups.sort(key=lambda group: str(group.get("lecture_title") or "").lower())
    groups.sort(
        key=lambda group: _parse_iso_datetime(group.get("latest_at")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    groups.sort(key=lambda group: int(group.get("mistake_count", 0)), reverse=True)
    return groups

async def _bank_question(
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
        if _concept_repeats_too_soon(
            _question_concept_focus(question),
            recent_concepts or [],
            target_questions=target_questions,
            mode=mode,
        ):
            continue
        if git_workflow_scope and _question_family_repeats_too_soon(
            _question_family(question, course_id=course_id),
            recent_families or [],
            target_questions=target_questions,
            mode=mode,
        ):
            continue
        logger.info("[BANK] Reused topic=%s difficulty=%s", topic, difficulty)
        return question

    logger.info("[BANK] Nothing new for this learner topic=%s difficulty=%s", topic, difficulty)
    return None


async def _write_question(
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


async def _bank_or_new_question(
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
    question = await _bank_question(**request)
    source = "bank" if question else "generated"
    if question is None:
        try:
            question = await _write_question(**request)
        except ValueError:
            question = await question_bank.closest(
                student_id=state["student_id"], course_id=course_id, topics=[topic],
                difficulty=difficulty, source_text=source_text)
            if question is None:
                raise
            source = "bank"
    await question_bank.mark_seen(question, student_id=state["student_id"], course_id=course_id)
    return question, source


def _question_request(
    *,
    student_id: str,
    course_id: str,
    topic: str,
    source_text: str,
    session_doc: dict | None,
    mode: str,
    target_questions: int,
) -> dict:
    """What every question of this session has in common, including what came just before."""
    question_log = (session_doc or {}).get("question_log") or []
    git_workflow_scope = is_csen603_git_workflow_scope(course_id, topic, source_text)
    return {
        "student_id": student_id,
        "course_id": course_id,
        "source_text": source_text,
        "recent_concepts": _recent_concept_focuses_from_question_log(question_log),
        "recent_families": (
            _recent_question_families_from_question_log(question_log, course_id=course_id)
            if git_workflow_scope else []
        ),
        "target_questions": target_questions,
        "mode": mode,
        "git_workflow_scope": git_workflow_scope,
    }


def _question_work(slot: tuple, request: tuple, work) -> asyncio.Task:
    """The running or finished job for this request. A failed one is started again."""
    known_request, task = _QUESTION_WORK.get(slot) or (None, None)
    has_failed = task is not None and task.done() and (task.cancelled() or task.exception() is not None)
    if known_request == request and not has_failed:
        return task

    async def run():
        try:
            return await work()
        except Exception as error:
            logger.warning("[NEXT] No question request=%s error=%s", request, str(error)[:300])
            raise

    task = asyncio.create_task(run())
    # Reading the error here keeps Python from reporting it again when nobody asks for the result.
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    _QUESTION_WORK.pop(slot, None)
    _QUESTION_WORK[slot] = (request, task)
    if len(_QUESTION_WORK) > QUESTION_WORK_LIMIT:  # sessions that were left unfinished
        _QUESTION_WORK.pop(next(iter(_QUESTION_WORK)))
    return task


async def _question_or_wait(task: asyncio.Task) -> dict:
    """The finished question, or STILL_PREPARING when it needs more time than a request has."""
    await asyncio.wait({task}, timeout=REPLY_WITHIN_SECONDS)
    if not task.done():
        return dict(STILL_PREPARING)
    try:
        return dict(task.result())
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error))


async def _next_session_question(
    *,
    student_id: str,
    course_id: str,
    session_doc: dict | None,
    topic: str,
    difficulty: int,
    source_text: str,
    mode: str,
    target_questions: int,
) -> dict:
    """The next question for a session: from the bank, or new, or the closest one the bank has."""
    question_log = (session_doc or {}).get("question_log") or []
    session_topics = (session_doc or {}).get("session_topics") or [topic]
    request = _question_request(
        student_id=student_id,
        course_id=course_id,
        topic=topic,
        source_text=source_text,
        session_doc=session_doc,
        mode=mode,
        target_questions=target_questions,
    )
    git_challenge = _is_git_challenge_scope(course_id, source_text, mode)
    topic, difficulty = _apply_git_challenge_runtime_guard(
        topic=topic,
        difficulty=int(difficulty),
        course_id=course_id,
        source_text=source_text,
        mode=mode,
        recent_concepts=request["recent_concepts"],
        recent_families=request["recent_families"],
        session_topics=session_topics,
        question_log=question_log,
    )

    async def write(new_topic: str, new_difficulty: int, allow_dedupe_relaxation: bool = True) -> dict | None:
        logger.info("[NEXT] Writing topic=%s difficulty=%s", new_topic, new_difficulty)
        try:
            return await _write_question(
                **request,
                topic=new_topic,
                difficulty=new_difficulty,
                max_live_attempts=GIT_OPENING_CHALLENGE_MAX_LIVE_ATTEMPTS if git_challenge else None,
                max_provider_model_attempts=GIT_CHALLENGE_LIVE_PROVIDER_ATTEMPT_BUDGET if git_challenge else None,
                allow_dedupe_relaxation=allow_dedupe_relaxation,
                question_position=_git_challenge_next_question_position(session_doc),
            )
        except ValueError as error:
            logger.warning("[NEXT] Not written topic=%s difficulty=%s error=%s", new_topic, new_difficulty, str(error)[:200])
            return None

    async def from_another_git_topic() -> dict | None:
        for other_topic in _git_challenge_fallback_topics(session_topics, topic, source_text, question_log):
            question = await write(other_topic, min(difficulty, 4), False)
            if question:
                return question
        return await write(topic, 3)

    async def from_git_template() -> dict | None:
        try:
            return build_git_template_fallback_question(
                topic,
                difficulty,
                source_text=source_text,
                session_topics=session_topics,
                excluded_hashes=list(await question_bank.seen_hashes(student_id, course_id, topic)),
            )
        except ValueError:
            return None

    question = (
        await _bank_question(topic=topic, difficulty=difficulty, **request)
        or await write(topic, difficulty, not git_challenge)
        or await question_bank.closest(
            student_id=student_id,
            course_id=course_id,
            topics=_dedupe_keep_order([topic, *session_topics]),
            difficulty=difficulty,
            source_text=source_text,
        )
    )
    if question is None and git_challenge:
        question = await from_another_git_topic() or await from_git_template()
    if question is None:
        raise ValueError("No AI could write a usable question just now.")

    await question_bank.mark_seen(question, student_id=student_id, course_id=course_id)
    logger.info("[NEXT] Ready topic=%s difficulty=%s", question.get("topic"), question.get("difficulty"))
    return question


def _prepare_next_question(*, student_id: str, course_id: str, session_doc: dict, topic: str, difficulty: int) -> None:
    """Start on the next question now, while the learner reads the feedback."""
    async def work() -> dict:
        scope = await _resolve_content_scope(course_id, session_doc.get("selected_content_ids"))
        return await _next_session_question(
            student_id=student_id,
            course_id=course_id,
            session_doc=session_doc,
            topic=topic,
            difficulty=difficulty,
            source_text=scope["source_text"],
            mode=str(session_doc.get("selected_mode") or "normal_practice"),
            target_questions=int(session_doc.get("target_questions") or 10),
        )

    slot = (student_id, str(session_doc["session_id"]))
    _QUESTION_WORK.pop(slot, None)  # the last question has been answered
    _question_work(slot, (topic, int(difficulty)), work)


def _get_content_source_version(doc: dict) -> str:
    return str(
        doc.get("assessment_version")
        or doc.get("updated_at")
        or doc.get("uploaded_at")
        or doc.get("_id")
        or ""
    )


def _serialize_content_item(doc: dict, include_source_text: bool = False) -> dict:
    item = {
        "id": str(doc["_id"]),
        "course_id": doc.get("course_id"),
        "course_name": doc.get("course_name"),
        "week": doc.get("week"),
        "content_type": doc.get("content_type"),
        "title": doc.get("title"),
        "topics": doc.get("topics", []),
        "active": doc.get("active", True),
        "source_version": _get_content_source_version(doc),
    }
    if include_source_text:
        item["source_text"] = doc.get("source_text", "")
    return item


def _parse_object_id(content_id: str) -> ObjectId:
    try:
        return ObjectId(content_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid content ID.")
    
def _dedupe_keep_order(values: list[str]) -> list[str]:
    seen = set()
    out = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _apply_focus_topics(
    resolved_topics: list[str],
    focus_topics: list[str] | None,
) -> tuple[list[str], list[str], str | None]:
    normalized_focus_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (focus_topics or [])
        if str(topic).strip()
    ])
    if not normalized_focus_topics:
        return resolved_topics, [], None

    valid_focus_topics = [
        topic for topic in normalized_focus_topics
        if topic in resolved_topics
    ][:2]
    if not valid_focus_topics:
        return resolved_topics, [], None

    return valid_focus_topics, valid_focus_topics, valid_focus_topics[0]


def _set_session_followup_state(
    state: dict,
    mode: str,
    focus_topics: list[str] | None,
    focused_topic: str | None,
    session_origin: str | None,
) -> bool:
    normalized_origin = _normalize_session_origin(session_origin)
    is_focused_followup = (
        _is_focused_followup_session(mode, focus_topics, normalized_origin)
        and focused_topic is not None
    )
    state["current_session_origin"] = normalized_origin
    state["current_is_focused_followup"] = is_focused_followup
    state["current_focus_topic"] = focused_topic if is_focused_followup else None

    if is_focused_followup:
        logger.info(
            "[FOLLOWUP] Focused follow-up detected topic=%s mode=%s origin=%s",
            focused_topic,
            mode,
            normalized_origin,
        )

    return is_focused_followup

# ── Routes ────────────────────────────────────────────────────────────────────

async def _with_topic_level(question: dict, student_id: str, course_id: str) -> dict:
    """Add the learner's level in the question's topic, so the page can show it before the answer."""
    state = await get_db().student_states.find_one(
        {"student_id": student_id, "course_id": course_id}, {"topic_mastery": 1})
    levels = (state or {}).get("topic_mastery") or {}
    return {**question, "topic_mastery": levels.get(question.get("topic"), 0.5)}


@router.post("/generate")
async def generate(req: GenerateRequest):
    question = await _next_question(req)
    if question.get("still_preparing"):
        return question
    return await _with_topic_level(question, req.student_id, req.course_id)


async def _next_question(req: GenerateRequest) -> dict:
    session_doc = await _load_active_session_doc(req.student_id, req.course_id, req.session_id)

    async def work() -> dict:
        return await _next_session_question(
            student_id=req.student_id,
            course_id=req.course_id,
            session_doc=session_doc,
            topic=req.topic,
            difficulty=req.difficulty,
            source_text=req.source_text,
            mode=str((session_doc or {}).get("selected_mode") or req.mode or "normal_practice"),
            target_questions=int((session_doc or {}).get("target_questions") or req.question_count or 10),
        )

    # Until it is answered, asking again returns the same question. Without a session there is
    # no answer to wait for, so each request is its own job.
    session_id = str((session_doc or {}).get("session_id") or uuid4())
    task = _question_work((req.student_id, session_id), (req.topic, int(req.difficulty)), work)
    return await _question_or_wait(task)


@router.post("/submit", response_model=SubmitResponse)
async def submit(req: SubmitRequest):
    """Submit an answer, update mastery, log session analytics, return next parameters.

    Sending the same question again returns the same outcome and changes nothing.
    """
    is_correct = req.selected_answer == req.correct_answer

    # Load state from MongoDB
    state = await _get_state(req.student_id, req.course_id, [req.topic])
    current_session_origin = _normalize_session_origin(state.get("current_session_origin"))
    current_mode = state.get("current_session_mode", "normal_practice")
    db = get_db()
    session_doc_before = None

    if req.topic not in state["topic_mastery"]:
        if req.topic not in (state.get("session_topics") or []):
            raise HTTPException(status_code=422, detail="This topic is not part of the course content.")
        state["topic_mastery"][req.topic] = 0.5
    normalized_confidence = normalize_confidence_level(req.confidence)

    if req.session_id:
        session_doc_before = await db.student_session_history.find_one({"session_id": req.session_id})

    earlier_entry = _find_logged_answer(session_doc_before, req.question_uid)
    is_retry = earlier_entry is not None
    if is_retry:
        is_correct = bool(earlier_entry.get("is_correct"))
        mastery_change = earlier_entry.get("mastery_change")
        mastery_reason = earlier_entry.get("mastery_reason")
    elif _is_finished_session_doc(session_doc_before):
        raise HTTPException(status_code=409, detail="This session is already finished.")
    else:
        # Run adaptive logic
        mastery_before = state["topic_mastery"][req.topic]
        evidence = {
            "correct": is_correct,
            "time_ms": req.time_spent_ms,
            "time_context": req.time_context,
            "confidence": normalized_confidence,
            "difficulty": max(1, min(5, req.difficulty)),
            "rule": MASTERY_RULE,
        }
        state = process_answer(state=state, topic=req.topic, **evidence)
        mastery_change = round(state["topic_mastery"][req.topic] - mastery_before, 4)
        mastery_reason = explain_mastery_change(mastery_before, **evidence)

    # Decide next parameters (scoped to current session topics)
    allowed_topics = state.get("session_topics") or list(state["topic_mastery"].keys()) or [req.topic]

    scoped_mastery = {
        topic: state["topic_mastery"].get(topic, 0.5)
        for topic in allowed_topics
    }

    current_mode = state.get("current_session_mode", "normal_practice")
    next_topic, next_mode = select_next_topic(
        scoped_mastery,
        mode=current_mode,
        recent_answers=state.get("recent_answers", []),
        total_answers=state.get("total_answers", 0),
    )

    next_topic_mastery = state["topic_mastery"].get(next_topic, 0.5)
    next_difficulty = select_difficulty(next_topic_mastery)
    state["current_difficulty"] = next_difficulty

    updated_mastery = state["topic_mastery"].get(req.topic, 0.5)

    # Support features
    support_features = []
    recent = state["recent_answers"]

    consecutive_wrong = 0
    for ans in reversed(recent):
        if not ans["correct"]:
            consecutive_wrong += 1
        else:
            break

    narrative_bridge = _build_narrative_bridge(
        is_correct=is_correct,
        current_topic=req.topic,
        next_topic=next_topic,
        next_mode=next_mode,
        session_origin=current_session_origin,
        current_difficulty=req.difficulty,
        next_difficulty=next_difficulty,
        consecutive_wrong=consecutive_wrong,
        current_topic_mastery=state["topic_mastery"].get(req.topic, 0.5),
        next_topic_mastery=state["topic_mastery"].get(next_topic, 0.5),
    )

    support_features.append("explain_simpler")
    support_features.append("explain_step_by_step")
    support_features.append("one_more_like_this")

    if not is_correct:
        # Always show normal explanation and offer a simpler version immediately
        support_features.append("explanation")

    session_complete = False
    session_summary = {}
    recovery_step_available = False
    recovery_reason = None
    recovery_topic = None
    recovery_message = None

    if is_retry:
        offer = state.get("pending_recovery_offer") or {}
        if offer.get("session_id") == req.session_id and offer.get("question_logged_at") == earlier_entry.get("logged_at"):
            recovery_step_available = True
            recovery_reason = offer.get("trigger_reason")
            recovery_topic = offer.get("topic")
            recovery_message = RECOVERY_SUPPORT_MESSAGE
        session_complete = _is_finished_session_doc(session_doc_before)
        if session_complete:
            session_summary = session_doc_before
            if session_doc_before.get("ended_at") is None:
                # The first attempt stopped before the summary was written.
                session_summary = await _finalize_session_history(req.session_id, scoped_mastery)
    elif req.session_id:
        prior_question_log = (session_doc_before or {}).get("question_log", [])
        answered_after_submission = int((session_doc_before or {}).get("questions_answered", 0)) + 1
        target_questions = int((session_doc_before or {}).get("target_questions", 10))
        question_logged_at = datetime.now(timezone.utc).isoformat()
        recovery_reason = _detect_recovery_trigger(
            current_mode=current_mode,
            session_origin=current_session_origin,
            session_complete=answered_after_submission >= target_questions,
            is_correct=is_correct,
            topic=req.topic,
            time_spent_ms=req.time_spent_ms,
            time_context=req.time_context,
            confidence=normalized_confidence,
            question_log=prior_question_log,
        )
        question_entry = {
            "question_uid": req.question_uid,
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
            "time_context": _normalize_recovery_time_context(req.time_context) or "unknown",
            "confidence": normalized_confidence,
            "mastery_change": mastery_change,
            "mastery_reason": mastery_reason,
            "support_features_shown": support_features,
            "logged_at": question_logged_at,
            "is_recovery_step": False,
            "counts_toward_session_score": True,
            "recovery_step_available": bool(recovery_reason),
            "recovery_trigger_reason": recovery_reason,
        }
        question_entry["concept_focus"] = _question_concept_focus(question_entry)
        question_entry["question_family"] = _question_family(question_entry, course_id=req.course_id)

        was_logged = await _append_question_log(
            session_id=req.session_id,
            question_entry=question_entry,
            is_correct=is_correct,
            time_spent_ms=req.time_spent_ms,
            question_difficulty=req.difficulty,
            end_difficulty=next_difficulty,
            counts_toward_session=True,
        )
        if not was_logged and session_doc_before:
            # The same answer arrived twice at once and the other request won.
            return await submit(req)

        session_doc = await db.student_session_history.find_one({"session_id": req.session_id})
        if session_doc:
            answered = session_doc.get("questions_answered", 0)
            target = session_doc.get("target_questions", 10)
            session_complete = answered >= target

            if session_complete:
                _clear_recovery_state(state)
                topic_mastery_after = {
                    topic: state["topic_mastery"].get(topic, 0.5)
                    for topic in allowed_topics
                }
                await _save_state(state)
                session_summary = await _finalize_session_history(req.session_id, topic_mastery_after)
            else:
                _clear_recovery_state(state)
                if recovery_reason:
                    _set_pending_recovery_offer(
                        state,
                        session_id=req.session_id,
                        topic=req.topic,
                        difficulty=req.difficulty,
                        trigger_reason=recovery_reason,
                        question_id=req.question_id,
                        question_logged_at=question_logged_at,
                    )
                    recovery_step_available = True
                    recovery_topic = req.topic
                    recovery_message = RECOVERY_SUPPORT_MESSAGE
        else:
            _clear_recovery_state(state)
    else:
        _clear_recovery_state(state)

    if not is_retry:
        await _save_state(state)
        if session_doc_before and not session_complete:
            _prepare_next_question(
                student_id=req.student_id,
                course_id=req.course_id,
                session_doc=session_doc,
                topic=next_topic,
                difficulty=next_difficulty,
            )

    return SubmitResponse(
        is_correct=is_correct,
        explanation="See the question explanation field.",
        updated_mastery=updated_mastery,
        mastery_change=mastery_change,
        mastery_reason=mastery_reason,
        next_difficulty=next_difficulty,
        next_topic=next_topic,
        next_mode=next_mode,
        support_features=support_features,
        session_complete=session_complete,
        session_recommendation=session_summary.get("recommendation"),
        recommendation_code=session_summary.get("recommendation_code"),
        recommendation_title=session_summary.get("recommendation_title"),
        recommendation_text=session_summary.get("recommendation_text"),
        weakest_topic_this_session=session_summary.get("weakest_topic_this_session"),
        strongest_topic_this_session=session_summary.get("strongest_topic_this_session"),
        session_accuracy=session_summary.get("accuracy"),
        avg_time_spent_ms=session_summary.get("avg_time_spent_ms"),
        lectures_practised_count=session_summary.get("lectures_practised_count"),
        topics_practised_count=session_summary.get("topics_practised_count"),
        content_mastery_summaries=session_summary.get("content_mastery_summaries"),
        recommended_review_topic=session_summary.get("recommended_review_topic"),
        recommended_review_topics=session_summary.get("recommended_review_topics"),
        selected_content_ids=session_summary.get("selected_content_ids"),
        course_id=session_summary.get("course_id"),
        session_origin=session_summary.get("session_origin", current_session_origin),
        focused_topic_mastery_summary=session_summary.get("focused_topic_mastery_summary"),
        followup_topics_practised=session_summary.get("followup_topics_practised"),
        followup_topic_mastery_summaries=session_summary.get("followup_topic_mastery_summaries"),
        narrative_bridge=narrative_bridge,
        recovery_step_available=recovery_step_available,
        recovery_message=recovery_message,
        recovery_reason=recovery_reason,
        recovery_topic=recovery_topic,
    )


@router.get("/state/{student_id}/{course_id}")
async def get_state(student_id: str, course_id: str):
    """Fetch current adaptive state for a student."""
    db = get_db()
    state = await db.student_states.find_one(
        _state_key(student_id, course_id),
        {"_id": 0}
    )
    if not state:
        raise HTTPException(status_code=404, detail="Student state not found")

    stats = await _compute_overall_stats(student_id, course_id)
    state["completed_sessions"] = stats["completed_sessions"]
    state["completed_questions_answered"] = stats["completed_questions_answered"]
    state["completed_correct_answers"] = stats["completed_correct_answers"]
    state["overall_accuracy"] = stats["overall_accuracy"]
    state["overall_avg_time_spent_ms"] = stats["overall_avg_time_spent_ms"]

    return state


@router.get("/mastery/{student_id}/{course_id}", response_model=MasteryResponse)
async def get_mastery(student_id: str, course_id: str):
    """Full mastery breakdown for progress dashboard."""
    db = get_db()
    state = await db.student_states.find_one(
        _state_key(student_id, course_id),
        {"_id": 0}
    )
    if not state:
        raise HTTPException(status_code=404, detail="Student state not found")

    mastery = state["topic_mastery"]
    topic_labels = {
        topic: _mastery_label(value)
        for topic, value in mastery.items()
    }

    weak_topics = [
    t for t, lbl in topic_labels.items()
    if lbl in {"Struggling", "Emerging"}
    ]

    strong_topics = [
        t for t, lbl in topic_labels.items()
        if lbl in {"Proficient", "Mastered"}
    ]

    return MasteryResponse(
        student_id=student_id,
        course_id=course_id,
        topic_mastery=mastery,
        topic_labels=topic_labels,
        weak_topics=weak_topics,
        strong_topics=strong_topics
    )

@router.post("/session/start")
async def session_start(req: GenerateRequest):
    """
    Resolve content, check diagnostic status, and decide what happens next.

    If all selected content items have already been diagnosed at their current
    version -> create session immediately and return session metadata.

    If any item is new or has been updated since last diagnostic ->
    do NOT create session_history yet. Return diagnostic metadata only.
    The XBlock runs the diagnostic, then calls /session/finalize.
    """
    db = get_db()

    if not req.content_ids:
        raise HTTPException(
            status_code=422,
            detail="Please select at least one content item.",
        )

    requested_mode = (
        req.mode
        if req.mode in {"auto", "normal_practice", "weakness_review", "challenge"}
        else "normal_practice"
    )
    requested_session_origin = _normalize_session_origin(req.session_origin)

    # Resolve selected content items by real Mongo _id
    resolved_topics: list[str] = []
    resolved_source_text: str = ""
    diagnostic_items: list[dict] = []
    resolved_content_titles: list[str] = []

    for content_id in req.content_ids:
        try:
            oid = ObjectId(content_id)
        except Exception:
            continue

        item = await db.course_content.find_one({
            "_id": oid,
            "course_id": req.course_id,
            "active": True,
        })
        if not item:
            continue

        topics = item.get("topics", [])
        source_text = item.get("source_text", "")
        source_version = _get_content_source_version(item)

        resolved_topics.extend(topics)
        resolved_source_text += "\n\n" + source_text
        resolved_content_titles.append(item.get("title", ""))

        target_questions = diagnostic_target_question_count(len(topics))
        coverage_goal = diagnostic_coverage_goal(len(topics), target_questions)

        diagnostic_items.append({
            "content_id": str(item["_id"]),
            "title": item.get("title", ""),
            "topics": topics,
            "source_text": source_text,
            "source_version": source_version,
            "diagnostic_target_questions": target_questions,
            "diagnostic_coverage_goal": coverage_goal,
        })

    # Deduplicate topics while preserving order
    seen = set()
    deduped_topics = []
    for topic in resolved_topics:
        if topic not in seen:
            seen.add(topic)
            deduped_topics.append(topic)
    resolved_topics = deduped_topics
    resolved_content_titles = _dedupe_keep_order(resolved_content_titles)

    if not resolved_topics:
        raise HTTPException(
            status_code=404,
            detail="No active content found for the selected items.",
        )

    scoped_topics = list(resolved_topics)
    resolved_topics, applied_focus_topics, focused_topic = _apply_focus_topics(resolved_topics, req.focus_topics)
    if applied_focus_topics:
        logger.info(
            "[SESSION] Focus topics applied topics=%s mode=%s",
            applied_focus_topics,
            requested_mode,
        )
    elif req.focus_topics:
        logger.info(
            "[SESSION] Focus topic unavailable requested=%s mode=%s",
            req.focus_topics,
            requested_mode,
        )

    # Load or create state
    state = await _get_state(req.student_id, req.course_id, resolved_topics)

    if "topic_mastery_source" not in state:
        state["topic_mastery_source"] = {}

    for topic in resolved_topics:
        if topic not in state["topic_mastery"]:
            state["topic_mastery"][topic] = 0.5
        if topic not in state["topic_mastery_source"]:
            state["topic_mastery_source"][topic] = "default_prior"

    for topic in scoped_topics:
        if topic not in state["topic_mastery"]:
            state["topic_mastery"][topic] = 0.5
        if topic not in state["topic_mastery_source"]:
            state["topic_mastery_source"][topic] = "default_prior"

    if requested_mode == "challenge":
        challenge_readiness = _build_challenge_readiness(
            topic_mastery=state.get("topic_mastery", {}),
            scoped_topics=scoped_topics,
        )
        if not challenge_readiness["ready"]:
            await _save_state(state)
            logger.info(
                "[CHALLENGE] Blocked start course=%s topics=%s avg=%.3f proficient=%s/%s",
                req.course_id,
                len(scoped_topics),
                challenge_readiness["avg_mastery"],
                challenge_readiness["proficient_topic_count"],
                challenge_readiness["required_proficient_topics"],
            )
            return _challenge_not_ready_response(challenge_readiness)

    # Determine which selected items still need diagnostic
    items_needing_diagnostic = [
        item for item in diagnostic_items
        if not is_content_diagnosed(
            state,
            make_content_key(item["content_id"], item["source_version"])
        )
    ]
    diagnostic_needed = len(items_needing_diagnostic) > 0

    # Pick starting topic order + difficulty for this session scope
    scoped_mastery = {
        topic: state["topic_mastery"].get(topic, 0.5)
        for topic in resolved_topics
    }

    start_topic, effective_mode = select_next_topic(
        scoped_mastery,
        mode=requested_mode,
        recent_answers=state.get("recent_answers", []),
        total_answers=state.get("total_answers", 0),
    )

    resolved_topics = [start_topic] + [t for t in resolved_topics if t != start_topic]

    state["session_topics"] = resolved_topics
    state["current_session_mode"] = requested_mode
    _clear_recovery_state(state)
    _set_session_followup_state(
        state=state,
        mode=requested_mode,
        focus_topics=applied_focus_topics,
        focused_topic=focused_topic,
        session_origin=requested_session_origin,
    )
    state["current_difficulty"] = select_session_start_difficulty(
        state.get("topic_mastery", {}),
        resolved_topics,
        mode=requested_mode,
    )
    resolved_topics, state["current_difficulty"] = _apply_git_challenge_opening_guard(
        resolved_topics,
        difficulty=state["current_difficulty"],
        course_id=req.course_id,
        source_text=resolved_source_text,
        mode=requested_mode,
    )
    state["session_topics"] = resolved_topics

    await _save_state(state)

    if diagnostic_needed:
        return {
            "diagnostic_needed": True,
            "diagnostic_items": items_needing_diagnostic,
            "diagnostic_questions_per_item": max(
                (item["diagnostic_target_questions"] for item in items_needing_diagnostic),
                default=0,
            ),
            "all_content_ids": req.content_ids,
            "question_count": req.question_count,
            "resolved_source_text": resolved_source_text,
            "topics": resolved_topics,
            "selected_mode": requested_mode,
            "session_origin": requested_session_origin,
            "effective_mode": effective_mode,
            "current_difficulty": state["current_difficulty"],
        }

    # No diagnostic needed -> create session immediately
    session_id = await _create_session_history(
        student_id=req.student_id,
        course_id=req.course_id,
        session_topics=resolved_topics,
        mastery_before={t: state["topic_mastery"].get(t, 0.5) for t in resolved_topics},
        start_difficulty=state["current_difficulty"],
        target_questions=req.question_count,
        selected_content_ids=req.content_ids,
        selected_content_titles=resolved_content_titles,
        selected_mode=requested_mode,
        session_origin=requested_session_origin,
    )

    state["session_count"] = state.get("session_count", 0) + 1
    await _save_state(state)


    return {
        "diagnostic_needed": False,
        "session_id": session_id,
        "topics": resolved_topics,
        "resolved_source_text": resolved_source_text,
        "current_difficulty": state["current_difficulty"],
        "topic_mastery": state["topic_mastery"],
        "irt_active": state["irt_active"],
        "cache_filling": False,
        "selected_mode": requested_mode,
        "session_origin": requested_session_origin,
        "effective_mode": effective_mode,
    }


async def _generate_diagnostic_question_with_fallback(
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
        question = await _bank_question(
            student_id=req.student_id,
            course_id=req.course_id,
            topic=plan["topic"],
            difficulty=plan["difficulty"],
            source_text=req.source_text,
            clean_only=True,
        )
        if question is None:
            lecture_text = await question_bank.lecture_text_for(req.course_id, plan["topic"], req.source_text)
            question = await _generate_diagnostic_question_with_fallback(
                topic=plan["topic"],
                difficulty=plan["difficulty"],
                source_text=lecture_text,
                course_id=req.course_id,
            )
            await question_bank.add(question, course_id=req.course_id, lecture_text=lecture_text)
        await question_bank.mark_seen(question, student_id=req.student_id, course_id=req.course_id)
        return question

    question = await _question_or_wait(_question_work(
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

    state = await _get_state(req.student_id, req.course_id, req.topics)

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

    await _save_state(state)

    status = state["diagnostic_status_by_content"][content_key]

    return {
        "success": True,
        "content_id": req.content_id,
        "content_key": content_key,
        "lecture_baseline": status["mastery"],
        "lecture_label": _mastery_label(status["mastery"]),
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


@router.post("/session/finalize")
async def session_finalize(req: SessionFinalizeRequest):
    """
    Called after ALL diagnostics for a session are complete.

    This is the only place that:
      - creates the student_session_history document
      - increments session_count
      - fires background cache fill
      - returns the first real quiz question
    """
    db = get_db()

    requested_mode = (
        req.mode
        if req.mode in {"auto", "normal_practice", "weakness_review", "challenge"}
        else "normal_practice"
    )
    requested_session_origin = _normalize_session_origin(req.session_origin)

    # Re-resolve selected content by real _id
    resolved_topics: list[str] = []
    resolved_source_text: str = ""
    resolved_items: list[dict] = []
    resolved_content_titles: list[str] = []

    for content_id in req.content_ids:
        try:
            oid = ObjectId(content_id)
        except Exception:
            continue

        item = await db.course_content.find_one({
            "_id": oid,
            "course_id": req.course_id,
            "active": True,
        })
        if not item:
            continue

        resolved_topics.extend(item.get("topics", []))
        resolved_source_text += "\n\n" + item.get("source_text", "")
        resolved_content_titles.append(item.get("title", ""))

        resolved_items.append({
            "content_id": str(item["_id"]),
            "source_version": _get_content_source_version(item),
        })

    # Deduplicate topics while preserving order
    seen = set()
    deduped_topics = []
    for topic in resolved_topics:
        if topic not in seen:
            seen.add(topic)
            deduped_topics.append(topic)
    resolved_topics = deduped_topics
    resolved_content_titles = _dedupe_keep_order(resolved_content_titles)

    if not resolved_topics:
        raise HTTPException(status_code=404, detail="No active content found.")

    scoped_topics = list(resolved_topics)
    resolved_topics, applied_focus_topics, focused_topic = _apply_focus_topics(resolved_topics, req.focus_topics)
    if applied_focus_topics:
        logger.info(
            "[SESSION] Focus topics applied topics=%s mode=%s",
            applied_focus_topics,
            requested_mode,
        )
    elif req.focus_topics:
        logger.info(
            "[SESSION] Focus topic unavailable requested=%s mode=%s",
            req.focus_topics,
            requested_mode,
        )

    state = await _get_state(req.student_id, req.course_id, resolved_topics)

    if "topic_mastery_source" not in state:
        state["topic_mastery_source"] = {}

    for topic in resolved_topics:
        if topic not in state["topic_mastery"]:
            state["topic_mastery"][topic] = 0.5
        if topic not in state["topic_mastery_source"]:
            state["topic_mastery_source"][topic] = "default_prior"

    for topic in scoped_topics:
        if topic not in state["topic_mastery"]:
            state["topic_mastery"][topic] = 0.5
        if topic not in state["topic_mastery_source"]:
            state["topic_mastery_source"][topic] = "default_prior"

    if requested_mode == "challenge":
        challenge_readiness = _build_challenge_readiness(
            topic_mastery=state.get("topic_mastery", {}),
            scoped_topics=scoped_topics,
        )
        if not challenge_readiness["ready"]:
            await _save_state(state)
            logger.info(
                "[CHALLENGE] Blocked finalize course=%s topics=%s avg=%.3f proficient=%s/%s",
                req.course_id,
                len(scoped_topics),
                challenge_readiness["avg_mastery"],
                challenge_readiness["proficient_topic_count"],
                challenge_readiness["required_proficient_topics"],
            )
            return _challenge_not_ready_response(challenge_readiness)

    # Enforce that every selected content item is diagnosed at its current version
    for item in resolved_items:
        content_key = make_content_key(item["content_id"], item["source_version"])
        if not is_content_diagnosed(state, content_key):
            raise HTTPException(
                status_code=422,
                detail="Diagnostic incomplete for one or more selected lectures."
            )

    # Pick mode-aware starting topic + difficulty
    scoped_mastery = {
        topic: state["topic_mastery"].get(topic, 0.5)
        for topic in resolved_topics
    }

    start_topic, effective_mode = select_next_topic(
        scoped_mastery,
        mode=requested_mode,
        recent_answers=state.get("recent_answers", []),
        total_answers=state.get("total_answers", 0),
    )

    resolved_topics = [start_topic] + [t for t in resolved_topics if t != start_topic]

    state["session_topics"] = resolved_topics
    state["current_session_mode"] = requested_mode
    _clear_recovery_state(state)
    _set_session_followup_state(
        state=state,
        mode=requested_mode,
        focus_topics=applied_focus_topics,
        focused_topic=focused_topic,
        session_origin=requested_session_origin,
    )
    state["current_difficulty"] = select_session_start_difficulty(
        state.get("topic_mastery", {}),
        resolved_topics,
        mode=requested_mode,
    )
    resolved_topics, state["current_difficulty"] = _apply_git_challenge_opening_guard(
        resolved_topics,
        difficulty=state["current_difficulty"],
        course_id=req.course_id,
        source_text=resolved_source_text,
        mode=requested_mode,
    )
    state["session_topics"] = resolved_topics

    mastery_before = {
        t: state["topic_mastery"].get(t, 0.5)
        for t in resolved_topics
    }

    session_id = await _create_session_history(
        student_id=req.student_id,
        course_id=req.course_id,
        session_topics=resolved_topics,
        mastery_before=mastery_before,
        start_difficulty=state["current_difficulty"],
        target_questions=req.question_count,
        selected_content_ids=req.content_ids,
        selected_content_titles=resolved_content_titles,
        selected_mode=requested_mode,
        session_origin=requested_session_origin,
    )

    state["session_count"] = state.get("session_count", 0) + 1
    await _save_state(state)


    return {
        "success": True,
        "session_id": session_id,
        "topics": resolved_topics,
        "resolved_source_text": resolved_source_text,
        "current_difficulty": state["current_difficulty"],
        "topic_mastery": state["topic_mastery"],
        "irt_active": state["irt_active"],
        "selected_mode": requested_mode,
        "session_origin": requested_session_origin,
        "effective_mode": effective_mode,
    }

@router.post("/support/recovery/start")
async def support_recovery_start(req: RecoveryStartRequest):
    if not req.session_id:
        raise HTTPException(status_code=400, detail="Recovery step requires an active session.")

    state = await _get_state(req.student_id, req.course_id, [req.topic])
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
            "recovery_reason_label": _recovery_reason_label(offer.get("trigger_reason")),
        }

    if offer.get("status") != "offered":
        raise HTTPException(status_code=409, detail="Recovery step is not available for this question.")

    try:
        example_question, source = await _select_worked_example_question(
            state=state,
            course_id=req.course_id,
            topic=req.topic,
            difficulty=int(offer.get("difficulty", req.difficulty)),
            source_text=req.source_text,
        )

        support = await generate_worked_example_support(
            topic=req.topic,
            question=str(example_question.get("question") or "").strip(),
            options=example_question.get("options", {}) or {},
            correct_answer=str(example_question.get("correct_answer") or "").strip(),
            explanation=str(example_question.get("explanation") or "").strip(),
        )
    except Exception:
        if "example_question" in locals():
            support = _build_worked_example_fallback(example_question)
            source = locals().get("source", "generated")
        else:
            raise HTTPException(status_code=503, detail="Could not prepare the worked example just now.")

    worked_example_primer = _build_worked_example_payload(example_question, support, source)
    offer["status"] = "primer_shown"
    offer["worked_example_primer"] = worked_example_primer
    offer["primer_shown_at"] = datetime.now(timezone.utc).isoformat()
    state["pending_recovery_offer"] = offer
    await _save_state(state)
    await _update_recovery_offer_question_log(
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
        "recovery_reason_label": _recovery_reason_label(offer.get("trigger_reason")),
    }


@router.post("/support/recovery/decline")
async def support_recovery_decline(req: RecoveryDeclineRequest):
    state = await _get_state(req.student_id, req.course_id, [req.topic])
    offer = state.get("pending_recovery_offer") or {}
    if offer.get("session_id") == req.session_id and offer.get("topic") == req.topic:
        if offer.get("status") == "primer_shown":
            await _update_recovery_offer_question_log(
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
        _clear_recovery_state(state)
        await _save_state(state)
        logger.info("[RECOVERY] Declined session=%s topic=%s", req.session_id, req.topic)

    return {"success": True}


@router.post("/support/recovery/practice")
async def support_recovery_practice(req: RecoveryStartRequest):
    if not req.session_id:
        raise HTTPException(status_code=400, detail="Recovery practice requires an active session.")

    state = await _get_state(req.student_id, req.course_id, [req.topic])
    offer = state.get("pending_recovery_offer") or {}
    if (
        offer.get("session_id") != req.session_id
        or offer.get("topic") != req.topic
        or offer.get("status") != "primer_shown"
    ):
        raise HTTPException(status_code=409, detail="Recovery practice is not available for this question.")

    try:
        question, generated_difficulty = await _generate_recovery_practice_question(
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

    await _update_recovery_offer_question_log(
        session_id=req.session_id,
        question_logged_at=offer.get("question_logged_at"),
        patch={
            "worked_example_primer_shown": True,
            "worked_example_primer_source": ((offer.get("worked_example_primer") or {}).get("source")),
            "worked_example_primer_choice": "practice_one_yourself",
        },
    )
    _activate_recovery_step(
        state,
        session_id=req.session_id,
        topic=req.topic,
        trigger_reason=offer.get("trigger_reason", RECOVERY_REASON_THOUGHTFUL),
        recovery_difficulty=generated_difficulty,
        recovery_question_id=str(question.get("question", ""))[:80],
    )
    await _save_state(state)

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
        "recovery_reason_label": _recovery_reason_label(offer.get("trigger_reason")),
    }


@router.post("/support/recovery/submit")
async def support_recovery_submit(req: RecoverySubmitRequest):
    if not req.session_id:
        raise HTTPException(status_code=400, detail="Recovery answer requires an active session.")

    recovery_topic = str(req.recovery_for_topic or req.topic).strip()
    state = await _get_state(req.student_id, req.course_id, [recovery_topic or req.topic])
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
        "time_context": _normalize_recovery_time_context(req.time_context) or "unknown",
        "confidence": normalized_confidence,
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "support_features_shown": [],
        "is_recovery_step": True,
        "recovery_for_topic": recovery_topic,
        "recovery_trigger_reason": active_recovery.get("trigger_reason"),
        "recovery_outcome": "recovered" if is_correct else "still_needs_review",
        "counts_toward_session_score": False,
    }
    question_entry["concept_focus"] = _question_concept_focus(question_entry)
    question_entry["question_family"] = _question_family(question_entry, course_id=req.course_id)
    await _append_question_log(
        session_id=req.session_id,
        question_entry=question_entry,
        is_correct=is_correct,
        time_spent_ms=req.time_spent_ms,
        question_difficulty=req.difficulty,
        end_difficulty=state.get("current_difficulty", req.difficulty),
        counts_toward_session=False,
    )

    _clear_recovery_state(state)
    await _save_state(state)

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
    candidate_ids = _dedupe_keep_order(([content_id] if content_id else []) + selected_content_ids)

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
        question, _ = await _bank_or_new_question(
            state={"student_id": req.student_id},
            course_id=req.course_id,
            topic=req.topic,
            difficulty=req.difficulty,
            source_text=req.source_text,
        )
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e))
    return await _with_topic_level(question, req.student_id, req.course_id)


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
    current_assessment_version = _get_content_source_version(existing_doc)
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
        "item": _serialize_content_item(doc, include_source_text=True)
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
        "items": [_serialize_content_item(doc) for doc in docs]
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

@router.get("/sessions/{student_id}/{course_id}")
async def get_session_history(
    student_id: str,
    course_id: str,
    limit: int = 5,
    include_questions: bool = False,
):
    """Return completed sessions for dashboard preview or full history view."""
    db = get_db()

    limit = max(1, min(limit, 100))

    cursor = db.student_session_history.find(
        {
            "student_id": student_id,
            "course_id": course_id,
            "ended_at": {"$ne": None},
        }
    ).sort("started_at", -1)

    docs = await cursor.to_list(limit)

    sessions = [
        _serialize_session(doc, include_questions=include_questions)
        for doc in docs
    ]
    return {"sessions": sessions}


@router.get("/session/{student_id}/{course_id}/{session_id}")
async def get_session_detail(
    student_id: str,
    course_id: str,
    session_id: str,
):
    db = get_db()
    doc = await db.student_session_history.find_one(
        {
            "student_id": student_id,
            "course_id": course_id,
            "session_id": session_id,
            "ended_at": {"$ne": None},
        }
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found.")

    return {"success": True, "session": _serialize_session(doc, include_questions=True)}


@router.get("/session-resumable/{student_id}/{course_id}")
async def get_resumable_session(student_id: str, course_id: str):
    doc, scope = await _find_latest_resumable_session(student_id, course_id)
    if not doc or not scope:
        return {"success": True, "session": None}

    return {
        "success": True,
        "session": _serialize_resumable_session(doc, scope.get("titles", [])),
    }


@router.post("/session/retire")
async def retire_session(req: SessionRetireRequest):
    db = get_db()
    doc = await db.student_session_history.find_one({
        "session_id": req.session_id,
        "student_id": req.student_id,
        "course_id": req.course_id,
    })
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found.")

    if _is_resumable_session_doc(doc):
        await db.student_session_history.update_one(
            {"session_id": req.session_id},
            {
                "$set": {
                    "abandoned_at": datetime.now(timezone.utc).isoformat(),
                    "abandoned_reason": "superseded_new_session",
                }
            }
        )

    return {"success": True}


@router.post("/session/resume")
async def resume_session(req: SessionResumeRequest):
    db = get_db()
    doc = await db.student_session_history.find_one({
        "session_id": req.session_id,
        "student_id": req.student_id,
        "course_id": req.course_id,
    })
    if not _is_resumable_session_doc(doc):
        raise HTTPException(status_code=404, detail="Resumable session not found.")

    expected_content_ids = _dedupe_keep_order([
        str(content_id).strip()
        for content_id in (doc.get("selected_content_ids") or [])
        if str(content_id).strip()
    ])
    scope = await _resolve_content_scope(req.course_id, doc.get("selected_content_ids") or [])
    if (
        not scope.get("content_ids")
        or not scope.get("topics")
        or not scope.get("source_text")
        or len(scope.get("content_ids") or []) != len(expected_content_ids)
    ):
        raise HTTPException(status_code=409, detail="Session can no longer be resumed.")

    session_topics = _dedupe_keep_order([
        str(topic).strip()
        for topic in (doc.get("session_topics") or [])
        if str(topic).strip() and str(topic).strip() in scope["topics"]
    ]) or scope["topics"]

    state = await _get_state(req.student_id, req.course_id, session_topics)

    if "topic_mastery_source" not in state:
        state["topic_mastery_source"] = {}

    for topic in session_topics:
        if topic not in state["topic_mastery"]:
            state["topic_mastery"][topic] = 0.5
        if topic not in state["topic_mastery_source"]:
            state["topic_mastery_source"][topic] = "default_prior"

    selected_mode = str(doc.get("selected_mode") or "normal_practice").strip().lower() or "normal_practice"
    session_origin = _normalize_session_origin(doc.get("session_origin"))
    focused_topic = session_topics[0] if _is_focused_followup_session(selected_mode, session_topics, session_origin) else None

    state["session_topics"] = session_topics
    state["current_session_mode"] = selected_mode
    _clear_recovery_state(state)
    _set_session_followup_state(
        state=state,
        mode=selected_mode,
        focus_topics=session_topics if _is_followup_origin(session_origin) else None,
        focused_topic=focused_topic,
        session_origin=session_origin,
    )

    current_difficulty = int(doc.get("end_difficulty", doc.get("start_difficulty", state.get("current_difficulty", 3))) or 3)
    current_difficulty = max(1, min(5, current_difficulty))
    state["current_difficulty"] = current_difficulty

    scoped_mastery = {
        topic: state["topic_mastery"].get(topic, 0.5)
        for topic in session_topics
    }
    next_topic, effective_mode = select_next_topic(
        scoped_mastery,
        mode=selected_mode,
        recent_answers=state.get("recent_answers", []),
        total_answers=state.get("total_answers", 0),
    )

    await _save_state(state)

    question = await generate(GenerateRequest(
        student_id=req.student_id,
        course_id=req.course_id,
        topic=next_topic,
        difficulty=current_difficulty,
        source_text=scope["source_text"],
        mode=selected_mode,
        session_origin=session_origin,
        content_ids=scope["content_ids"],
        session_id=req.session_id,
    ))
    if question.get("still_preparing"):
        return question

    return {
        "success": True,
        "session_id": req.session_id,
        "question": question,
        "questions_seen": int(doc.get("questions_answered", 0) or 0),
        "session_score": int(doc.get("correct_answers", 0) or 0),
        "max_questions": int(doc.get("target_questions", 0) or 0),
        "current_difficulty": current_difficulty,
        "next_topic": next_topic,
        "topics": session_topics,
        "resolved_source_text": scope["source_text"],
        "selected_mode": selected_mode,
        "effective_mode": effective_mode,
        "session_origin": session_origin,
        "selected_content_ids": scope["content_ids"],
    }


@router.get("/mistake-journal/{student_id}/{course_id}")
async def get_mistake_journal(student_id: str, course_id: str):
    groups = await _build_mistake_journal(student_id, course_id)
    return {
        "success": True,
        "course_id": course_id,
        "groups": _serialize_mistake_journal_summary(groups),
    }


@router.get("/mistake-journal/review/{student_id}/{course_id}")
async def get_mistake_journal_review(
    student_id: str,
    course_id: str,
    lecture_key: str,
    topic: str,
):
    groups = await _build_mistake_journal(student_id, course_id)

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
