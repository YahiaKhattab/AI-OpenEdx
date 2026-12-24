"""Recognises the course CSEN603 (Software Engineering) and its Git lectures."""
import re

from app.ai.text import count_text_phrase_matches, normalized_text, text_contains_any


def _normalize_course_signal(course_id: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(course_id or "").strip().lower())


def is_csen603_course(course_id: str | None) -> bool:
    return "csen603" in _normalize_course_signal(course_id)


def is_csen603_git_workflow_scope(
    course_id: str | None,
    topic: str,
    source_text: str | None,
) -> bool:
    if not is_csen603_course(course_id):
        return False

    combined = " ".join([
        str(topic or ""),
        str(source_text or ""),
    ]).lower()

    repository_markers = [
        "git", "github", "version control", "repository", "repo",
        "distributed version control",
    ]
    workflow_markers = [
        "clone", "pull", "push", "commit", "branch", "merge",
        "merge conflict", "working copy", "remote repository",
        "continuous integration", "continuous delivery", "continuous deployment",
        "mainline", "trunk", "commit message",
    ]

    return text_contains_any(combined, repository_markers) and count_text_phrase_matches(combined, workflow_markers) >= 2


def git_topic_bucket(topic: str) -> str | None:
    text = normalized_text(topic)
    if not text:
        return None

    if text_contains_any(text, ["local vs remote", "local remote", "remote repository", "working copy"]):
        return "local_vs_remote"
    if text_contains_any(text, ["merge conflict", "merge conflicts"]):
        return "merge_conflicts"
    if text_contains_any(text, ["branching and merging", "branching", "merging", "branch", "mainline", "trunk"]):
        return "branching_and_merging"
    if text_contains_any(text, ["commit quality", "commit message", "commit messages"]):
        return "commit_quality"
    if text_contains_any(text, ["distributed version control", "version control"]):
        return "distributed_vcs"
    if text_contains_any(text, ["ci and cd", "continuous integration", "continuous delivery", "continuous deployment", "ci/cd"]):
        return "ci_cd_fundamentals"
    if text_contains_any(text, ["git workflow basics", "git workflow", "git basics"]):
        return "git_workflow_basics"
    return None
