"""Names the idea behind a question about Git."""
from app.ai.text import count_text_phrase_matches


def question_family_from_git_workflow(text: str) -> str | None:
    if count_text_phrase_matches(
        text,
        [
            "distributed version control",
            "full repository",
            "local history",
            "full copy of history",
            "full local copy",
            "local repository",
            "local copy",
            "offline",
            "work offline",
            "later sync",
            "later synchronize",
            "each developer has a full repository",
        ],
    ) >= 2:
        return "distributed_vcs"
    if count_text_phrase_matches(text, ["push rejected", "remote is ahead", "rejected because", "pull before pushing"]) >= 2:
        return "remote_ahead_push_rejected"
    if count_text_phrase_matches(text, ["merge conflict", "overlapping edits", "resolve", "conflict resolution", "same lines"]) >= 2:
        return "merge_conflict_resolution"
    if count_text_phrase_matches(text, ["two parent", "two previous commits", "merged histories", "points to both", "points to c3 and c4"]) >= 1:
        return "merge_commit_graph"
    if count_text_phrase_matches(text, ["continuous delivery", "continuous deployment"]) >= 2:
        return "delivery_vs_deployment"
    if count_text_phrase_matches(text, ["continuous integration", "after commit", "after pushing", "build", "test", "commit triggers"]) >= 2:
        return "ci_build_per_commit"
    if count_text_phrase_matches(
        text,
        [
            "commit message",
            "meaningful",
            "descriptive",
            "clear summary",
            "good message",
            "specific",
            "vague",
            "what changed",
            "why",
            "history",
            "review",
        ],
    ) >= 2:
        return "commit_message_quality"
    if count_text_phrase_matches(text, ["local repository", "remote repository", "local repo", "remote repo", "working copy", "shared repository"]) >= 2:
        return "local_vs_remote_repo"
    if count_text_phrase_matches(text, ["isolated", "feature branch", "without affecting", "experimental change", "radical changes"]) >= 2:
        return "branch_isolation"
    if count_text_phrase_matches(text, ["branch", "trunk", "mainline", "main branch"]) >= 2:
        return "branch_vs_trunk"
    if count_text_phrase_matches(text, ["committed locally", "local commit", "teammates still", "still do not see", "push"]) >= 2:
        return "commit_vs_push"
    if count_text_phrase_matches(text, ["already has a local", "already has the repository", "teammate", "pushed", "remote is ahead", "pull", "latest changes"]) >= 2:
        return "pull_remote_updates"
    if count_text_phrase_matches(text, ["join the team", "first time", "first day", "local copy", "clone"]) >= 2:
        return "clone_first_checkout"
    if count_text_phrase_matches(text, ["sequence", "order", "what happens next", "next step", "workflow"]) >= 2:
        return "workflow_sequence"
    return None


def concept_focus_from_git_workflow(text: str) -> str | None:
    if count_text_phrase_matches(text, ["full local copy", "full repository", "repository copy", "local copy", "local repository"]) >= 1:
        return "full_local_copy"
    if count_text_phrase_matches(text, ["local history", "full copy of history", "repository history"]) >= 1:
        return "local_history"
    if count_text_phrase_matches(text, ["offline work", "offline", "work offline", "without constant remote access"]) >= 1:
        return "offline_work"
    if count_text_phrase_matches(
        text,
        [
            "distributed version control",
            "full repository",
            "local history",
            "full copy of history",
            "full local copy",
            "local repository",
            "local copy",
            "offline",
            "work offline",
            "later sync",
            "later synchronize",
            "each developer has a full repository",
        ],
    ) >= 2:
        return "distributed_vcs"
    if count_text_phrase_matches(text, ["continuous delivery", "continuous deployment"]) >= 2:
        return "delivery_vs_deployment"
    if count_text_phrase_matches(text, ["continuous integration", "after commit", "after pushing", "build", "test", "commit triggers"]) >= 2:
        return "ci_build_per_commit"
    if count_text_phrase_matches(text, ["commit message", "meaningful", "descriptive", "clear summary", "good message"]) >= 2:
        return "commit_message_quality"
    if count_text_phrase_matches(text, ["merge conflict", "overlapping edits", "resolve", "conflict resolution", "same lines"]) >= 2:
        return "merge_conflict_resolution"
    if count_text_phrase_matches(text, ["two parent", "two previous commits", "merged histories", "points to both", "points to c3 and c4"]) >= 1:
        return "merge_commit_graph"
    if count_text_phrase_matches(text, ["local repository", "remote repository", "local repo", "remote repo", "working copy", "shared repository"]) >= 2:
        return "local_vs_remote_repo"
    if count_text_phrase_matches(text, ["isolated", "feature branch", "without affecting", "experimental change", "radical changes"]) >= 2:
        return "branch_isolation"
    if count_text_phrase_matches(text, ["branch", "trunk", "mainline", "main branch"]) >= 2:
        return "branch_vs_trunk"
    if count_text_phrase_matches(text, ["committed locally", "local commit", "teammates still", "still do not see", "push"]) >= 2:
        return "commit_vs_push"
    if count_text_phrase_matches(text, ["already has a local", "already has the repository", "teammate", "pushed", "remote is ahead", "pull", "latest changes"]) >= 2:
        return "pull_remote_updates"
    if count_text_phrase_matches(text, ["join the team", "first time", "first day", "local copy", "clone"]) >= 2:
        return "clone_first_checkout"
    return None
