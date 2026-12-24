"""Picks the part of a lecture that a question should be about."""
import re

from app.ai.text import topic_terms

MAX_DIRECT_SOURCE_CHARS = 12000
TARGET_CHUNK_SIZE = 1200
MAX_CHUNK_SIZE = 1500
MIN_CONTEXT_CHARS = 8000
MAX_CONTEXT_CHARS = 10000
MAX_TOPIC_CHUNKS = 4
DEFINITION_MARKERS = [
    "is defined as",
    "refers to",
    "means",
    "defined as",
    "is the process",
    "is a process",
    "is the ability",
]
EXPLANATION_MARKERS = [
    "because",
    "therefore",
    "for example",
    "for instance",
    "such as",
]
ADMIN_MARKERS = [
    "communication rules",
    "office hours",
    "piazza",
    "access code",
    "course resources",
    "course grade distribution",
    "final exam",
    "midterm exam",
    "thank you",
    "weekly dilbert",
    "self study",
    "exercise",
    "attendance policy",
    "submission instructions",
    "grading policy",
    "grading weight",
    "exam date",
]
ADMIN_LINE_MARKERS = [
    "office hours",
    "attendance policy",
    "submission instructions",
    "submission deadline",
    "due date",
    "grading weight",
    "grading policy",
    "exam date",
    "instructor email",
    "ta email",
]


def sanitize_source_text_for_questions(source_text: str) -> str:
    """
    Remove administrative and non-learning content before sending text to the LLM.
    """
    if not source_text:
        return ""

    blocks = re.split(r"\n\s*\n", source_text)
    kept = []

    for block in blocks:
        low = block.lower()

        if any(marker in low for marker in ADMIN_MARKERS):
            continue

        # strip emails / urls / obvious instructor roster lines
        lines = []
        for line in block.splitlines():
            stripped = line.strip()
            lowered = stripped.lower()

            if not stripped:
                continue
            if "@" in stripped:
                continue
            if lowered.startswith("http://") or lowered.startswith("https://"):
                continue
            if lowered.startswith("dr."):
                continue
            if any(marker in lowered for marker in ADMIN_LINE_MARKERS):
                continue
            if (
                ("submission" in lowered or "submit" in lowered)
                and any(marker in lowered for marker in ("assignment", "project", "quiz", "exam", "report"))
            ):
                continue
            if (
                any(marker in lowered for marker in ("deadline", "due date", "late penalty", "late submission"))
                and any(marker in lowered for marker in ("assignment", "project", "quiz", "exam", "report", "submission"))
            ):
                continue
            if ("grading" in lowered or "weight" in lowered) and "%" in lowered:
                continue
            if any(marker in lowered for marker in ("grading rubric", "grading breakdown", "attendance is mandatory")):
                continue
            if (
                any(marker in lowered for marker in ("exam", "quiz"))
                and any(marker in lowered for marker in ("scheduled", "opens", "closes", "room", "location"))
            ):
                continue
            if any(marker in lowered for marker in ("contact the instructor", "contact your instructor", "contact the ta")):
                continue
            if re.match(r"^(Dr\.?\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3}$", stripped):
                continue

            lines.append(stripped)

        cleaned = "\n".join(lines).strip()
        if cleaned:
            kept.append(cleaned)

    return "\n\n".join(kept).strip()


def _split_large_paragraph(paragraph: str, max_chunk_size: int) -> list[str]:
    paragraph = paragraph.strip()
    if not paragraph:
        return []
    if len(paragraph) <= max_chunk_size:
        return [paragraph]

    sentences = re.split(r"(?<=[.!?])\s+", paragraph)
    parts = []
    current = ""

    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue

        candidate = sentence if not current else f"{current} {sentence}"
        if len(candidate) <= max_chunk_size:
            current = candidate
            continue

        if current:
            parts.append(current)
            current = ""

        if len(sentence) <= max_chunk_size:
            current = sentence
            continue

        start = 0
        while start < len(sentence):
            end = min(start + max_chunk_size, len(sentence))
            if end < len(sentence):
                split_at = sentence.rfind(" ", start, end)
                if split_at > start + int(max_chunk_size * 0.6):
                    end = split_at
            parts.append(sentence[start:end].strip())
            start = end
            while start < len(sentence) and sentence[start].isspace():
                start += 1

    if current:
        parts.append(current)

    return [part for part in parts if part]


def _split_source_into_chunks(source_text: str, target_chunk_size: int = TARGET_CHUNK_SIZE) -> list[str]:
    paragraphs = re.split(r"\n\s*\n", source_text or "")
    units = []

    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        units.extend(_split_large_paragraph(paragraph, MAX_CHUNK_SIZE))

    chunks = []
    current = ""

    for unit in units:
        candidate = unit if not current else f"{current}\n\n{unit}"
        if len(candidate) <= MAX_CHUNK_SIZE or len(current) < int(target_chunk_size * 0.7):
            current = candidate
            continue

        if current:
            chunks.append(current)
        current = unit

    if current:
        chunks.append(current)

    return chunks


def _score_chunk_for_topic(chunk: str, topic: str) -> float:
    chunk_lower = chunk.lower()
    topic_phrase = re.sub(r"\s+", " ", (topic or "").strip().lower())
    terms = topic_terms(topic)

    score = 0.0
    matched_terms = 0

    if topic_phrase and topic_phrase in chunk_lower:
        score += 8.0

    for term in terms:
        matches = re.findall(rf"\b{re.escape(term)}\b", chunk_lower)
        if not matches:
            continue
        matched_terms += 1
        score += 2.0
        score += min(len(matches), 3) * 0.5

    if terms and matched_terms == len(terms):
        score += 3.0
    elif matched_terms >= 2:
        score += 1.5

    if matched_terms and any(marker in chunk_lower for marker in DEFINITION_MARKERS):
        score += 1.0

    if matched_terms and any(marker in chunk_lower for marker in EXPLANATION_MARKERS):
        score += 0.5

    return score


def _balanced_chunk_indices(chunk_count: int) -> list[int]:
    if chunk_count <= 0:
        return []
    if chunk_count <= 3:
        return list(range(chunk_count))

    indices = [0, chunk_count // 2, chunk_count - 1]
    if chunk_count >= 6:
        indices.insert(1, chunk_count // 3)

    seen = set()
    ordered = []
    for idx in indices:
        bounded = max(0, min(idx, chunk_count - 1))
        if bounded not in seen:
            seen.add(bounded)
            ordered.append(bounded)
    return ordered


def _selected_context_length(chunks: list[str], indices: set[int]) -> int:
    return sum(len(chunks[idx]) for idx in indices)


def _expand_chunk_selection(
    chunks: list[str],
    selected_indices: list[int],
    scores: list[float],
    min_chars: int,
    max_chars: int,
) -> list[int]:
    selected = set(selected_indices)
    if not selected:
        return []

    target_chars = min(max_chars, max(min_chars, _selected_context_length(chunks, selected)))

    while len(selected) < len(chunks):
        current_chars = _selected_context_length(chunks, selected)
        if current_chars >= target_chars:
            break

        candidates = set()
        for idx in selected:
            if idx - 1 >= 0 and idx - 1 not in selected:
                candidates.add(idx - 1)
            if idx + 1 < len(chunks) and idx + 1 not in selected:
                candidates.add(idx + 1)

        if not candidates:
            candidates = {idx for idx in _balanced_chunk_indices(len(chunks)) if idx not in selected}
        if not candidates:
            break

        best_idx = min(
            candidates,
            key=lambda idx: (
                -scores[idx],
                min(abs(idx - chosen) for chosen in selected),
                idx,
            ),
        )

        next_chars = current_chars + len(chunks[best_idx])
        if next_chars > max_chars and current_chars >= min_chars:
            break

        selected.add(best_idx)

    return sorted(selected)


def select_question_context(source_text: str, topic: str) -> tuple[str, str, int]:
    if len(source_text) <= MAX_DIRECT_SOURCE_CHARS:
        return source_text, "full_cleaned_text", 1

    chunks = _split_source_into_chunks(source_text)
    if len(chunks) <= 1:
        return source_text, "full_cleaned_text", len(chunks) or 1

    scores = [_score_chunk_for_topic(chunk, topic) for chunk in chunks]
    ranked_indices = sorted(range(len(chunks)), key=lambda idx: (-scores[idx], idx))
    positive_scores = [score for score in scores if score > 0]
    max_score = max(scores) if scores else 0.0
    weak_scoring = not positive_scores or max_score < 2.5

    if weak_scoring:
        seed_indices = _balanced_chunk_indices(len(chunks))
        mode = "balanced_fallback"
    else:
        desired_count = min(MAX_TOPIC_CHUNKS, max(2, len(chunks) // 3))
        seed_indices = ranked_indices[:desired_count]
        mode = "topic_chunks"

    selected_indices = _expand_chunk_selection(
        chunks=chunks,
        selected_indices=seed_indices,
        scores=scores,
        min_chars=MIN_CONTEXT_CHARS,
        max_chars=MAX_CONTEXT_CHARS,
    )

    context = "\n\n".join(chunks[idx] for idx in selected_indices)
    return context, mode, len(seed_indices)
