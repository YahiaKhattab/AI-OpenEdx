"""Rules a new question has to pass before anyone sees it."""
import logging
import re

from app.ai.concepts import DESCRIBED_CONCEPT_HINTS, NAMED_CONCEPT_ALIASES, OPTION_ONLY_CONCEPT_ALIASES
from app.ai.outside_lecture import (
    introduces_too_many_out_of_source_specifics,
    introduces_unsupported_numeric_detail,
)
from app.ai.text import (
    GENERIC_QUESTION_TERMS,
    TOPIC_STOPWORDS,
    normalized_text,
    option_texts,
    significant_terms,
    topic_terms,
)
from app.courses.csen603.git_rules import git_challenge_out_of_source_can_be_soft, git_correctness_reasons

logger = logging.getLogger(__name__)


def validate_question(
    q: dict,
    source_text: str | None = None,
    validation_profile: str = "default",
    course_id: str | None = None,
) -> tuple[bool, list[str]]:
    reasons = []
    required = ["question", "options", "correct_answer", "explanation", "topic", "difficulty"]
    if not all(k in q for k in required):
        reasons.append("missing_required_fields")
        return False, reasons
    if not isinstance(q["options"], dict):
        reasons.append("options_not_dict")
        return False, reasons
    if q["correct_answer"] not in q["options"]:
        reasons.append("correct_answer_not_in_options")
        return False, reasons
    if len(q["options"]) != 4:
        reasons.append("wrong_option_count")
    if len(q["question"].strip()) < 10:
        reasons.append("question_too_short")
    if _question_contains_embedded_options(q["question"]):
        reasons.append("embedded_options")
    if _looks_like_admin_question(q):
        reasons.append("admin_question")
    if _looks_like_misframed_misconception_question(q):
        reasons.append("misframed_misconception")
    reasons.extend(
        _difficulty_mismatch_reasons(
            q,
            source_text,
            validation_profile=validation_profile,
            course_id=course_id,
        )
    )
    return len(reasons) == 0, reasons


def validate_question_core_only(q: dict) -> tuple[bool, list[str]]:
    reasons = []
    required = ["question", "options", "correct_answer", "explanation", "topic", "difficulty"]

    if not all(k in q for k in required):
        reasons.append("missing_required_fields")
        return False, reasons

    if not isinstance(q["options"], dict):
        reasons.append("options_not_dict")
        return False, reasons

    if q["correct_answer"] not in q["options"]:
        reasons.append("correct_answer_not_in_options")

    if len(q["options"]) != 4:
        reasons.append("wrong_option_count")

    if len(str(q["question"]).strip()) < 10:
        reasons.append("question_too_short")

    if _question_contains_embedded_options(str(q.get("question", ""))):
        reasons.append("embedded_options")

    if _looks_like_admin_question(q):
        reasons.append("admin_question")

    if _looks_like_misframed_misconception_question(q):
        reasons.append("misframed_misconception")

    return len(reasons) == 0, reasons


MISCONCEPTION_STEM_MARKERS = [
    "misconception",
    "common misconception",
    "mistaken belief",
    "incorrect belief",
    "wrong assumption",
]


def _looks_like_misframed_misconception_question(q: dict) -> bool:
    question_text = str(q.get("question", "")).lower()
    return any(marker in question_text for marker in MISCONCEPTION_STEM_MARKERS)


def _question_contains_embedded_options(question_text: str) -> bool:
    if not question_text:
        return False

    markers = re.findall(r"(?:^|[\s(\[{])([A-D])[\)\.](?=\s+\S)", question_text)
    return len(markers) >= 2


FORBIDDEN_QUESTION_MARKERS = [
    "office hours",
    "piazza",
    "access code",
    "course grade",
    "final exam",
    "midterm exam",
    "project submission",
    "project deadline",
    "project report",
    "thank you",
]
REASONING_MARKERS = [
    "best explanation",
    "best describes",
    "best answer",
    "most likely",
    "why",
    "how would",
    "what happens if",
    "what would happen if",
    "which outcome",
    "which scenario",
    "tradeoff",
    "compared with",
    "compared to",
    "difference between",
    "distinguish",
    "scenario",
]
PLAIN_RECALL_MARKERS = [
    "what is",
    "which is",
    "which term",
    "which statement defines",
    "what does",
    "which of the following is the definition",
    "what term describes",
]
HIGH_DIFFICULTY_REASONING_MARKERS = [
    "best explanation",
    "best accounts for",
    "most likely",
    "tradeoff",
    "constraint",
    "edge case",
    "in a scenario",
    "in this scenario",
    "suppose",
    "consider",
    "under which",
    "under a",
    "given that",
    "despite",
    "even if",
]
DIRECT_RESTATEMENT_PREFIXES = [
    "what is the primary reason",
    "what is the main reason",
    "what is the primary purpose",
    "why is ",
    "why are ",
    "why does ",
    "why do ",
    "which statement best describes",
    "which statement correctly describes",
    "which statement is true about",
    "what is true about",
]
WEAK_DISTRACTOR_MARKERS = [
    "all of the above",
    "none of the above",
]


def _has_high_difficulty_reasoning_layer(question_text: str) -> bool:
    text = question_text.strip().lower()
    if not text:
        return False

    return any(marker in text for marker in HIGH_DIFFICULTY_REASONING_MARKERS)


def _significant_ngrams(text: str, n: int = 3) -> set[str]:
    tokens = [
        token for token in re.split(r"[^a-z0-9]+", (text or "").lower())
        if len(token) >= 4 and token not in TOPIC_STOPWORDS and token not in GENERIC_QUESTION_TERMS
    ]
    if len(tokens) < n:
        return set()
    return {
        " ".join(tokens[idx:idx + n])
        for idx in range(len(tokens) - n + 1)
    }


def _looks_like_direct_suitability_contrast(question_text: str) -> bool:
    text = question_text.strip().lower()
    if not text:
        return False

    comparison_markers = [
        "more suitable",
        "less suitable",
        "better suited",
        "more appropriate",
        "preferred over",
        "rather than",
        "instead of",
        "over ",
    ]
    premise_markers = [
        "which protocol",
        "which option",
        "why is",
        "what protocol characteristic",
        "when timely delivery",
        "when ordering matters",
    ]

    return (
        any(marker in text for marker in comparison_markers) and
        any(marker in text for marker in premise_markers)
    )


def _looks_like_direct_restatement_question(question_text: str) -> bool:
    text = question_text.strip().lower()
    if not text:
        return False

    if _has_high_difficulty_reasoning_layer(text):
        return False

    if _looks_like_direct_suitability_contrast(text):
        return True

    return any(
        text.startswith(prefix) or prefix in text
        for prefix in DIRECT_RESTATEMENT_PREFIXES
    )


def _high_difficulty_looks_too_direct(q: dict) -> bool:
    question_text = str(q.get("question", "")).strip()
    if not question_text:
        return False

    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4:
        return False

    if not _looks_like_direct_restatement_question(question_text):
        return False

    return True


def _high_difficulty_is_too_close_to_source(q: dict, source_text: str) -> bool:
    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4 or not source_text:
        return False

    question_text = str(q.get("question", "")).strip()
    if not question_text:
        return False

    question_ngrams = _significant_ngrams(question_text, n=3)
    if not question_ngrams:
        return False

    source_ngrams = _significant_ngrams(source_text, n=3)
    overlap = question_ngrams & source_ngrams
    if not overlap:
        return False

    if _has_high_difficulty_reasoning_layer(question_text):
        return False

    if not _looks_like_direct_restatement_question(question_text):
        return False

    if difficulty >= 5:
        return len(overlap) >= 2

    return len(overlap) >= 4


def _high_difficulty_distractors_look_too_weak(q: dict) -> bool:
    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4:
        return False

    options = q.get("options", {}) or {}
    correct_letter = q.get("correct_answer")
    correct_text = str(options.get(correct_letter, "")).strip()
    distractors = [
        str(text).strip()
        for letter, text in options.items()
        if letter != correct_letter and str(text).strip()
    ]

    if len(distractors) != 3 or not correct_text:
        return False

    correct_words = len(correct_text.split())
    correct_len = len(correct_text)
    distractor_lengths = [len(text) for text in distractors]
    short_distractors = sum(
        1 for text in distractors
        if len(text.split()) <= 3 or len(text) < max(12, int(correct_len * 0.45))
    )

    if correct_words >= 7 and short_distractors >= 2:
        return True

    if correct_len >= 30 and sum(distractor_lengths) / len(distractor_lengths) < correct_len * 0.6:
        return True

    anchor_terms = (
        set(topic_terms(str(q.get("topic", ""))))
        | significant_terms(str(q.get("question", "")))
        | significant_terms(correct_text)
    )

    weak_overlap = 0
    for distractor in distractors:
        lowered = distractor.lower()
        if any(marker in lowered for marker in WEAK_DISTRACTOR_MARKERS):
            return True

        overlap = anchor_terms & significant_terms(distractor)
        if not overlap and len(distractor.split()) <= 5:
            weak_overlap += 1

    return weak_overlap >= 2


def _diagnostic_allows_borderline_distractors(q: dict) -> bool:
    options = q.get("options", {}) or {}
    correct_letter = q.get("correct_answer")
    correct_text = str(options.get(correct_letter, "")).strip()
    distractors = [
        str(text).strip()
        for letter, text in options.items()
        if letter != correct_letter and str(text).strip()
    ]

    if len(distractors) != 3 or not correct_text:
        return False

    correct_len = len(correct_text)
    anchor_terms = (
        set(topic_terms(str(q.get("topic", ""))))
        | significant_terms(str(q.get("question", "")))
        | significant_terms(correct_text)
    )
    anchored_distractors = sum(
        1
        for distractor in distractors
        if anchor_terms & significant_terms(distractor)
    )
    short_distractors = sum(
        1
        for distractor in distractors
        if len(distractor.split()) <= 3 or len(distractor) < max(12, int(correct_len * 0.45))
    )

    if anchored_distractors >= 2 and short_distractors <= 2:
        return True

    average_length = sum(len(text) for text in distractors) / len(distractors)
    return anchored_distractors >= 1 and average_length >= correct_len * 0.55


def _looks_like_admin_question(q: dict) -> bool:
    combined = " ".join([
        str(q.get("question", "")),
        str(q.get("explanation", "")),
        " ".join(str(v) for v in q.get("options", {}).values()),
    ]).lower()

    return any(marker in combined for marker in FORBIDDEN_QUESTION_MARKERS)


def _looks_like_plain_recall_question(question_text: str) -> bool:
    text = question_text.strip().lower()
    if not text:
        return False

    if any(marker in text for marker in REASONING_MARKERS):
        return False

    return any(text.startswith(marker) or marker in text for marker in PLAIN_RECALL_MARKERS)


def _looks_like_reasoning_question(question_text: str) -> bool:
    text = question_text.strip().lower()
    if not text:
        return False

    return any(marker in text for marker in REASONING_MARKERS)


def _generic_benefit_stem_markers() -> tuple[str, ...]:
    return (
        "primary benefit",
        "main benefit",
        "key benefit",
        "primary goal",
        "main goal",
        "key characteristic",
        "main characteristic",
        "main purpose",
        "primary purpose",
        "which principle should be prioritized",
        "which principle is most important",
    )


def _broad_positive_option_markers() -> tuple[str, ...]:
    return (
        "flexibility",
        "extensibility",
        "maintainability",
        "reusability",
        "scalability",
        "modularity",
        "testability",
        "usability",
        "reliability",
        "readability",
        "simplicity",
        "consistency",
        "adaptability",
        "decoupling",
        "low coupling",
        "high cohesion",
        "abstraction",
        "information hiding",
        "encapsulation",
        "improve",
        "improves",
        "increase",
        "increases",
        "reduce",
        "reduces",
        "enhance",
        "enhances",
    )


def _slogan_recall_stem_markers() -> tuple[str, ...]:
    return (
        "which principle states",
        "which principle emphasizes",
        "which principle suggests",
        "which principle says",
        "what is the main idea of",
        "what does the principle of",
        "which design principle emphasizes",
        "which principle is described by",
    )


def _stem_asks_for_named_concept_choice(question_text: str) -> bool:
    text = normalized_text(question_text)
    if not text:
        return False

    direct_markers = (
        "which pattern",
        "what pattern",
        "which design pattern",
        "which principle",
        "what principle",
        "which concept",
        "what concept",
        "which term",
        "what term",
        "which approach",
        "which design choice",
        "best identifies",
        "best matches",
        "best fits",
        "is the clearest example of",
    )
    if any(marker in text for marker in direct_markers):
        return True

    return (
        "best describes" in text
        and any(marker in text for marker in ("pattern", "principle", "concept", "design"))
    )


def _stem_implies_named_concept(question_text: str) -> str | None:
    text = normalized_text(question_text)
    matches = []
    for canonical, aliases in NAMED_CONCEPT_ALIASES.items():
        matched_aliases = [alias for alias in aliases if alias in text]
        if matched_aliases:
            matches.append((canonical, max(len(alias) for alias in matched_aliases)))

    if not matches:
        return None

    matches.sort(key=lambda item: item[1], reverse=True)
    return matches[0][0]


def _options_include_named_concept(q: dict, canonical: str) -> bool:
    aliases = list(NAMED_CONCEPT_ALIASES.get(canonical, []))
    aliases.extend(OPTION_ONLY_CONCEPT_ALIASES.get(canonical, []))
    option_blob = normalized_text(" ".join(option_texts(q)))
    return any(alias in option_blob for alias in aliases)


def _stem_implies_described_concept(question_text: str) -> str | None:
    text = normalized_text(question_text)
    best_match = None
    best_score = 0

    for canonical, config in DESCRIBED_CONCEPT_HINTS.items():
        groups = config.get("groups", [])
        threshold = int(config.get("threshold", 2) or 2)
        score = 0
        for group in groups:
            if any(phrase in text for phrase in group):
                score += 1
        if score >= threshold and score > best_score:
            best_match = canonical
            best_score = score

    return best_match


def _high_difficulty_uses_generic_benefit_stem(q: dict) -> bool:
    question_text = normalized_text(str(q.get("question", "")))
    if not question_text:
        return False

    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4:
        return False

    if _has_high_difficulty_reasoning_layer(question_text):
        return False

    return any(marker in question_text for marker in _generic_benefit_stem_markers())


def _is_broad_positive_option(option_text: str) -> bool:
    text = normalized_text(option_text)
    if not text:
        return False

    if any(negation in text for negation in ("not ", "avoid ", "prevent ", "reduce risk", "less ")):
        return False

    if len(text.split()) > 9:
        return False

    return any(marker in text for marker in _broad_positive_option_markers())


def _high_difficulty_has_ambiguous_multi_positive_options(q: dict) -> bool:
    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4:
        return False

    question_text = normalized_text(str(q.get("question", "")))
    if not question_text or not any(marker in question_text for marker in _generic_benefit_stem_markers()):
        return False

    positive_options = [text for text in option_texts(q) if _is_broad_positive_option(text)]
    return len(positive_options) >= 2


def _high_difficulty_is_slogan_recall(q: dict) -> bool:
    question_text = normalized_text(str(q.get("question", "")))
    if not question_text:
        return False

    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4:
        return False

    if _has_high_difficulty_reasoning_layer(question_text):
        return False

    if any(marker in question_text for marker in _slogan_recall_stem_markers()):
        return True

    return (
        _looks_like_plain_recall_question(question_text)
        and any(
            marker in question_text
            for marker in ("principle", "pattern", "benefit", "goal", "characteristic", "purpose")
        )
    )


def _stem_option_mismatch_reason(q: dict) -> str | None:
    question_text = str(q.get("question", ""))
    if not question_text:
        return None

    if not _stem_asks_for_named_concept_choice(question_text):
        return None

    named_concept = _stem_implies_named_concept(question_text)
    if named_concept and not _options_include_named_concept(q, named_concept):
        return "stem_option_mismatch_named_concept"

    described_concept = _stem_implies_described_concept(question_text)
    if described_concept and not _options_include_named_concept(q, described_concept):
        return "stem_option_mismatch_described_concept"

    return None


def _difficulty_mismatch_reasons(
    q: dict,
    source_text: str | None = None,
    *,
    validation_profile: str = "default",
    course_id: str | None = None,
) -> list[str]:
    question_text = str(q.get("question", ""))
    reasons = []

    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    stem_option_mismatch_reason = _stem_option_mismatch_reason(q)
    if stem_option_mismatch_reason:
        reasons.append(stem_option_mismatch_reason)

    if difficulty >= 4 and _looks_like_plain_recall_question(question_text):
        reasons.append("plain_recall_high_difficulty")

    if difficulty >= 4 and _high_difficulty_looks_too_direct(q):
        reasons.append("too_direct_high_difficulty")

    if difficulty >= 4 and _high_difficulty_uses_generic_benefit_stem(q):
        reasons.append("generic_benefit_stem_high_difficulty")

    if difficulty >= 4 and _high_difficulty_has_ambiguous_multi_positive_options(q):
        reasons.append("ambiguous_multi_positive_options_high_difficulty")

    if difficulty >= 4 and _high_difficulty_is_slogan_recall(q):
        reasons.append("slogan_recall_high_difficulty")

    if difficulty >= 4 and _high_difficulty_distractors_look_too_weak(q):
        if validation_profile == "diagnostic" and _diagnostic_allows_borderline_distractors(q):
            logger.info(
                "[DIAG] Diagnostic-specific leniency applied validator=%s topic=%s",
                "weak_distractors_high_difficulty",
                q.get("topic"),
            )
        else:
            reasons.append("weak_distractors_high_difficulty")

    if source_text and difficulty >= 4 and introduces_unsupported_numeric_detail(q, source_text):
        reasons.append("unsupported_numeric_detail")

    if source_text and difficulty >= 4 and introduces_too_many_out_of_source_specifics(
        q,
        source_text,
        validation_profile=validation_profile,
        course_id=course_id,
    ):
        reasons.append("too_many_out_of_source_specifics")

    if source_text and difficulty >= 4 and _high_difficulty_is_too_close_to_source(q, source_text):
        reasons.append("too_close_to_source")

    if difficulty <= 2 and _looks_like_reasoning_question(question_text):
        reasons.append("too_reasoning_heavy_low_difficulty")

    reasons.extend(git_correctness_reasons(q, source_text, course_id))

    if (
        validation_profile == "git_challenge"
        and git_challenge_out_of_source_can_be_soft(q, source_text, reasons)
    ):
        logger.info(
            "[LLM] Git challenge out-of-source downgraded to soft topic=%s selected_chars=%s",
            q.get("topic"),
            len(source_text or ""),
        )

    return reasons
