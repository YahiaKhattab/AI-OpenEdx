"""Rules for questions about Git: is the right answer right, and is the question about its topic?"""
from app.ai.concepts import derive_concept_focus, derive_question_family
from app.ai.text import (
    count_text_phrase_matches,
    normalized_text,
    option_texts,
    question_sentence_count,
    significant_terms,
    text_contains_any,
)
from app.courses.csen603.course import git_topic_bucket, is_csen603_git_workflow_scope

GIT_FRAGILE_TOPIC_BUCKETS = {
    "merge_conflicts",
    "commit_quality",
    "distributed_vcs",
    "ci_cd_fundamentals",
}
GIT_FRAGILE_LAST_RESORT_REASONS = {
    "git_topic_family_misalignment",
    "git_commit_quality_wrong_focus",
    "git_ci_cd_topic_drift",
    "git_merge_conflict_logic_failure",
    "git_merge_conflict_wording_failure",
    "git_local_update_wrong_action",
    "git_visibility_push_vs_pull_confusion",
    "git_dual_correct_operational_options",
}
GIT_CHALLENGE_SOFT_RESERVE_REASONS = {
    "too_many_out_of_source_specifics",
    "weak_distractors_high_difficulty",
    "plain_recall_high_difficulty",
}
GIT_CHALLENGE_FATAL_RESERVE_REASONS = {
    "git_local_update_wrong_action",
    "git_visibility_push_vs_pull_confusion",
    "git_topic_family_misalignment",
    "git_commit_quality_wrong_focus",
    "git_ci_cd_topic_drift",
    "git_merge_conflict_logic_failure",
    "git_merge_conflict_wording_failure",
    "git_dual_correct_operational_options",
    "admin_question",
}


def _git_challenge_has_fatal_reserve_reason(reasons: list[str]) -> bool:
    return any(reason in GIT_CHALLENGE_FATAL_RESERVE_REASONS for reason in reasons)


def git_challenge_soft_only_reserve_reasons(reasons: list[str]) -> bool:
    return bool(reasons) and not _git_challenge_has_fatal_reserve_reason(reasons) and all(
        reason in GIT_CHALLENGE_SOFT_RESERVE_REASONS
        for reason in reasons
    )


def git_challenge_out_of_source_can_be_soft(q: dict, source_text: str | None, reasons: list[str]) -> bool:
    if "too_many_out_of_source_specifics" not in reasons:
        return False
    if _git_challenge_has_fatal_reserve_reason(reasons):
        return False
    if len(source_text or "") > 7000:
        return False

    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    if not topic_bucket:
        return False

    question_blob = _git_text_blob(q)
    forbidden_drift = {
        "admin",
        "jira",
        "project management",
        "ui",
        "backend",
        "database",
    }
    if topic_bucket != "ci_cd_fundamentals":
        forbidden_drift.update({"pipeline", "continuous integration", "continuous delivery", "continuous deployment"})
    if topic_bucket not in {"merge_conflicts", "branching_and_merging"}:
        forbidden_drift.update({"merge conflict", "conflicting changes"})
    if any(term in question_blob for term in forbidden_drift):
        return False

    focus_markers = _git_topic_focus_markers(topic_bucket)
    return not focus_markers or any(marker in question_blob for marker in focus_markers)


def git_blocks_last_resort_accept(
    q: dict,
    reasons: list[str],
    *,
    source_text: str | None = None,
    course_id: str | None = None,
) -> bool:
    if not is_csen603_git_workflow_scope(course_id, str(q.get("topic", "")), source_text):
        return False

    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    question_text = _git_question_text(q)
    question_blob = _git_text_blob(q)

    if topic_bucket == "branching_and_merging":
        if git_branching_stem_is_overelaborate(question_text) or _git_branching_has_advanced_drift(question_blob):
            return True
        if "too_many_out_of_source_specifics" in reasons:
            return _git_family(q, course_id) not in {
                "branch_isolation",
                "branch_vs_trunk",
                "merge_commit_graph",
                "merge_conflict_resolution",
            }

    if topic_bucket == "commit_quality":
        return (
            "git_commit_quality_wrong_focus" in reasons
            or not _git_commit_quality_template_match(question_text, question_blob)
            or _git_family(q, course_id) != "commit_message_quality"
        )

    if topic_bucket == "distributed_vcs":
        return not _git_dvc_reserve_focus_ok(q)

    if not is_fragile_git_topic_bucket(topic_bucket):
        return False

    if any(reason in GIT_FRAGILE_LAST_RESORT_REASONS for reason in reasons):
        return True

    if "too_many_out_of_source_specifics" in reasons and _git_fragile_topic_reserve_drift(q, course_id):
        return True

    return False


def git_out_of_source_calibration_bucket(
    q: dict,
    source_text: str,
    course_id: str | None,
) -> str | None:
    if not is_csen603_git_workflow_scope(course_id, str(q.get("topic", "")), source_text):
        return None
    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    if topic_bucket in {"branching_and_merging", "distributed_vcs", "commit_quality"}:
        return topic_bucket
    return None


def git_out_of_source_semantic_drift_terms(topic_bucket: str | None) -> set[str]:
    drift_phrases: dict[str | None, tuple[str, ...]] = {
        "branching_and_merging": (
            "deadline",
            "critical shared config",
            "competing priorities",
            "team lead",
            "incident",
            "production",
            "staging",
            "database",
            "authentication",
            "ticket",
            "jira",
            "cherry-pick",
            "cherry pick",
            "revert",
            "rename file",
            "workaround",
        ),
        "distributed_vcs": (
            "pull before pushing",
            "push rejected",
            "merge conflict",
            "feature branch",
            "branch isolation",
            "continuous integration",
            "continuous delivery",
            "continuous deployment",
            "pipeline",
            "pull request",
        ),
        "commit_quality": (
            "push",
            "pull",
            "merge conflict",
            "feature branch",
            "continuous integration",
            "continuous delivery",
            "continuous deployment",
            "pipeline",
            "pull request",
            "github",
            "git commit --amend",
            "amend",
            "recommit",
            "rebase",
        ),
    }
    terms: set[str] = set()
    for phrase in drift_phrases.get(topic_bucket, ()):
        terms.update(significant_terms(phrase))
    return terms


def is_fragile_git_topic_bucket(topic_bucket: str | None) -> bool:
    return topic_bucket in GIT_FRAGILE_TOPIC_BUCKETS


def git_safe_vocabulary_terms(
    q: dict,
    source_text: str | None,
    *,
    course_id: str | None = None,
) -> set[str]:
    if not is_csen603_git_workflow_scope(course_id, str(q.get("topic", "")), source_text):
        return set()

    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    safe_phrases: dict[str, tuple[str, ...]] = {
        "branching_and_merging": (
            "branch",
            "feature branch",
            "mainline",
            "trunk",
            "merge",
            "merge commit",
            "conflict",
            "reconcile",
            "integrate",
            "parallel development",
            "local branch",
            "main branch",
        ),
        "merge_conflicts": (
            "conflict",
            "conflicting",
            "resolve",
            "resolved",
            "manual",
            "manually",
            "files",
            "edit",
            "edited",
            "combine",
            "reconcile",
        ),
        "commit_quality": (
            "clear",
            "descriptive",
            "context",
            "message",
            "useful",
            "meaningful",
            "specific",
            "specificity",
            "vague",
            "clarity",
            "review",
            "reviewers",
            "teammates",
            "history",
            "what changed",
            "why it changed",
        ),
        "distributed_vcs": (
            "offline",
            "local copy",
            "local history",
            "full copy",
            "synchronize",
            "synchronization",
            "later sync",
            "work offline",
            "collaboration",
            "local repository",
            "repository history",
            "distributed copy",
            "repository copy",
        ),
        "ci_cd_fundamentals": (
            "build",
            "test",
            "pipeline",
            "integration machine",
            "release-ready",
            "deploy",
            "deployment",
            "delivery",
        ),
    }
    phrases = safe_phrases.get(topic_bucket, ())
    safe_terms: set[str] = set()
    for phrase in phrases:
        safe_terms.update(significant_terms(phrase))
    return safe_terms


def _git_correct_option_text(q: dict) -> str:
    options = q.get("options", {}) or {}
    correct_letter = q.get("correct_answer")
    return normalized_text(str(options.get(correct_letter, "")))


def _git_question_text(q: dict) -> str:
    return normalized_text(str(q.get("question", "")))


def _git_text_blob(q: dict) -> str:
    return normalized_text(
        " ".join(
            [
                str(q.get("topic", "")),
                str(q.get("question", "")),
                " ".join(str(value) for value in (q.get("options", {}) or {}).values()),
                str(q.get("explanation", "")),
            ]
        )
    )


def _git_family(q: dict, course_id: str | None) -> str | None:
    return derive_question_family(q, course_id)


def _text_has_push_visibility_signal(text: str) -> bool:
    return count_text_phrase_matches(
        text,
        [
            "teammate does not see",
            "teammates do not see",
            "visible to teammates",
            "share the change",
            "available to teammates",
            "visible to the team",
        ],
    ) >= 1


def _text_has_local_update_signal(text: str) -> bool:
    return count_text_phrase_matches(
        text,
        [
            "already has a local",
            "already has the repository",
            "latest changes",
            "teammate pushed",
            "update local",
            "update the local repository",
        ],
    ) >= 1


def _git_commit_quality_focus_score(text: str) -> int:
    groups = [
        ["commit message", "message"],
        ["specific", "specificity", "descriptive", "meaningful", "clear", "vague"],
        ["what changed", "scope", "changed"],
        ["why", "reason", "context", "purpose"],
        ["history", "review", "reviewer", "teammate", "maintenance", "future understanding"],
    ]
    return sum(1 for group in groups if text_contains_any(text, group))


def _git_commit_quality_has_workflow_drift(text: str) -> bool:
    return text_contains_any(
        text,
        [
            "push",
            "pull",
            "merge conflict",
            "feature branch",
            "branch isolation",
            "continuous integration",
            "continuous delivery",
            "continuous deployment",
            "pipeline",
            "pull request",
            "github",
            "git commit --amend",
            "amend",
            "recommit",
            "rebase",
            "cherry-pick",
            "cherry pick",
        ],
    )


def _git_commit_quality_template_match(question_text: str, question_blob: str) -> bool:
    if _git_commit_quality_has_workflow_drift(question_blob):
        return False
    if not text_contains_any(question_blob, ["commit message", "message"]):
        return False
    return _git_commit_quality_focus_score(question_blob) >= 2


def _git_branching_has_advanced_drift(text: str) -> bool:
    return text_contains_any(
        text,
        [
            "cherry-pick",
            "cherry pick",
            "revert",
            "rename file",
            "renamed file",
            "workaround",
            "silent bug",
            "critical shared config",
            "team lead",
            "deadline",
            "competing priorities",
        ],
    )


def git_branching_stem_is_overelaborate(question_text: str) -> bool:
    return question_sentence_count(question_text) > 2 or count_text_phrase_matches(
        question_text,
        [
            "while",
            "without",
            "before",
            "after",
            "at the same time",
            "must also",
            "simultaneously",
        ],
    ) >= 3


def _git_dvc_reserve_focus_ok(q: dict) -> bool:
    concept_focus = derive_concept_focus(q) or ""
    return concept_focus in {"distributed_vcs", "full_local_copy", "local_history", "offline_work"}


def git_challenge_safe_blocks_reserve_candidate(q: dict, reasons: list[str], course_id: str | None) -> bool:
    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    question_text = _git_question_text(q)
    question_blob = _git_text_blob(q)
    question_family = _git_family(q, course_id)

    if git_challenge_soft_only_reserve_reasons(reasons):
        return False

    if any(
        reason in reasons
        for reason in (
            "git_ci_cd_topic_drift",
            "git_commit_quality_wrong_focus",
            "git_topic_family_misalignment",
            "git_branching_stem_too_elaborate",
            "git_merge_conflict_logic_failure",
            "git_visibility_push_vs_pull_confusion",
            "git_dual_correct_operational_options",
            "admin_question",
        )
    ):
        return True

    if "too_many_out_of_source_specifics" in reasons and topic_bucket in {
        "distributed_vcs",
        "commit_quality",
        "ci_cd_fundamentals",
        "merge_conflicts",
        "branching_and_merging",
    }:
        return True

    if topic_bucket == "branching_and_merging":
        return git_branching_stem_is_overelaborate(question_text) or _git_branching_has_advanced_drift(question_blob)

    if topic_bucket == "ci_cd_fundamentals":
        if question_family not in {"ci_build_per_commit", "delivery_vs_deployment"}:
            return True
        return any(
            reason in reasons
            for reason in (
                "generic_benefit_stem_high_difficulty",
                "slogan_recall_high_difficulty",
                "plain_recall_high_difficulty",
                "too_direct_high_difficulty",
            )
        )

    if topic_bucket == "commit_quality":
        return (
            question_family != "commit_message_quality"
            or not _git_commit_quality_template_match(question_text, question_blob)
        )

    if topic_bucket == "distributed_vcs":
        return not _git_dvc_reserve_focus_ok(q)

    return False


def _git_topic_focus_markers(topic_bucket: str | None) -> tuple[str, ...]:
    marker_map: dict[str | None, tuple[str, ...]] = {
        "branching_and_merging": (
            "branch",
            "feature branch",
            "trunk",
            "mainline",
            "main branch",
            "merge",
            "merge commit",
            "parallel development",
        ),
        "merge_conflicts": ("merge conflict", "conflicting", "resolve", "reconcile", "overlapping edits"),
        "commit_quality": ("commit message", "descriptive", "specific", "meaningful", "what changed", "why"),
        "distributed_vcs": ("distributed version control", "full local copy", "local history", "full repository", "offline"),
        "ci_cd_fundamentals": ("continuous integration", "continuous delivery", "continuous deployment", "build", "test", "pipeline", "integration machine"),
    }
    return marker_map.get(topic_bucket, ())


def _git_action_family(option_text: str) -> str | None:
    text = normalized_text(option_text)
    if not text:
        return None
    if "clone" in text:
        return "clone"
    if "push" in text:
        return "push"
    if "pull" in text or ("fetch" in text and any(token in text for token in ("merge", "rebase", "synchronize"))):
        return "sync"
    if any(token in text for token in ("feature branch", "separate branch", "create a branch", "branch")):
        return "branch"
    if any(token in text for token in ("resolve", "reconcile", "edit the conflicting", "fix the conflicting", "merge the changes")):
        return "resolve_conflict"
    if any(token in text for token in ("commit message", "descriptive", "specific", "meaningful", "what changed", "why")):
        return "commit_quality"
    if any(token in text for token in ("continuous integration", "continuous delivery", "continuous deployment", "build", "test", "pipeline")):
        return "ci_cd"
    if any(token in text for token in ("full repository", "local history", "full local copy", "offline", "distributed version control")):
        return "distributed_vcs"
    return None


def _git_dual_correct_operational_options(q: dict, course_id: str | None) -> bool:
    question_text = _git_question_text(q)
    question_family = _git_family(q, course_id)
    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    if not question_text or not any(
        marker in question_text
        for marker in ("what should", "best action", "which action", "which command", "what should happen next", "workflow mistake")
    ):
        return False

    accepted_by_family: dict[str | None, set[str]] = {
        "commit_vs_push": {"push"},
        "pull_remote_updates": {"sync"},
        "branch_isolation": {"branch"},
        "remote_ahead_push_rejected": {"sync"},
        "merge_conflict_resolution": {"resolve_conflict"},
        "commit_message_quality": {"commit_quality"},
        "ci_build_per_commit": {"ci_cd"},
        "delivery_vs_deployment": {"ci_cd"},
        "distributed_vcs": {"distributed_vcs"},
    }
    accepted_actions = accepted_by_family.get(question_family)
    if not accepted_actions and topic_bucket == "ci_cd_fundamentals":
        accepted_actions = {"ci_cd"}
    if not accepted_actions and topic_bucket == "commit_quality":
        accepted_actions = {"commit_quality"}
    if not accepted_actions:
        return False

    matching_options = 0
    for option_text in option_texts(q):
        option_action = _git_action_family(option_text)
        if option_action in accepted_actions:
            matching_options += 1
    return matching_options >= 2


def _git_fragile_topic_reserve_drift(q: dict, course_id: str | None) -> bool:
    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    if not is_fragile_git_topic_bucket(topic_bucket):
        return False

    text_blob = _git_text_blob(q)
    focus_markers = _git_topic_focus_markers(topic_bucket)
    if focus_markers and not any(marker in text_blob for marker in focus_markers):
        return True

    if topic_bucket == "ci_cd_fundamentals":
        return _git_family(q, course_id) not in {"ci_build_per_commit", "delivery_vs_deployment", "workflow_sequence"}
    if topic_bucket == "commit_quality":
        return not _git_commit_quality_template_match(_git_question_text(q), text_blob)
    if topic_bucket == "distributed_vcs":
        return not _git_dvc_reserve_focus_ok(q)
    if topic_bucket == "merge_conflicts":
        return _git_family(q, course_id) not in {"merge_conflict_resolution", "remote_ahead_push_rejected", "merge_commit_graph"}
    return False


def _git_topic_family_alignment_reason(q: dict, course_id: str | None) -> str | None:
    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    question_family = _git_family(q, course_id)
    question_text = _git_question_text(q)
    question_blob = _git_text_blob(q)
    if not topic_bucket or not question_family:
        return None

    allowed: dict[str, set[str]] = {
        "local_vs_remote": {
            "clone_first_checkout",
            "pull_remote_updates",
            "commit_vs_push",
            "local_vs_remote_repo",
            "remote_ahead_push_rejected",
            "workflow_sequence",
        },
        "merge_conflicts": {
            "merge_conflict_resolution",
            "remote_ahead_push_rejected",
            "merge_commit_graph",
        },
        "branching_and_merging": {
            "branch_isolation",
            "branch_vs_trunk",
            "merge_commit_graph",
            "merge_conflict_resolution",
        },
        "commit_quality": {
            "commit_message_quality",
        },
        "distributed_vcs": {
            "distributed_vcs",
            "local_vs_remote_repo",
            "clone_first_checkout",
        },
        "git_workflow_basics": {
            "clone_first_checkout",
            "pull_remote_updates",
            "commit_vs_push",
            "local_vs_remote_repo",
            "workflow_sequence",
            "remote_ahead_push_rejected",
            "branch_isolation",
        },
        "ci_cd_fundamentals": {
            "ci_build_per_commit",
            "delivery_vs_deployment",
            "workflow_sequence",
        },
    }
    soft_conditions = {
        ("local_vs_remote", "workflow_sequence"): text_contains_any(
            question_blob,
            [
                "clone",
                "pull",
                "push",
                "commit",
                "local repository",
                "remote repository",
                "new local copy",
                "existing local copy",
                "latest remote changes",
                "already has a local",
            ],
        ),
        ("branching_and_merging", "merge_conflict_resolution"): text_contains_any(
            question_blob,
            ["merge conflict", "conflicting", "resolve", "reconcile"],
        ) and not _git_branching_has_advanced_drift(question_blob) and question_sentence_count(question_text) <= 2,
        ("merge_conflicts", "merge_commit_graph"): text_contains_any(
            question_blob,
            ["two parent", "two previous commits", "merged histories", "merge history", "points to both"],
        ),
        ("distributed_vcs", "workflow_sequence"): text_contains_any(
            question_text,
            ["distributed", "repository", "local copy", "local history", "offline", "full copy"],
        ),
        ("ci_cd_fundamentals", "workflow_sequence"): text_contains_any(
            question_text,
            ["continuous integration", "continuous delivery", "continuous deployment", "build", "test", "pipeline"],
        ),
        ("commit_quality", "commit_message_quality"): _git_commit_quality_template_match(question_text, question_blob),
        ("distributed_vcs", "local_vs_remote_repo"): text_contains_any(
            question_blob,
            ["full local copy", "full repository", "local history", "local repository", "offline", "later sync", "later synchronize"],
        ),
        ("distributed_vcs", "clone_first_checkout"): text_contains_any(
            question_blob,
            ["full local copy", "full repository", "local history", "local repository", "offline", "work offline"],
        ),
    }

    if question_family in allowed.get(topic_bucket, set()):
        if topic_bucket == "branching_and_merging" and question_family == "merge_conflict_resolution":
            return None if soft_conditions[("branching_and_merging", "merge_conflict_resolution")] else "git_topic_family_misalignment"
        if topic_bucket == "merge_conflicts" and question_family == "merge_commit_graph":
            return None if soft_conditions[("merge_conflicts", "merge_commit_graph")] else "git_topic_family_misalignment"
        if topic_bucket == "ci_cd_fundamentals" and question_family == "workflow_sequence":
            return None if soft_conditions[("ci_cd_fundamentals", "workflow_sequence")] else "git_ci_cd_topic_drift"
        if topic_bucket == "commit_quality" and question_family == "commit_message_quality":
            return None if soft_conditions[("commit_quality", "commit_message_quality")] else "git_commit_quality_wrong_focus"
        if topic_bucket == "distributed_vcs" and question_family == "local_vs_remote_repo":
            return None if soft_conditions[("distributed_vcs", "local_vs_remote_repo")] else "git_topic_family_misalignment"
        if topic_bucket == "distributed_vcs" and question_family == "clone_first_checkout":
            return None if soft_conditions[("distributed_vcs", "clone_first_checkout")] else "git_topic_family_misalignment"
        return None

    if (topic_bucket, question_family) in soft_conditions and soft_conditions[(topic_bucket, question_family)]:
        return None

    if topic_bucket == "ci_cd_fundamentals":
        return "git_ci_cd_topic_drift"
    if topic_bucket == "commit_quality":
        return "git_commit_quality_wrong_focus"
    return "git_topic_family_misalignment"


def git_correctness_reasons(q: dict, source_text: str | None, course_id: str | None) -> list[str]:
    if not is_csen603_git_workflow_scope(course_id, str(q.get("topic", "")), source_text):
        return []

    question_text = _git_question_text(q)
    question_blob = _git_text_blob(q)
    correct_text = _git_correct_option_text(q)
    question_family = _git_family(q, course_id)
    topic_bucket = git_topic_bucket(str(q.get("topic", "")))
    concept_focus = derive_concept_focus(q) or ""
    reasons: list[str] = []
    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if (
        question_family == "commit_vs_push"
        or _text_has_push_visibility_signal(question_text)
    ):
        if "push" not in correct_text or any(token in correct_text for token in ("pull", "clone")):
            reasons.append("git_visibility_push_vs_pull_confusion")

    if (
        question_family == "pull_remote_updates"
        or _text_has_local_update_signal(question_text)
    ):
        allows_update = (
            "pull" in correct_text
            or ("fetch" in correct_text and any(token in correct_text for token in ("merge", "rebase", "synchronize")))
        )
        if not allows_update or any(token in correct_text for token in ("clone", "push")):
            reasons.append("git_local_update_wrong_action")

    if question_family == "branch_isolation":
        if not any(token in correct_text for token in ("branch", "feature branch")) or any(token in correct_text for token in ("trunk", "mainline", "main branch", "directly on main")):
            reasons.append("git_branch_isolation_wrong_action")

    if "merge conflict" in question_text or question_family == "merge_conflict_resolution":
        if not any(token in correct_text for token in ("resolve", "reconcile", "edit the conflicting", "fix the conflicting", "merge the changes")):
            reasons.append("git_merge_conflict_logic_failure")
        elif any(token in correct_text for token in ("clone", "start a new branch")):
            reasons.append("git_merge_conflict_logic_failure")
        if any(
            marker in question_blob
            for marker in (
                "push causes a merge conflict",
                "pushing causes a merge conflict",
                "push directly creates a merge conflict",
                "merge conflict at push time",
                "overwritten automatically",
                "lost forever",
                "overwrite the remote history",
            )
        ):
            reasons.append("git_merge_conflict_wording_failure")

    if question_family == "remote_ahead_push_rejected" or text_contains_any(question_text, ["remote is ahead", "push rejected", "another developer pushed first"]):
        if not any(token in correct_text for token in ("pull", "synchronize", "merge", "reconcile", "fetch")) or "push directly" in correct_text:
            reasons.append("git_remote_ahead_sync_failure")

    if topic_bucket == "branching_and_merging":
        if difficulty >= 4 and (
            git_branching_stem_is_overelaborate(question_text)
            or _git_branching_has_advanced_drift(question_blob)
        ):
            reasons.append("git_branching_stem_too_elaborate")

    if topic_bucket == "commit_quality":
        if not _git_commit_quality_template_match(question_text, question_blob):
            reasons.append("git_commit_quality_wrong_focus")
        elif not any(token in correct_text for token in ("specific", "descriptive", "meaningful", "what changed", "why", "context", "history", "review")):
            reasons.append("git_commit_quality_wrong_focus")
        if any(token in correct_text for token in ("recommit", "git commit --amend", "ignore the message")):
            reasons.append("git_commit_quality_wrong_focus")

    if topic_bucket == "ci_cd_fundamentals" and not any(marker in question_blob for marker in _git_topic_focus_markers(topic_bucket)):
        reasons.append("git_ci_cd_topic_drift")

    if topic_bucket == "distributed_vcs" and (
        not any(marker in question_blob for marker in _git_topic_focus_markers(topic_bucket))
        or concept_focus not in {"distributed_vcs", "full_local_copy", "local_history", "offline_work"}
    ):
        reasons.append("git_topic_family_misalignment")

    if topic_bucket == "merge_conflicts" and not any(marker in question_blob for marker in _git_topic_focus_markers(topic_bucket)):
        reasons.append("git_merge_conflict_logic_failure")

    alignment_reason = _git_topic_family_alignment_reason(q, course_id)
    if alignment_reason:
        reasons.append(alignment_reason)

    if _git_dual_correct_operational_options(q, course_id):
        reasons.append("git_dual_correct_operational_options")

    deduped: list[str] = []
    for reason in reasons:
        if reason not in deduped:
            deduped.append(reason)
    return deduped
