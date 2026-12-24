"""Small helpers for comparing words and phrases."""
import re

TOPIC_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "based", "by", "for", "from",
    "in", "into", "is", "of", "on", "or", "the", "to", "using", "via",
    "with",
}


def topic_contains_any(topic: str, keywords: list[str]) -> bool:
    normalized_topic = " ".join(str(topic or "").strip().lower().split())
    return any(keyword in normalized_topic for keyword in keywords)


def text_contains_any(text: str, phrases: list[str] | tuple[str, ...]) -> bool:
    normalized = " ".join(str(text or "").strip().lower().split())
    return any(phrase in normalized for phrase in phrases)


def count_text_phrase_matches(text: str, phrases: list[str] | tuple[str, ...]) -> int:
    normalized = " ".join(str(text or "").strip().lower().split())
    return sum(1 for phrase in phrases if phrase in normalized)


GENERIC_QUESTION_TERMS = {
    "about", "against", "among", "because", "beneficial", "best", "better",
    "cause", "causes", "choice", "close", "compared", "comparison", "condition",
    "consequence", "constraint", "correct", "delivery", "describes", "difference",
    "effect", "exact", "explains", "factor", "feature", "following", "given",
    "happens", "important", "likely", "main", "matters", "mechanism", "most",
    "option", "over", "preferred", "priority", "protocol", "question", "reason",
    "result", "scenario", "situation", "specific", "statement", "suitable",
    "suitability", "supports", "system", "timely", "under", "using", "versus",
    "which", "while", "would",
}


def topic_terms(topic: str) -> list[str]:
    normalized = re.sub(r"[^a-z0-9\s/-]", " ", (topic or "").lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    terms = []

    for token in re.split(r"[\s/-]+", normalized):
        if len(token) < 3 or token in TOPIC_STOPWORDS:
            continue
        terms.append(token)
        if token.endswith("s") and len(token) > 4:
            terms.append(token[:-1])

    seen = set()
    deduped = []
    for term in terms:
        if term not in seen:
            seen.add(term)
            deduped.append(term)
    return deduped


def significant_terms(text: str) -> set[str]:
    terms = set()
    normalized = re.sub(r"[^a-z0-9\s-]", " ", (text or "").lower())
    for token in re.split(r"[\s-]+", normalized):
        if len(token) < 4 or token in TOPIC_STOPWORDS:
            continue
        terms.add(token)
        if token.endswith("s") and len(token) > 5:
            terms.add(token[:-1])
    return terms


def expand_term_variants(terms: set[str]) -> set[str]:
    expanded = set()
    for term in terms:
        if not term:
            continue
        expanded.add(term)
        if term.endswith("s") and len(term) > 5:
            expanded.add(term[:-1])
        elif len(term) > 4:
            expanded.add(f"{term}s")
    return expanded


def question_text_blob(q: dict) -> str:
    options = " ".join(str(v) for v in (q.get("options", {}) or {}).values())
    return " ".join([
        str(q.get("question", "")),
        options,
    ]).strip()


def normalized_text(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def option_texts(q: dict) -> list[str]:
    return [
        str(text).strip()
        for text in (q.get("options", {}) or {}).values()
        if str(text).strip()
    ]


def question_sentence_count(text: str) -> int:
    stripped = str(text or "").strip()
    if not stripped:
        return 0
    parts = [part for part in re.split(r"(?<=[.!?])\s+", stripped) if part.strip()]
    return len(parts) or 1
