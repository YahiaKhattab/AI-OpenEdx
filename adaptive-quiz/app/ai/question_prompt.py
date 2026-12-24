"""What the AI is told when it writes a question."""
import random

from app.courses.csen603.course import is_csen603_course
from app.courses.csen603.prompt_style import build_course_style_block, topic_is_design_or_pattern_family

VERY_EASY_EASY_ANGLES = [
    "Focus on the definition or core concept.",
    "Focus on a direct comparison between related concepts.",
    "Focus on a simple process step or sequence.",
    "Focus on a straightforward practical use or example.",
]
MEDIUM_ANGLES = [
    "Focus on a practical use case or real example that needs one step of application.",
    "Focus on a direct consequence of applying the concept.",
    "Focus on what happens when this concept is applied incorrectly in a simple case.",
    "Focus on choosing the best interpretation of a short, concrete situation.",
]
HARD_ANGLES = [
    "Focus on choosing the best explanation among close alternatives.",
    "Focus on distinguishing two easily confused concepts in a non-obvious way.",
    "Focus on interpreting a short scenario or symptom rather than recalling a sentence.",
    "Focus on a tradeoff or consequence under a meaningful constraint.",
]
VERY_HARD_ANGLES = [
    "Focus on a tradeoff under meaningful constraints and competing priorities.",
    "Focus on diagnosing a failure, symptom, or consequence from multiple plausible causes.",
    "Focus on the best explanation among very close alternatives with subtle distinctions.",
    "Focus on an edge case, exception, or subtle distinction that changes the best answer.",
    "Focus on a scenario with competing priorities where multiple answers seem plausible at first.",
]
ANGLES = {
    1: VERY_EASY_EASY_ANGLES,
    2: VERY_EASY_EASY_ANGLES,
    3: MEDIUM_ANGLES,
    4: HARD_ANGLES,
    5: VERY_HARD_ANGLES,
}
DIFFICULTY_LABELS = {1: "very easy", 2: "easy", 3: "medium", 4: "hard", 5: "very hard"}
PROMPT_TEMPLATE = """
Generate one multiple-choice question based ONLY on the provided text.
Requirements:
- Be creative with the question angle — avoid repeating common phrasings
- Question angle: {variation}
- Topic: {topic}
- Difficulty: {difficulty_label}

Difficulty contract:
- very easy = single-fact recognition or obvious cue from the source
- easy = direct recall, direct definition, or one-step identification
- medium = one-step application, direct comparison, or simple consequence
- hard = multi-clue reasoning, close comparison, short applied scenario, or best-answer selection
- very hard = nuanced distinction, tradeoff, best explanation, edge case, or tricky application

Additional difficulty rules:
- Very easy and easy questions must NOT require multi-step reasoning.
- Hard and very hard questions must NOT be solvable by spotting one obvious keyword.
- Hard and very hard questions should require reasoning, discrimination, or applied interpretation.
- Hard and very hard questions should not be direct lecture restatements with slightly more formal wording.
- "Why" wording by itself does NOT make a question hard.
- If the answer is stated directly in the source, that usually fits medium or hard unless the question adds a genuine reasoning layer.
- Very hard questions should require at least one of: nuanced distinction, tradeoff, edge case, best explanation among close alternatives, or short scenario-based interpretation.
- If the topic is introductory and the source is direct, prefer an honest medium or hard question over a fake very-hard one.
- Do NOT introduce unsupported assumptions into the stem or options.
- Do NOT invent numeric thresholds, timing values, protocol mechanisms, or system behaviors unless they are clearly supported by the source text.
- If you use a scenario, keep it neutral unless the extra details are directly grounded in the source.
- Do not make a question hard just by wrapping a directly stated fact in a formal scenario.
- For TCP/UDP or similar direct contrasts, do NOT write a very-hard question that merely rephrases which option is more suitable or why, unless the scenario introduces a real tradeoff, constraint, or ambiguity.
- Very hard questions should not be simple source paraphrases with stronger wording.
- If the source supports only a direct concept contrast, generate an honest medium or hard question instead of a fake very-hard one.
- If the source text is too shallow to support the requested difficulty honestly, generate the fairest strong question possible without inventing unsupported depth.
- Do not fake difficulty with vague wording, unnecessary complexity, or fancy phrasing.
- Prefer clear but intellectually honest difficulty.

Question quality rules:
- The "question" field must contain ONLY the question stem.
- Do NOT include answer choices, answer labels, or option text inside the question stem.
- Do NOT write A), B), C), D), A., B., C., or D. inside the question stem.
- Put answer choices only inside the "options" object.
- Exactly 4 answer choices labeled A, B, C, D
- Exactly 1 correct answer
- Randomize which answer choice is correct. It must not systematically be A.
- A short explanation (2-3 sentences) for why the correct answer is right
- Do not mention answer letters in the explanation. Explain using the concept/content itself.
- Stay grounded in the provided material — do NOT invent facts
- All distractors must be plausible
- Distractors must differ for meaningful conceptual reasons, not trivial wording tricks
- Distractors must be incorrect or less accurate than the correct answer, not alternative true statements.
- Hard and very hard distractors should be close and credible, not obviously wrong
- Hard and very hard distractors may be partly true in another context, but must be less correct than the right answer in this specific context.
- Do not use silly, unrelated, or trivially eliminable distractors for hard or very hard questions.
- Hard and very hard distractors should stay plausible within the same domain.
- Hard and very hard distractors should not introduce random unrelated mechanisms or obviously false protocol claims.
- Prefer concept understanding, application, comparison, consequence, best explanation, or careful distinction over wording tricks
- Avoid vague meta phrasing like "according to the text" or "in page" unless absolutely necessary.
- The correct answer must be clearly supported by the source text.
- Hard and very hard questions should feel like genuine reasoning questions rather than plain recall with harder wording.
- Easy and very easy questions should feel honestly direct rather than accidentally tricky.
- Ignore instructor names, staff names, office hours, course logistics, grades, contact details, URLs, and administrative information
- Never ask about who teaches the course, staff members, email addresses, office hours, access codes, or grade distribution
- Do NOT generate misconception-style stems such as "What is a misconception..." or "Which wrong assumption..."
- If the source text is too weak to support a high-quality question on this topic, choose a safer factual angle rather than inventing nuance.
{course_style_block}
{hard_quality_block}

Source text:
{source_text}

Respond ONLY with this JSON. No preamble, no markdown fences, no extra text:
{{
  "question": "...",
  "options": {{"A": "...", "B": "...", "C": "...", "D": "..." }},
  "correct_answer": "A",
  "explanation": "...",
  "topic": "{topic}",
  "difficulty": {difficulty}
}}
"""


def build_hard_question_quality_block(
    course_id: str | None,
    topic: str,
    difficulty: int,
    generation_profile: str,
) -> str:
    if difficulty < 4:
        return ""

    if generation_profile == "diagnostic":
        lines = [
            "Hard diagnostic quality gate:",
            "- Keep the question clean and answerable, but do NOT make it plain slogan or definition recall with harder wording.",
            "- Prefer a short applied discrimination, correction, or best-choice-in-context over a generic benefit or main-goal stem.",
            "- If the stem clearly points to a named concept, principle, or pattern, the intended option must explicitly appear among the answer choices.",
        ]
    else:
        lines = [
            "Hard-question quality gate:",
            "- Do NOT write a hard or very hard question that is only definition recall, slogan recall, or a principle tagline with harder wording.",
            "- Avoid generic stems like 'What is the primary benefit of...', 'What is the key characteristic of...', or 'What is the main goal of...' unless the options are sharply separated and only one answer is clearly best.",
            "- If the stem clearly points to a named concept, principle, or pattern, the intended option must explicitly appear among the answer choices.",
            "- Prefer a short concrete situation, tradeoff, violation, smell, correction, refactor, or best-choice-in-context over a generic benefit or slogan question.",
        ]

    if is_csen603_course(course_id) and topic_is_design_or_pattern_family(topic):
        lines.append(
            "- For CSEN603 design or pattern topics, do NOT ask a hard question that merely recalls a design-pattern or SOLID slogan. Use a short design situation, violation, tradeoff, or refactoring choice instead."
        )

    return "\n" + "\n".join(lines)


def build_question_prompt(
    topic: str,
    difficulty: int,
    lecture_text: str,
    course_id: str | None,
    generation_profile: str,
) -> str:
    return PROMPT_TEMPLATE.format(
        variation=random.choice(ANGLES[difficulty]),
        topic=topic,
        difficulty_label=DIFFICULTY_LABELS[difficulty],
        difficulty=difficulty,
        course_style_block=build_course_style_block(
            course_id, topic, difficulty, generation_profile, lecture_text),
        hard_quality_block=_hard_question_quality_block(course_id, topic, difficulty, generation_profile),
        source_text=lecture_text,
    )


def _hard_question_quality_block(
    course_id: str | None,
    topic: str,
    difficulty: int,
    generation_profile: str,
) -> str:
    if difficulty < 4:
        return ""

    if generation_profile == "diagnostic":
        lines = [
            "Hard diagnostic quality gate:",
            "- Keep the question clean and answerable, but do NOT make it plain slogan or definition recall with harder wording.",
            "- Prefer a short applied discrimination, correction, or best-choice-in-context over a generic benefit or main-goal stem.",
            "- If the stem clearly points to a named concept, principle, or pattern, the intended option must explicitly appear among the answer choices.",
        ]
    else:
        lines = [
            "Hard-question quality gate:",
            "- Do NOT write a hard or very hard question that is only definition recall, slogan recall, or a principle tagline with harder wording.",
            "- Avoid generic stems like 'What is the primary benefit of...', 'What is the key characteristic of...', or 'What is the main goal of...' unless the options are sharply separated and only one answer is clearly best.",
            "- If the stem clearly points to a named concept, principle, or pattern, the intended option must explicitly appear among the answer choices.",
            "- Prefer a short concrete situation, tradeoff, violation, smell, correction, refactor, or best-choice-in-context over a generic benefit or slogan question.",
        ]

    if is_csen603_course(course_id) and topic_is_design_or_pattern_family(topic):
        lines.append(
            "- For CSEN603 design or pattern topics, do NOT ask a hard question that merely recalls a design-pattern or SOLID slogan. Use a short design situation, violation, tradeoff, or refactoring choice instead."
        )

    return "\n" + "\n".join(lines)


def choose_variation_angle(difficulty: int) -> tuple[str, str]:
    if difficulty <= 2:
        return random.choice(VERY_EASY_EASY_ANGLES), "very_easy_easy"
    if difficulty == 3:
        return random.choice(MEDIUM_ANGLES), "medium"
    if difficulty == 4:
        return random.choice(HARD_ANGLES), "hard"
    return random.choice(VERY_HARD_ANGLES), "very_hard"
