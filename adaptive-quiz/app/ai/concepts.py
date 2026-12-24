"""Names the idea a question is about, so that a session does not repeat it."""
from app.ai.text import count_text_phrase_matches, normalized_text, text_contains_any
from app.courses.csen603.course import is_csen603_git_workflow_scope
from app.courses.csen603.git_concepts import (
    concept_focus_from_git_workflow,
    question_family_from_git_workflow,
)

NAMED_CONCEPT_ALIASES = {
    "command": ["command pattern"],
    "observer": ["observer pattern"],
    "strategy": ["strategy pattern"],
    "factory_method": ["factory method", "factory pattern", "abstract factory"],
    "decorator": ["decorator pattern"],
    "adapter": ["adapter pattern"],
    "singleton": ["singleton pattern"],
    "dependency_inversion": [
        "dependency inversion principle",
        "dependency inversion",
        "dip",
    ],
    "open_closed": [
        "open closed principle",
        "open-closed principle",
        "ocp",
    ],
    "single_responsibility": [
        "single responsibility principle",
        "single responsibility",
        "srp",
    ],
    "interface_segregation": [
        "interface segregation principle",
        "interface segregation",
        "isp",
    ],
    "liskov_substitution": [
        "liskov substitution principle",
        "liskov substitution",
        "lsp",
    ],
    "abstraction": ["abstraction"],
    "information_hiding": ["information hiding", "encapsulation"],
    "coupling": ["coupling", "low coupling", "tight coupling"],
    "cohesion": ["cohesion", "high cohesion", "low cohesion"],
}
OPTION_ONLY_CONCEPT_ALIASES = {
    "command": ["command"],
    "observer": ["observer"],
    "strategy": ["strategy"],
    "factory_method": ["factory"],
    "decorator": ["decorator"],
    "adapter": ["adapter"],
    "singleton": ["singleton"],
}
DESCRIBED_CONCEPT_HINTS = {
    "command": {
        "threshold": 2,
        "groups": [
            ("request as an object", "request as object", "encapsulate a request"),
            ("remote control", "toolbar button", "menu item"),
            ("invoker", "receiver"),
            ("undo", "redo"),
        ],
    },
    "observer": {
        "threshold": 2,
        "groups": [
            ("notify", "notification"),
            ("observer", "observers", "subscriber", "subscribers", "listener", "listeners"),
            ("subject", "one-to-many", "state changes", "state change"),
        ],
    },
    "strategy": {
        "threshold": 2,
        "groups": [
            ("family of algorithms", "algorithm", "algorithms"),
            ("swap", "switch", "choose"),
            ("runtime", "at runtime", "without changing the client"),
        ],
    },
    "dependency_inversion": {
        "threshold": 2,
        "groups": [
            ("high-level module", "high level module"),
            ("abstraction", "interface"),
            ("concrete implementation", "low-level module", "low level module"),
        ],
    },
    "open_closed": {
        "threshold": 2,
        "groups": [
            ("open for extension", "closed for modification"),
            ("extend", "extension"),
            ("without modifying", "without changing existing"),
        ],
    },
}
CONCEPT_FOCUS_TOKEN_MAP = {
    "command": "command_pattern",
    "observer": "observer_pattern",
    "strategy": "strategy_pattern",
    "factory_method": "factory_method_pattern",
    "decorator": "decorator_pattern",
    "adapter": "adapter_pattern",
    "singleton": "singleton_pattern",
    "dependency_inversion": "dip",
    "open_closed": "ocp",
    "single_responsibility": "srp",
    "interface_segregation": "isp",
    "liskov_substitution": "lsp",
    "abstraction": "abstraction",
    "information_hiding": "information_hiding",
    "coupling": "low_coupling",
    "cohesion": "high_cohesion",
}
CONCEPT_FOCUS_RULES = [
    (
        "adapter_wrapper_stack",
        [
            "linked list",
            "stack",
            "wrapper",
            "without modifying",
        ],
    ),
    (
        "wrapper_vs_modify_existing_class",
        [
            "wrapper",
            "modify the existing class",
            "without modifying",
            "existing class",
        ],
    ),
    (
        "clone_first_checkout",
        [
            "join the team",
            "first time",
            "local copy",
            "clone",
        ],
    ),
    (
        "pull_remote_updates",
        [
            "already has a local",
            "teammate",
            "pushed",
            "pull",
        ],
    ),
    (
        "commit_vs_push",
        [
            "committed locally",
            "teammates still",
            "push",
        ],
    ),
    (
        "local_vs_remote_repo",
        [
            "local repository",
            "remote repository",
        ],
    ),
    (
        "branch_isolation",
        [
            "isolated",
            "feature branch",
            "without affecting",
        ],
    ),
    (
        "branch_vs_trunk",
        [
            "branch",
            "trunk",
            "mainline",
        ],
    ),
    (
        "merge_commit_graph",
        [
            "two parent",
            "two previous commits",
            "merged histories",
        ],
    ),
    (
        "merge_conflict_resolution",
        [
            "merge conflict",
            "overlapping edits",
            "resolve",
        ],
    ),
    (
        "distributed_vcs",
        [
            "distributed version control",
            "full repository",
            "local history",
        ],
    ),
    (
        "commit_message_quality",
        [
            "commit message",
            "descriptive",
            "meaningful",
        ],
    ),
    (
        "ci_build_per_commit",
        [
            "continuous integration",
            "after commit",
            "build",
        ],
    ),
    (
        "delivery_vs_deployment",
        [
            "continuous delivery",
            "continuous deployment",
        ],
    ),
    (
        "early_user_involvement",
        [
            "involve users early",
            "real users early",
            "user feedback early",
        ],
    ),
    (
        "low_fidelity_iterative_design",
        [
            "low fidelity",
            "iterative",
            "paper prototype",
        ],
    ),
    (
        "aggregate_questions_single_dialog",
        [
            "single dialog",
            "single dialogue",
            "aggregate related questions",
            "aggregate many related questions",
            "many related questions into a single dialog",
        ],
    ),
    (
        "reversible_actions_vs_confirmation",
        [
            "reversible action",
            "reversible actions",
            "confirmation dialog",
            "confirmation before",
            "undo instead",
        ],
    ),
    (
        "horizontal_prototype",
        [
            "horizontal prototype",
        ],
    ),
    (
        "vertical_prototype",
        [
            "vertical prototype",
        ],
    ),
    ("t_prototype", ["t prototype", "t-shaped prototype", "t shaped prototype"]),
    ("local_prototype", ["local prototype"]),
    (
        "visible_feedback",
        [
            "visible feedback",
            "feedback after action",
            "acknowledgment after action",
        ],
    ),
    (
        "visible_state",
        [
            "visible system state",
            "visible state",
            "show current state",
        ],
    ),
    (
        "reduce_memory_load",
        [
            "recognition rather than recall",
            "memory load",
            "reduce memory load",
        ],
    ),
    (
        "accessibility_text_labels",
        [
            "text label",
            "icons alone",
            "screen reader",
            "accessible label",
        ],
    ),
    (
        "goal_of_testing",
        [
            "goal of testing",
            "find errors",
            "find defects",
        ],
    ),
    (
        "static_vs_dynamic_verification",
        [
            "dynamic verification",
            "static verification",
        ],
    ),
    ("static_verification", ["static verification"]),
    ("dynamic_verification", ["dynamic verification"]),
    ("inspections", ["inspection", "inspections", "formal review"]),
    ("static_analyzers", ["static analyzer", "static analyzers", "static analysis tool"]),
    (
        "programmer_vs_independent_tester",
        [
            "independent tester",
            "programmer tests",
            "separate tester",
        ],
    ),
    ("equivalence_partitioning", ["equivalence partition", "equivalence class"]),
    (
        "most_likely_to_find_errors",
        [
            "most likely to find",
            "find the most errors",
            "find more defects",
        ],
    ),
    (
        "white_box_code_knowledge",
        [
            "white box",
            "internal structure",
            "source code knowledge",
        ],
    ),
    (
        "test_suite_efficiency",
        [
            "test suite",
            "same coverage",
            "fewer test cases",
        ],
    ),
]


def _concept_rule_matches(text: str, phrases: list[str]) -> bool:
    if not phrases:
        return False

    if len(phrases) == 1:
        return text_contains_any(text, phrases)

    if len(phrases) == 2:
        return all(phrase in text for phrase in phrases)

    return count_text_phrase_matches(text, phrases) >= 2


def _concept_focus_from_ui_ux(text: str) -> str | None:
    if count_text_phrase_matches(text, ["aggregate related questions", "single dialog", "single dialogue", "many related questions"]) >= 2:
        return "aggregate_questions_single_dialog"
    if count_text_phrase_matches(text, ["text label", "icons alone", "screen reader", "accessible label"]) >= 2:
        return "accessibility_text_labels"
    if count_text_phrase_matches(text, ["recognition rather than recall", "memory load", "reduce memory load"]) >= 2:
        return "reduce_memory_load"
    if count_text_phrase_matches(text, ["reversible action", "confirmation dialog", "undo instead", "confirmation before"]) >= 2:
        return "reversible_actions_vs_confirmation"
    if count_text_phrase_matches(text, ["visible system state", "visible state", "show current state", "status visibility"]) >= 2:
        return "visible_state"
    if count_text_phrase_matches(text, ["visible feedback", "feedback after action", "acknowledgment after action"]) >= 2:
        return "visible_feedback"
    if "horizontal prototype" in text:
        return "horizontal_prototype"
    if "vertical prototype" in text:
        return "vertical_prototype"
    if "t prototype" in text or "t-shaped prototype" in text or "t shaped prototype" in text:
        return "t_prototype"
    if "local prototype" in text:
        return "local_prototype"
    if count_text_phrase_matches(text, ["low fidelity", "paper prototype", "iterative", "rough prototype"]) >= 2:
        return "low_fidelity_iterative_design"
    if count_text_phrase_matches(text, ["involve users early", "real users early", "user feedback early", "users early in design"]) >= 2:
        return "early_user_involvement"
    return None


def _concept_focus_from_testing(text: str) -> str | None:
    if count_text_phrase_matches(text, ["static verification", "dynamic verification"]) >= 2:
        return "static_vs_dynamic_verification"
    if count_text_phrase_matches(text, ["test suite", "same coverage", "fewer test cases", "efficiency"]) >= 2:
        return "test_suite_efficiency"
    if count_text_phrase_matches(text, ["white box", "internal structure", "source code knowledge"]) >= 2:
        return "white_box_code_knowledge"
    if count_text_phrase_matches(text, ["most likely to find", "find the most errors", "find more defects"]) >= 2:
        return "most_likely_to_find_errors"
    if count_text_phrase_matches(text, ["equivalence partition", "equivalence class"]) >= 1:
        return "equivalence_partitioning"
    if count_text_phrase_matches(text, ["independent tester", "programmer tests", "separate tester"]) >= 2:
        return "programmer_vs_independent_tester"
    if count_text_phrase_matches(text, ["static analyzer", "static analyzers", "static analysis tool"]) >= 1:
        return "static_analyzers"
    if count_text_phrase_matches(text, ["inspection", "inspections", "formal review"]) >= 1:
        return "inspections"
    if "dynamic verification" in text:
        return "dynamic_verification"
    if "static verification" in text:
        return "static_verification"
    if count_text_phrase_matches(text, ["goal of testing", "find errors", "find defects"]) >= 2:
        return "goal_of_testing"
    return None


def _concept_focus_from_design(text: str) -> str | None:
    if count_text_phrase_matches(text, ["linked list", "stack", "wrapper", "without modifying"]) >= 2:
        return "adapter_wrapper_stack"
    if count_text_phrase_matches(text, ["wrapper", "modify the existing class", "without modifying", "existing class"]) >= 2:
        return "wrapper_vs_modify_existing_class"
    if "adapter pattern" in text or ("adapter" in text and "wrapper" in text):
        return "adapter_pattern"
    if count_text_phrase_matches(text, ["high cohesion", "cohesion"]) >= 1:
        return "high_cohesion"
    if count_text_phrase_matches(text, ["low coupling", "loosely coupled", "reduce dependencies"]) >= 1:
        return "low_coupling"
    return None


def derive_question_family(question: dict, course_id: str | None = None) -> str | None:
    if not isinstance(question, dict):
        return None

    existing = str(question.get("question_family", "")).strip().lower()
    if existing:
        return existing

    text_blob = " ".join([
        str(question.get("topic", "")),
        str(question.get("question", "") or question.get("question_text", "")),
        " ".join(str(v) for v in (question.get("options", {}) or {}).values()),
        str(question.get("explanation", "")),
    ])
    text = normalized_text(text_blob)
    if not text:
        return None

    if is_csen603_git_workflow_scope(course_id, str(question.get("topic", "")), text_blob):
        return question_family_from_git_workflow(text)

    return None


def derive_concept_focus(question: dict) -> str | None:
    if not isinstance(question, dict):
        return None

    existing = str(question.get("concept_focus", "")).strip().lower()
    if existing:
        return existing

    text_blob = " ".join([
        str(question.get("topic", "")),
        str(question.get("question", "") or question.get("question_text", "")),
        " ".join(str(v) for v in (question.get("options", {}) or {}).values()),
        str(question.get("explanation", "")),
    ])
    text = normalized_text(text_blob)
    if not text:
        return None

    for resolver in (
        concept_focus_from_git_workflow,
        _concept_focus_from_ui_ux,
        _concept_focus_from_testing,
        _concept_focus_from_design,
    ):
        concept_focus = resolver(text)
        if concept_focus:
            return concept_focus

    for canonical, aliases in NAMED_CONCEPT_ALIASES.items():
        option_aliases = OPTION_ONLY_CONCEPT_ALIASES.get(canonical, [])
        if any(alias in text for alias in list(aliases) + list(option_aliases)):
            return CONCEPT_FOCUS_TOKEN_MAP.get(canonical, canonical)

    for canonical, config in DESCRIBED_CONCEPT_HINTS.items():
        groups = config.get("groups", [])
        threshold = int(config.get("threshold", 2) or 2)
        score = 0
        for group in groups:
            if any(phrase in text for phrase in group):
                score += 1
        if score >= threshold:
            return CONCEPT_FOCUS_TOKEN_MAP.get(canonical, canonical)

    for token, phrases in CONCEPT_FOCUS_RULES:
        if _concept_rule_matches(text, phrases):
            return token

    if "abstraction" in text:
        return "abstraction"
    if "information hiding" in text or "encapsulation" in text:
        return "information_hiding"

    return None


def ensure_question_concept_focus(question: dict, course_id: str | None = None) -> dict:
    if not isinstance(question, dict):
        return question

    concept_focus = derive_concept_focus(question)
    if concept_focus:
        question["concept_focus"] = concept_focus

    question_family = derive_question_family(question, course_id or question.get("course_id"))
    if question_family:
        question["question_family"] = question_family
    return question
