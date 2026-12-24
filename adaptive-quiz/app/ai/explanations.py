"""Help after an answer: simpler words, step by step, a link to an earlier topic, a solved example."""
import json
import logging

from app.ai.lecture_text import select_question_context
from app.ai.providers import ask_in_turn
from app.ai.replies import extract_json_object_text, looks_like_jsonish_text

logger = logging.getLogger(__name__)


def _answers(options: dict | None, selected_answer: str | None, correct_answer: str) -> str:
    """The lines of a prompt that say what could be chosen, what was chosen, and what is right."""
    options = options or {}
    lines = [f"Options: {json.dumps(options, ensure_ascii=False)}"]
    for name, answer in (("Selected", selected_answer), ("Correct", correct_answer)):
        if answer is None:
            continue
        key = str(answer or "").strip()
        lines.append(f"{name} answer key: {key}")
        lines.append(f"{name} answer text: {str(options.get(key) or '').strip()}")
    return "\n".join(lines)


def _read_steps(result: dict) -> list[dict]:
    raw_steps = result.get("steps") or []
    steps = []
    for number, step in enumerate(raw_steps if isinstance(raw_steps, list) else [], 1):
        title, text = f"Step {number}", step
        if isinstance(step, dict):
            title, text = str(step.get("title") or title).strip(), step.get("text")
        text = str(text or "").strip()
        if title and text and not looks_like_jsonish_text(title) and not looks_like_jsonish_text(text):
            steps.append({"title": title[:90], "text": text})
    return steps


# ---------- simpler words


async def generate_simple_explanation(topic: str, question: str, explanation: str) -> str:
    prompt = f"""
A student got this question wrong and needs a simpler explanation.

Topic: {topic}
Question: {question}
Original explanation: {explanation}

Rewrite the explanation in much simpler language for a beginner student.
- Keep it factually consistent with the original explanation.
- Define any technical term briefly if needed.
- Use an analogy to genuinely clarify the concept.
- Be concise — 2 to 3 sentences maximum.
- Do not introduce new topics or extra facts not already implied by the original explanation.

Respond with ONLY the simpler explanation text, no preamble.
"""

    def read(text: str) -> str:
        if len(text) < 10:
            raise ValueError("empty or very short")
        return text

    return await ask_in_turn(prompt, read, purpose="simpler_explanation")


# ---------- step by step


async def generate_step_by_step_explanation(
    topic: str,
    question: str,
    explanation: str,
    *,
    options: dict[str, str] | None = None,
    selected_answer: str = "",
    correct_answer: str = "",
) -> dict:
    prompt = f"""
Create a compact step-by-step explanation for a learner.

Topic: {topic}
Question: {question}
{_answers(options, selected_answer, correct_answer)}
Standard explanation: {explanation}

Return ONLY valid JSON with this shape:
{{
  "intro": "Here is the reasoning path:",
  "steps": [
    {{"title": "Identify the concept", "text": "..."}},
    {{"title": "Notice the key cue", "text": "..."}},
    {{"title": "Choose the best option", "text": "..."}}
  ],
  "takeaway": "..."
}}

Rules:
- Use 3 to 5 short steps.
- Focus on why the correct answer fits.
- If the selected answer is wrong, compare it with the correct answer without being harsh.
- Keep everything grounded in the question, options, and standard explanation.
- Do not introduce new facts beyond the provided context.
- Keep the language student-friendly and concise.
"""

    def read(text: str) -> dict:
        try:
            result = json.loads(extract_json_object_text(text) or text)
        except json.JSONDecodeError:
            logger.warning("[LLM] Unreadable step_by_step_explanation, using the general one")
            return _fallback_step_by_step(question, explanation, selected_answer, correct_answer)
        steps = _read_steps(result)[:5]
        if len(steps) < 3:
            return _fallback_step_by_step(explanation=explanation)
        return {
            "intro": str(result.get("intro") or "Here is the reasoning path:").strip(),
            "steps": steps,
            "takeaway": str(result.get("takeaway") or "").strip()
            or "The key is matching the question cue to the correct concept.",
        }

    return await ask_in_turn(prompt, read, purpose="step_by_step_explanation")


def _fallback_step_by_step(
    question: str = "",
    explanation: str = "",
    selected_answer: str = "",
    correct_answer: str = "",
) -> dict:
    question_text = str(question or "").strip()
    explanation_text = str(explanation or "").strip()
    selected_key = str(selected_answer or "").strip()
    correct_key = str(correct_answer or "").strip()
    comparison_text = (
        "Compare your selected answer with the correct answer, then use the explanation to see which option matches the cue."
    )
    if selected_key and correct_key and selected_key != correct_key:
        comparison_text = (
            "Compare the selected option with the correct option. The correct answer follows the cue described in the explanation."
        )

    return {
        "intro": "Here is a clearer way to reason through it:",
        "steps": [
            {
                "title": "Identify the concept",
                "text": (
                    "Start by naming the idea the question is testing."
                    if not question_text
                    else "Start with the concept or situation described in the question."
                )
            },
            {
                "title": "Use the key cue",
                "text": explanation_text or "Use the main clue in the question and compare it with the answer options."
            },
            {
                "title": "Choose the best option",
                "text": comparison_text
            },
        ],
        "takeaway": "The correct answer follows from the key concept explained above."
    }


# ---------- a link to an earlier topic


async def generate_concept_bridge(
    *,
    from_topic: str,
    to_topic: str,
    question: str,
    explanation: str,
    options: dict[str, str] | None = None,
    selected_answer: str = "",
    correct_answer: str = "",
    source_text: str = "",
    content_title: str = "",
) -> dict:
    clean_from = str(from_topic or "").strip()
    clean_to = str(to_topic or "").strip()
    bridge_source = str(source_text or "").strip()
    if bridge_source:
        bridge_source, _, _ = select_question_context(bridge_source, f"{clean_from} {clean_to}".strip())
    fallback = _fallback_concept_bridge(
        from_topic=clean_from, to_topic=clean_to, explanation=explanation, content_title=content_title)

    prompt = f"""
Create a compact concept bridge for a learner who answered a quiz question incorrectly.

Selected lecture/content title: {content_title}
Earlier topic: {clean_from}
Current topic: {clean_to}
Question: {question}
{_answers(options, selected_answer, correct_answer)}
Standard explanation: {explanation}
Relevant source text excerpt:
{bridge_source}

Return ONLY valid JSON with this exact shape:
{{
  "from_topic": "{clean_from}",
  "to_topic": "{clean_to}",
  "intro": "This topic connects to an earlier idea from the selected lecture.",
  "steps": [
    {{"title": "Earlier idea", "text": "..."}},
    {{"title": "Connection", "text": "..."}},
    {{"title": "Apply it here", "text": "..."}}
  ],
  "takeaway": "..."
}}

Rules:
- Use exactly 3 short steps.
- Step 1 explains the earlier idea.
- Step 2 connects the earlier idea to the current topic.
- Step 3 applies the bridge to this question or mistake.
- Be supportive and student-friendly.
- Avoid harsh diagnosis; do not say the learner lacks prerequisite knowledge.
- Stay grounded in the source text, question, options, and standard explanation.
- Do not invent facts beyond the provided context.
- If the connection is weak, phrase it carefully as "A useful connection is..."
- Keep the whole bridge concise.
"""

    def read(text: str) -> dict:
        try:
            result = json.loads(extract_json_object_text(text) or text)
        except json.JSONDecodeError:
            logger.warning("[LLM] Unreadable concept_bridge, using the general one")
            return fallback
        steps = _read_steps(result)[:3] if isinstance(result, dict) else []
        if len(steps) < 3:
            return fallback
        return {
            "from_topic": str(result.get("from_topic") or clean_from).strip(),
            "to_topic": str(result.get("to_topic") or clean_to).strip(),
            "content_title": str(result.get("content_title") or content_title or "").strip(),
            "intro": str(
                result.get("intro") or "This topic connects to an earlier idea from the selected lecture.").strip(),
            "steps": steps,
            "takeaway": str(result.get("takeaway") or fallback["takeaway"]).strip(),
        }

    try:
        return await ask_in_turn(prompt, read, purpose="concept_bridge")
    except ValueError:
        return fallback


def _fallback_concept_bridge(
    *,
    from_topic: str,
    to_topic: str,
    explanation: str = "",
    content_title: str = "",
) -> dict:
    clean_from = str(from_topic or "the earlier idea").strip()
    clean_to = str(to_topic or "this topic").strip()
    explanation_text = str(explanation or "").strip()
    return {
        "from_topic": clean_from,
        "to_topic": clean_to,
        "content_title": str(content_title or "").strip(),
        "intro": "Here is a simple bridge between the earlier idea and this question.",
        "steps": [
            {
                "title": "Earlier idea",
                "text": f"Start with {clean_from}: the earlier idea that gives this question useful context."
            },
            {
                "title": "Connection",
                "text": f"A useful connection is how {clean_from} helps frame the decision or cue in {clean_to}."
            },
            {
                "title": "Apply it here",
                "text": explanation_text or "Use the question cue and compare it with the answer options to identify the best fit."
            },
        ],
        "takeaway": "The current topic becomes easier when this earlier idea is connected to the question cue."
    }


# ---------- a solved example


async def generate_worked_example_support(
    *,
    topic: str,
    question: str,
    options: dict[str, str],
    correct_answer: str,
    explanation: str,
) -> dict:
    prompt = f"""
Create a compact worked example primer for a student who is recovering from a wrong answer.

Topic: {topic}
Example question: {question}
{_answers(options, None, correct_answer)}
Original explanation: {explanation}

Return ONLY valid JSON with this shape:
{{
  "intro_text": "Here’s a solved example before you try again.",
  "worked_steps": ["...", "...", "..."],
  "tempting_note": "..."
}}

Rules:
- Keep it compact and supportive.
- "worked_steps" must contain 2 to 4 short steps.
- Each step should reflect the reasoning path, not just restate the answer.
- Keep everything grounded in the provided question and explanation.
- "tempting_note" is optional, but if included it should be one short sentence.
- Do not mention answer letters inside the steps unless absolutely necessary.
- Do not introduce new facts beyond what is already implied by the explanation.
"""

    def read(text: str) -> dict:
        result = json.loads(text)
        worked_steps = [str(step or "").strip() for step in (result.get("worked_steps") or [])]
        worked_steps = [step for step in worked_steps if step][:4]
        if len(worked_steps) < 2:
            raise ValueError("fewer than two steps")
        return {
            "intro_text": str(result.get("intro_text") or "Here’s a solved example before you try again.").strip(),
            "worked_steps": worked_steps,
            "tempting_note": str(result.get("tempting_note") or "").strip() or None,
        }

    return await ask_in_turn(prompt, read, purpose="worked_example")
