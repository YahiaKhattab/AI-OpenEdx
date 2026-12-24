"""How questions for CSEN603 should sound."""
from app.ai.text import text_contains_any, topic_contains_any
from app.courses.csen603.course import git_topic_bucket, is_csen603_course, is_csen603_git_workflow_scope


def topic_is_design_or_pattern_family(topic: str) -> bool:
    return topic_contains_any(
        topic,
        [
            "pattern", "solid", "design", "refactor", "principle",
            "abstraction", "information hiding", "coupling", "cohesion",
            "oop", "object oriented",
        ],
    )


def _git_workflow_topic_hint(topic: str, source_text: str | None = None) -> str:
    topic_bucket = git_topic_bucket(topic)
    combined = " ".join([str(topic or ""), str(source_text or "")]).lower()

    if topic_bucket == "branching_and_merging":
        return (
            "Prefer short exam-style branching questions about branch isolation, branch versus trunk or "
            "mainline, merge-commit graph interpretation, or one simple lecture-grounded merge-conflict "
            "case. Keep stems short, avoid rich project dressing, and avoid advanced workaround narratives "
            "such as cherry-pick, revert, rename-file handling, or silent post-merge bug stories."
        )

    if topic_bucket == "merge_conflicts":
        return (
            "Prefer merge-conflict questions that stay on conflict-aware workflow: remote ahead, "
            "sync first, overlapping edits, conflict after pull or merge, resolve conflicting files "
            "locally, then continue the normal commit and push flow. Do NOT imply that push itself "
            "directly creates a merge conflict or that remote history is overwritten automatically."
        )

    if topic_bucket == "commit_quality":
        return (
            "Prefer commit-message-quality questions that stay on one short message-quality scenario or one "
            "pair of commit messages. Focus on clarity, specificity, what changed, why it changed, and "
            "usefulness to teammates, reviewers, and project history. Do NOT drift into push or pull "
            "workflow, merge-conflict handling, branch isolation, low-level repair commands, or GitHub review tooling."
        )

    if topic_bucket == "distributed_vcs":
        return (
            "Prefer distributed-version-control reasoning about each developer having a full local copy or "
            "local repository, local history, offline work, and later synchronization with a remote. Do NOT "
            "drift into merge-conflict handling, branch isolation, CI or CD, or routine pull-before-push basics."
        )

    if topic_bucket == "ci_cd_fundamentals":
        return (
            "Prefer CI/CD questions about commit-triggered build and test behavior, self-testing builds, "
            "keeping the build fast, every commit building on the integration machine, and continuous "
            "delivery versus continuous deployment. Do NOT drift into branch isolation, clone or pull basics, "
            "merge-conflict handling, or generic remote-ahead workflow."
        )

    if text_contains_any(combined, ["clone", "local working copy", "local repository", "remote repository", "pull", "push"]):
        return (
            "Prefer short workflow scenarios that distinguish clone, pull, commit, and push "
            "based on whether the developer already has a local repository and whether teammates "
            "need to see the change remotely."
        )

    if text_contains_any(combined, ["merge conflict", "merge", "remote is ahead", "overlapping edits"]):
        return (
            "Prefer two-developer scenarios about remote-ahead push rejection, merge, and "
            "merge-conflict resolution grounded in repository history."
        )

    if text_contains_any(combined, ["branch", "trunk", "mainline", "main branch"]):
        return (
            "Prefer isolated feature-work versus shared baseline scenarios that distinguish "
            "branching from trunk or mainline work."
        )

    if text_contains_any(combined, ["commit", "commit message", "push"]):
        return (
            "Prefer local-versus-shared visibility and commit-message-quality scenarios rather "
            "than command trivia."
        )

    if text_contains_any(combined, ["continuous integration", "continuous delivery", "continuous deployment", "ci", "cd"]):
        return (
            "Prefer repository-triggered build, test, release, and delivery-versus-deployment "
            "discrimination without tool syntax or web-UI details."
        )

    if text_contains_any(combined, ["distributed version control", "configuration management", "repository history"]):
        return (
            "Prefer conceptual workflow discrimination grounded in collaboration, version history, "
            "and local-versus-remote repository behavior."
        )

    return (
        "Prefer short team workflow scenarios about local versus remote state, collaboration, "
        "branching, merging, and CI/CD consequences."
    )


def _git_workflow_difficulty_hint(topic: str, difficulty: int, generation_profile: str) -> str:
    topic_bucket = git_topic_bucket(topic)
    if generation_profile == "diagnostic":
        return (
            "Diagnostic tone: keep it clean and answerable. Prefer modest workflow discrimination "
            "such as clone versus pull, commit versus push, or local versus remote."
        )

    if difficulty <= 2:
        return (
            "Difficulty 1-2: prefer clean command or concept discrimination such as clone versus pull, "
            "commit versus push, branch versus trunk, or local versus remote."
        )
    if difficulty == 3:
        return "Difficulty 3: prefer short two-developer workflow scenarios."
    if topic_bucket == "branching_and_merging":
        return (
            "Difficulty 4-5: keep the branching question short and exam-style. Prefer branch isolation, "
            "branch versus trunk or mainline, merge-graph interpretation, or one simple merge-conflict case."
        )
    if topic_bucket == "distributed_vcs":
        return (
            "Difficulty 4-5: keep the DVC question conceptual and focused on full local copy, local history, "
            "offline work, and later synchronization, not on generic remote-update workflow."
        )
    if topic_bucket == "commit_quality":
        return (
            "Difficulty 4-5: keep the Commit Quality question short and tightly anchored to commit-message "
            "specificity, what changed, why it changed, and usefulness to review or history."
        )
    return (
        "Difficulty 4-5: prefer merge or conflict reasoning, commit-visibility traps, CI/CD discrimination, "
        "or multi-step workflow reasoning that remains lecture-grounded."
    )


def _git_topic_micro_profile(topic: str) -> str:
    topic_bucket = git_topic_bucket(topic)
    if topic_bucket == "branching_and_merging":
        return (
            "Git subtopic micro-profile: Branching and Merging\n"
            "- Focus on branch isolation, branch versus trunk or mainline, merge-commit graph meaning, and only simple lecture-grounded merge-conflict reasoning.\n"
            "- Keep hard stems to one or two short sentences when possible.\n"
            "- Do NOT use elaborate project deadlines, competing team constraints, critical shared config stories, cherry-pick or revert narratives, rename-file workarounds, or rich post-merge bug stories."
        )
    if topic_bucket == "merge_conflicts":
        return (
            "Git subtopic micro-profile: Merge Conflicts\n"
            "- Focus on remote ahead, overlapping edits, conflict after pull or merge, local conflict resolution, and then continuing the normal commit or push flow.\n"
            "- Do NOT imply that push itself creates the conflict, that remote history is overwritten automatically, or that the conflict resolves itself."
        )
    if topic_bucket == "commit_quality":
        return (
            "Git subtopic micro-profile: Commit Quality\n"
            "- HARD TEMPLATE: use only a short commit-message-quality shape.\n"
            "- Allowed shapes: compare a vague versus specific commit message, ask what a good commit message should communicate, or ask how vague messages hurt review, history, or maintenance.\n"
            "- Focus on clear, specific, useful commit messages that describe what changed and why, and that help teammates, reviewers, and future history-reading.\n"
            "- Keep the stem short, prefer one short scenario or one pair of messages, and avoid project-heavy workflow stories.\n"
            "- Do NOT make push or pull workflow, merge conflicts, branch isolation, CI/CD, pull requests, GitHub review tooling, or low-level repair commands the main concept."
        )
    if topic_bucket == "distributed_vcs":
        return (
            "Git subtopic micro-profile: Distributed Version Control\n"
            "- Focus on each developer having a full local repository and history, offline work, and later synchronization with a remote.\n"
            "- Prefer concept focus such as distributed VCS, full local copy, local history, and offline work.\n"
            "- Do NOT make merge-conflict resolution, branch isolation, CI or CD, or ordinary local-update workflow the main concept."
        )
    if topic_bucket == "ci_cd_fundamentals":
        return (
            "Git subtopic micro-profile: CI and CD Fundamentals\n"
            "- Focus on commit-triggered build and test behavior, self-testing builds, keeping the build fast, every commit building on the integration machine, and delivery versus deployment.\n"
            "- Do NOT turn the question into branch isolation, clone or pull basics, merge-conflict handling, or remote-ahead workflow."
        )
    return ""


def _build_git_workflow_style_block(
    course_id: str | None,
    topic: str,
    difficulty: int,
    generation_profile: str,
    source_text: str | None,
) -> str:
    if not is_csen603_git_workflow_scope(course_id, topic, source_text):
        return ""

    topic_bucket = git_topic_bucket(topic)
    topic_hint = _git_workflow_topic_hint(topic, source_text)
    difficulty_hint = _git_workflow_difficulty_hint(topic, difficulty, generation_profile)
    micro_profile = _git_topic_micro_profile(topic)
    extra_guardrail = ""
    if topic_bucket == "commit_quality":
        extra_guardrail = (
            "\n- Commit Quality hard template: choose only one of these shapes: "
            "(1) compare a vague versus specific commit message, "
            "(2) ask what a good commit message should communicate about what changed and why, or "
            "(3) ask how a vague message hurts review, history, or maintenance."
            "\n- For Commit Quality, keep the stem short, prefer one short scenario or one pair of messages, "
            "avoid project-heavy nouns unless they are harmless example text, and do NOT make push, pull, "
            "merge, branches, pull requests, CI/CD, or repair commands the main concept."
        )
    elif topic_bucket == "branching_and_merging":
        extra_guardrail = (
            "\n- For Branching and Merging, keep hard stems to one or two sentences when possible."
            "\n- Prefer branch isolation, branch versus trunk or mainline, merge-commit graph meaning, "
            "or one simple merge-conflict case."
        )
    elif topic_bucket == "distributed_vcs":
        extra_guardrail = (
            "\n- For Distributed Version Control, keep the question centered on full local copy, local history, "
            "offline work, and later synchronization with a remote."
        )
    return f"""

CSEN603 Git workflow lecture profile:
- Stay strictly within Git or GitHub workflow and software-engineering collaboration scope grounded in the provided lecture text.
- Do NOT ask about GitHub web UI or product trivia such as pull-request pages, issues, stars, forks pages, Actions YAML syntax, repo settings, README details, or interface details.
- Prefer short exam-style MCQs about clone versus pull, commit versus push, local working copy versus remote repository, branch versus trunk or mainline, merge and merge conflicts, distributed version control, commit-message quality, CI after commit, and continuous delivery versus continuous deployment.
- Prefer coverage across distinct Git workflow families such as clone-first checkout, pull remote updates, commit versus push visibility, branch isolation, branch versus trunk, remote-ahead push rejection, merge conflict resolution, merge-commit graph interpretation, commit-message quality, CI per commit, delivery versus deployment, and workflow-sequence reasoning.
- Prefer mini team scenarios with named developers when that stays grounded in the lecture text.
- Vary stem shapes across questions. Use forms such as what went wrong, what should happen next, which workflow mistake occurred, which sequence is correct, what does the commit graph imply, which action best isolates risky work, or which practice helps the team most.
- Vary actor templates. Sometimes use named developers, but also use a teammate, a maintainer, a new developer, a contributor, the local branch, or the remote repository. Do NOT overuse Alice or Bob style pairs.
- Prefer one clearly best answer rather than multiple broadly correct workflow statements.
- Git workflow topic hint: {topic_hint}
- Git workflow micro-profile:
{micro_profile or "- No special Git subtopic micro-profile beyond the current lecture scope."}
- Git workflow difficulty guidance: {difficulty_hint}
- Topic-specific generation guardrail:{extra_guardrail or " None beyond the current Git lecture scope."}
- For hard and very hard Git questions, avoid collapsing into repeated basic clone-versus-pull discrimination. Prefer remote-ahead push rejection, merge/conflict reasoning, commit-versus-push visibility traps, merge-graph interpretation, CI/CD discrimination, or workflow-sequence reasoning when the lecture text supports them.
- Keep the answer inferable from the lecture text only.
""".rstrip()


def _csen603_style_hint(topic: str, difficulty: int, generation_profile: str) -> str:
    topic_text = str(topic or "").strip().lower()
    style_map = [
        (
            [
                "requirement", "use case", "stakeholder", "user story",
                "verifiab", "include", "extend", "nfr", "fr",
            ],
            (
                "Prefer short stakeholder, functional-vs-non-functional classification, "
                "verifiability check, include-vs-extend, user-story quality, dependency, "
                "or ambiguity scenarios. Avoid pure textbook-definition stems when a "
                "classification or issue-identification scenario is possible."
            ),
        ),
        (
            [
                "architecture", "rest", "soa", "service", "api",
                "stateless", "stateful", "redundan", "failure", "boundary",
            ],
            (
                "Prefer architecture matching, tradeoff, redundancy, single-point-of-failure, "
                "service-boundary, stateless-vs-stateful, or best-fit architecture choice "
                "scenarios. Avoid generic definition stems when a short constraint-based "
                "situation can be used."
            ),
        ),
        (
            [
                "ui", "ux", "usability", "heuristic", "accessib",
                "cta", "feedback", "interaction", "interface",
            ],
            (
                "Prefer violated-principle, redesign, visible call-to-action, visible state "
                "or feedback, error-handling, accessibility, recognition-vs-recall, or "
                "memory-load scenarios. Avoid generic 'what is usability engineering' style "
                "stems unless difficulty is very low."
            ),
        ),
        (
            [
                "pattern", "solid", "design", "refactor", "extensib",
                "single responsibility", "open closed", "liskov",
                "interface segregation", "dependency inversion",
            ],
            (
                "Prefer pattern identification from a short situation, role assignment, "
                "extension or refactoring, SOLID-violation identification, or best-design-choice "
                "scenarios. Avoid simple definition recall when a small design situation can be used."
            ),
        ),
        (
            [
                "diagram", "uml", "model", "multiplicity", "relation",
                "abstraction", "class diagram", "sequence diagram",
                "activity diagram", "state diagram",
            ],
            (
                "Prefer correction, wrong relation or multiplicity, abstraction mismatch, "
                "or extensibility or modeling-improvement scenarios. Avoid purely naming "
                "diagram types unless difficulty is very low."
            ),
        ),
        (
            [
                "testing", "test", "verification", "validation", "coverage",
                "integration", "stub", "driver",
            ],
            (
                "Prefer test-type classification, driver-vs-stub, integration strategy choice, "
                "boundary or partition reasoning, coverage reasoning, or applied testing scenarios. "
                "Avoid generic definition stems unless difficulty is very low."
            ),
        ),
        (
            [
                "agile", "scrum", "sprint", "velocity", "burndown",
                "kano", "moscow", "backlog", "ceremony",
            ],
            (
                "Prefer role identification, sprint planning or allocation, prioritization, "
                "ceremony interpretation, burndown, backlog, or story-point scenarios. "
                "Avoid pure manifesto-style definition questions unless difficulty is very low."
            ),
        ),
        (
            [
                "maintenance", "git", "ci", "cd", "smell",
                "version control", "continuous integration", "continuous delivery",
            ],
            (
                "Prefer workflow or collaboration situations, smell identification, "
                "refactoring or maintenance-type classification, version-control interpretation, "
                "or CI/CD interpretation scenarios. Avoid overly tool-specific trivia not grounded "
                "in the lecture text."
            ),
        ),
    ]

    for keywords, hint in style_map:
        if topic_contains_any(topic_text, keywords):
            return hint

    return (
        "Prefer a short realistic software-engineering scenario, classification, best-choice, "
        "or issue-identification stem over a pure definition only when the lecture text supports it."
    )


def _csen603_difficulty_style_hint(difficulty: int, generation_profile: str) -> str:
    if generation_profile == "diagnostic":
        return (
            "Diagnostic tone: keep the question clean, answerable, and modestly applied. "
            "Prefer short classification or simple applied identification over a generic definition "
            "when the topic allows it, but avoid tricky or heavy multi-step reasoning."
        )

    if difficulty <= 1:
        return (
            "Difficulty 1: keep it very answerable. Prefer concrete applied classification over raw "
            "definition when possible, but do NOT make it reasoning-heavy."
        )
    if difficulty == 2:
        return (
            "Difficulty 2: prefer a simple short scenario or direct applied identification. "
            "Avoid pure textbook-definition stems if a cleaner applied stem exists."
        )
    if difficulty == 3:
        return (
            "Difficulty 3: make the scenario style clearly visible. Prefer short applied situations, "
            "classification, best choice, or redesign selection."
        )
    if difficulty == 4:
        return (
            "Difficulty 4: prefer applied reasoning, best answer among plausible options, tradeoff, "
            "correction, or interpretation."
        )
    return (
        "Difficulty 5: prefer nuanced but still lecture-grounded scenarios with plausible alternatives, "
        "without adding unsupported external details."
    )


def _csen603_stem_guardrail_hint(difficulty: int, generation_profile: str) -> str:
    if generation_profile == "diagnostic":
        return (
            "Still avoid generic stems like 'What is the primary goal of...' when a short applied or "
            "classification form is cleanly possible."
        )
    if difficulty <= 2:
        return (
            "Avoid generic stems like 'What is the primary goal of...' or 'Which principle should be prioritized?' "
            "when a cleaner applied classification or identification form is available, but keep low difficulty simple."
        )
    return (
        "Strongly discourage generic stems like 'What is the primary goal of...', "
        "'Which principle should be prioritized?', or 'What is likely to happen if...' unless the lecture "
        "topic truly only supports that style."
    )


def build_course_style_block(
    course_id: str | None,
    topic: str,
    difficulty: int,
    generation_profile: str,
    source_text: str | None = None,
) -> str:
    blocks: list[str] = []

    if is_csen603_course(course_id):
        style_hint = _csen603_style_hint(topic, difficulty, generation_profile)
        difficulty_hint = _csen603_difficulty_style_hint(difficulty, generation_profile)
        stem_guardrail_hint = _csen603_stem_guardrail_hint(difficulty, generation_profile)
        blocks.append(f"""

CSEN603 exam-style framing:
- Prefer scenario-based MCQs over pure definitions when the lecture text supports it.
- Prefer short applied scenarios, classification, issue-identification, best-method or best-pattern or best-test or best-design-choice, redesign, correction, or improvement questions whenever the lecture text supports them.
- Use realistic but minimal software engineering situations grounded in the provided lecture text, such as a small team situation, short UI behavior, short architecture or design constraint, short testing or integration situation, short sprint or planning scenario, or short maintenance or version-control situation.
- Favor issue identification, concept classification, choosing the best method, pattern, or testing approach, design repair or improvement, interpreting a short concrete situation, and justifying the best answer among plausible alternatives.
- Topic-family style hint: {style_hint}
- Difficulty-sensitive guidance: {difficulty_hint}
- Stem preference guardrail: {stem_guardrail_hint}
- You may frame the question as a realistic software engineering scenario.
- However, the correct answer must still be clearly inferable from the provided lecture text.
- Do NOT rely on external assignment text, exam text, tool, platform, company, or workflow details not supported by the source.
- Do NOT invent GitHub-specific, Jira-specific, CI/CD platform-specific, or deployment-specific behavior unless the lecture text clearly supports that level of detail.
- Keep the scenario minimal. If an applied framing would become unsupported or overly complex, choose the safest grounded applied form available.
- If the lecture text does not support a realistic scenario cleanly, prefer a grounded conceptual or applied question instead.
""".rstrip())

    git_workflow_block = _build_git_workflow_style_block(
        course_id=course_id,
        topic=topic,
        difficulty=difficulty,
        generation_profile=generation_profile,
        source_text=source_text,
    )
    if git_workflow_block:
        blocks.append(git_workflow_block)

    return "\n\n".join(blocks)
