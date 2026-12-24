"""Choosing topics for challenges about Git, so that a short session does not repeat itself."""
import logging

from app.services.ai_engine import ensure_question_concept_focus, is_csen603_git_workflow_scope
from app.services.common import dedupe_keep_order
from app.services.question_variety import (
    family_of,
    hash_of,
    normalized_concept_focus,
    normalized_question_family,
)

logger = logging.getLogger(__name__)
GIT_OPENING_CHALLENGE_SAFE_BUCKET_ORDER = (
    "local_vs_remote",
    "git_workflow_basics",
    "distributed_vcs",
    "commit_quality",
    "ci_cd_fundamentals",
    "merge_conflicts",
    "branching_and_merging",
)
GIT_CHALLENGE_CONCEPT_REPEAT_TOKEN = "local_vs_remote_repo"
GIT_CHALLENGE_FRAGILE_FALLBACK_BUCKETS = {
    "commit_quality",
    "ci_cd_fundamentals",
    "merge_conflicts",
}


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


def is_git_challenge_scope(course_id: str, source_text: str, mode: str | None) -> bool:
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
    ordered_topics = dedupe_keep_order([str(topic).strip() for topic in topics if str(topic).strip()])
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
    scoped_topics = dedupe_keep_order([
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

    candidate_topics = dedupe_keep_order([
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
        question["question_family"] = family_of(question, course_id="CSEN603") or _git_challenge_topic_family_hint(template_topic)
        if fallback_question is None:
            fallback_question = question
        if hash_of(question) not in excluded_hash_set:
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
        family_key = normalized_question_family(entry.get("question_family"))
        if not family_key:
            family_key = normalized_question_family(family_of(entry))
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
    previous_family = normalized_question_family(previous.get("question_family"))
    if not previous_family:
        previous_family = normalized_question_family(family_of(previous))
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
    scoped_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (session_topics or [])
        if str(topic).strip()
    ])
    requested_topic = str(requested_topic or "").strip()
    if requested_topic and (not scoped_topics or requested_topic in scoped_topics):
        scoped_topics = dedupe_keep_order([requested_topic] + scoped_topics)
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


def git_challenge_fallback_topics(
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


def apply_git_challenge_opening_guard(
    topics: list[str],
    *,
    difficulty: int,
    course_id: str,
    source_text: str,
    mode: str | None,
) -> tuple[list[str], int]:
    ordered_topics = dedupe_keep_order(topics)
    if not is_git_challenge_scope(course_id, source_text, mode):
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
        normalized_concept_focus(value)
        for value in (recent_concepts or [])
        if normalized_concept_focus(value)
    }
    normalized_recent_families = {
        normalized_question_family(value)
        for value in (recent_families or [])
        if normalized_question_family(value)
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
    normalized_topics = dedupe_keep_order([str(topic).strip() for topic in (session_topics or []) if str(topic).strip()])
    for bucket in preferred_buckets:
        for topic in normalized_topics:
            if topic == current_topic:
                continue
            if _git_topic_bucket(topic) == bucket:
                return topic
    return None


def apply_git_challenge_runtime_guard(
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
    if not is_git_challenge_scope(course_id, source_text, mode):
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


def git_challenge_next_question_position(session_doc: dict | None) -> int:
    try:
        answered = int((session_doc or {}).get("questions_answered", 0) or 0)
    except (TypeError, ValueError):
        answered = 0
    return answered + 1
