"""Does a hard question use numbers or terms that the lecture does not have?"""
import logging
import re

from app.ai.text import (
    GENERIC_QUESTION_TERMS,
    expand_term_variants,
    question_text_blob,
    significant_terms,
    topic_terms,
)
from app.courses.csen603.git_rules import (
    git_branching_stem_is_overelaborate,
    git_out_of_source_calibration_bucket,
    git_out_of_source_semantic_drift_terms,
    git_safe_vocabulary_terms,
)

logger = logging.getLogger(__name__)
DOMAIN_GENERAL_ALLOWED_TERMS = {
    "application", "applications", "behavior", "behaviors", "case", "cases",
    "client", "clients", "communication", "communications", "connection",
    "connections", "context", "contexts", "data", "delay", "delays", "flow",
    "flows", "latency", "media", "message", "messages", "network", "networks",
    "ordered", "ordering", "packet", "packets", "performance", "receiver",
    "receivers", "reliability", "reliable", "sender", "senders", "sequence",
    "service", "services", "stream", "streams", "streaming", "timing",
    "traffic", "transport", "transmission", "video",
}
GENERIC_REASONING_TERMS = {
    "approach", "approaches", "between", "characteristic", "characteristics",
    "comparing", "considering", "dependency", "dependencies", "despite",
    "primary", "relationship", "relationships", "tradeoff", "tradeoffs",
}
DIAGNOSTIC_GENERIC_REASONING_TERMS = GENERIC_REASONING_TERMS | {
    "applied", "benefit", "benefits", "commitment", "commitments",
    "completed", "consideration", "considerations", "describe",
    "describes", "flexible",
}


def _extract_numeric_tokens(text: str) -> set[str]:
    matches = re.findall(
        r"\b\d+(?:\.\d+)?(?:\s?(?:%|percent|ms|millisecond(?:s)?|second(?:s)?|sec|minute(?:s)?|hour(?:s)?|kbps|mbps|gbps|hz|khz|mhz|ghz|fps|bytes?|packets?))?\b",
        (text or "").lower(),
    )
    return {re.sub(r"\s+", "", match.strip()) for match in matches if match.strip()}


def _source_terms(source_text: str) -> set[str]:
    return significant_terms(source_text)


def _allowed_domain_terms_for_question(topic: str, source_text: str) -> set[str]:
    base_terms = _source_terms(source_text) | set(topic_terms(topic))
    return (
        expand_term_variants(base_terms)
        | DOMAIN_GENERAL_ALLOWED_TERMS
        | GENERIC_QUESTION_TERMS
    )


def _unsupported_specifics_breakdown(
    q: dict,
    source_text: str,
    *,
    generic_terms: set[str] | None = None,
    course_id: str | None = None,
) -> dict:
    generic_terms = generic_terms or GENERIC_REASONING_TERMS
    allowed_terms = _allowed_domain_terms_for_question(str(q.get("topic", "")), source_text)
    allowed_terms |= git_safe_vocabulary_terms(
        q,
        source_text,
        course_id=course_id,
    )
    stem_terms = significant_terms(str(q.get("question", "")))
    stem_unsupported = stem_terms - allowed_terms
    stem_filtered_generic = stem_unsupported & generic_terms
    counted_stem_terms = stem_unsupported - generic_terms

    option_unsupported_terms = []
    option_filtered_generic_terms = []
    options_with_any_unsupported = 0
    option_specific_count = 0

    for option_text in (q.get("options", {}) or {}).values():
        unsupported = significant_terms(str(option_text)) - allowed_terms
        filtered_generic = unsupported & generic_terms
        counted_terms = unsupported - generic_terms
        option_unsupported_terms.append(counted_terms)
        option_filtered_generic_terms.append(filtered_generic)
        if counted_terms:
            options_with_any_unsupported += 1
        if len(counted_terms) >= 2:
            option_specific_count += 1

    distinct_terms = set(counted_stem_terms)
    for terms in option_unsupported_terms:
        distinct_terms.update(terms)

    filtered_generic_terms = set(stem_filtered_generic)
    for terms in option_filtered_generic_terms:
        filtered_generic_terms.update(terms)

    total_mentions = len(counted_stem_terms) + sum(len(terms) for terms in option_unsupported_terms)

    return {
        "stem_terms": counted_stem_terms,
        "option_terms": option_unsupported_terms,
        "distinct_terms": distinct_terms,
        "options_with_any_unsupported": options_with_any_unsupported,
        "option_specific_count": option_specific_count,
        "total_mentions": total_mentions,
        "filtered_generic_terms": filtered_generic_terms,
    }


def introduces_unsupported_numeric_detail(q: dict, source_text: str) -> bool:
    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4 or not source_text:
        return False

    question_numbers = _extract_numeric_tokens(question_text_blob(q))
    if not question_numbers:
        return False

    source_numbers = _extract_numeric_tokens(source_text)
    return any(token not in source_numbers for token in question_numbers)


def introduces_too_many_out_of_source_specifics(
    q: dict,
    source_text: str,
    *,
    validation_profile: str = "default",
    course_id: str | None = None,
) -> bool:
    try:
        difficulty = int(q.get("difficulty", 3))
    except Exception:
        difficulty = 3

    if difficulty < 4 or not source_text:
        return False

    generic_terms = (
        DIAGNOSTIC_GENERIC_REASONING_TERMS
        if validation_profile == "diagnostic"
        else GENERIC_REASONING_TERMS
    )
    breakdown = _unsupported_specifics_breakdown(
        q,
        source_text,
        generic_terms=generic_terms,
        course_id=course_id,
    )
    stem_term_count = len(breakdown["stem_terms"])
    distinct_count = len(breakdown["distinct_terms"])
    option_specific_count = breakdown["option_specific_count"]
    options_with_any_unsupported = breakdown["options_with_any_unsupported"]
    total_mentions = breakdown["total_mentions"]
    calibration_bucket = git_out_of_source_calibration_bucket(q, source_text, course_id)
    semantic_drift_terms = (
        breakdown["distinct_terms"] & git_out_of_source_semantic_drift_terms(calibration_bucket)
        if calibration_bucket
        else set()
    )

    default_should_reject = (
        distinct_count >= 8
        and option_specific_count >= 2
        and (stem_term_count >= 2 or total_mentions >= 10)
    ) or (
        distinct_count >= 10
        and options_with_any_unsupported >= 3
        and total_mentions >= 12
    )

    if validation_profile == "diagnostic":
        should_reject = (
            distinct_count >= 9
            and option_specific_count >= 2
            and (stem_term_count >= 3 or total_mentions >= 11)
        ) or (
            distinct_count >= 11
            and options_with_any_unsupported >= 3
            and total_mentions >= 13
        )
        if default_should_reject and not should_reject:
            logger.info(
                "[DIAG] Diagnostic-specific leniency applied validator=%s topic=%s",
                "too_many_out_of_source_specifics",
                q.get("topic"),
            )
    else:
        should_reject = default_should_reject

    if calibration_bucket == "branching_and_merging":
        calibrated_should_reject = (
            len(semantic_drift_terms) >= 2
            and distinct_count >= 8
            and (stem_term_count >= 2 or total_mentions >= 10)
        ) or (
            git_branching_stem_is_overelaborate(str(q.get("question", "")))
            and distinct_count >= 8
            and len(semantic_drift_terms) >= 1
        ) or (
            distinct_count >= 12
            and options_with_any_unsupported >= 3
            and total_mentions >= 14
        )
        if default_should_reject and not calibrated_should_reject:
            logger.info(
                "[LLM] Git branching out-of-source leniency topic=%s semantic_drift=%s",
                q.get("topic"),
                sorted(semantic_drift_terms)[:5],
            )
        should_reject = calibrated_should_reject
    elif calibration_bucket == "distributed_vcs":
        calibrated_should_reject = (
            len(semantic_drift_terms) >= 2
            and distinct_count >= 7
            and (stem_term_count >= 2 or total_mentions >= 9)
        ) or (
            distinct_count >= 12
            and option_specific_count >= 2
            and total_mentions >= 14
        )
        if default_should_reject and not calibrated_should_reject:
            logger.info(
                "[LLM] Git DVC out-of-source leniency topic=%s semantic_drift=%s",
                q.get("topic"),
                sorted(semantic_drift_terms)[:5],
            )
        should_reject = calibrated_should_reject
    elif calibration_bucket == "commit_quality":
        calibrated_should_reject = (
            len(semantic_drift_terms) >= 1
            and distinct_count >= 7
            and (stem_term_count >= 2 or total_mentions >= 9)
        ) or (
            distinct_count >= 11
            and option_specific_count >= 2
            and total_mentions >= 13
        )
        if default_should_reject and not calibrated_should_reject:
            logger.info(
                "[LLM] Git commit-quality out-of-source leniency topic=%s semantic_drift=%s",
                q.get("topic"),
                sorted(semantic_drift_terms)[:5],
            )
        should_reject = calibrated_should_reject

    if should_reject:
        logger.info(
            "[LLM] Out-of-source specifics topic=%s filtered_generic=%s counted_terms=%s semantic_drift=%s option_count=%s",
            q.get("topic"),
            sorted(breakdown["filtered_generic_terms"])[:5],
            sorted(breakdown["distinct_terms"])[:5],
            sorted(semantic_drift_terms)[:5],
            option_specific_count,
        )

    return should_reject
