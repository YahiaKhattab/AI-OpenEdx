"""Suggests a title, week and topics for a new lecture."""
import json

from app.ai import providers

CONTENT_EXTRACTION_PROMPT = """
You are helping an instructor organize university lecture material for a quiz system.

You will receive extracted lecture text from a lecture PDF.
Your job is to return METADATA ONLY.

Return ONLY this JSON:
{{
  "course_name": "...",
  "suggested_title": "...",
  "suggested_week": 1,
  "topics": ["topic1", "topic2", "topic3", "topic4"],
  "summary": "..."
}}

Rules:
- course_name:
  - extract the formal course name if it is clearly present in the lecture text or cover/header material
  - prefer the full course title over short codes when both appear
  - if the course name is not clear, return an empty string

- suggested_title:
  - must be formal, descriptive, and course-appropriate
  - do NOT abbreviate casually
  - do NOT use vague titles like "Introduction", "Week 1", or "Overview"
  - if the lecture clearly has two major themes, include both in the title
  - bad: "Intro to SW Eng"
  - good: "Introduction to Software Engineering and Requirements Engineering"

- suggested_week:
  - integer
  - infer from lecture headers if possible
  - otherwise return 1

- topics:
  - extract 4 to 6 BROAD lecture concepts
  - topics must reflect the MAIN LEARNING CONTENT across the FULL sampled lecture, not just the opening slides
  - prefer concept-level topics, not keywords, commands, names, or slide labels
  - ignore instructor names, staff names, emails, logistics, office hours, grades, resources, memes, and self-study/admin material
  - bad: "Software Types", "Intro", "Dr. Mervat", "Course Resources"
  - good: "Software Engineering Foundations", "Requirements Engineering Fundamentals", "Requirements Types", "Requirements Engineering Process"

- summary:
  - 2 to 3 factual sentences
  - summarize the main learning content across the full lecture
  - do not focus only on the first section if later sections are substantial
  - ignore instructor/staff/admin/logistics material

Important:
- Do NOT return source_text
- Do NOT paraphrase the lecture text itself
- Do NOT invent topics not clearly supported by the text

Lecture text:
{text}
"""


async def extract_content_metadata(sample_text: str) -> dict:
    """The course name, a title, the week, up to six topics and a summary."""

    def read(text: str) -> dict:
        result = json.loads(text)
        missing = {"course_name", "suggested_title", "suggested_week", "topics", "summary"} - set(result)
        if missing:
            raise ValueError(f"missing {sorted(missing)}")
        if not isinstance(result["topics"], list) or not result["topics"]:
            raise ValueError("no topics")
        try:
            week = int(result["suggested_week"])
        except (TypeError, ValueError):
            week = 1
        return {
            "course_name": str(result["course_name"] or "").strip(),
            "suggested_title": result["suggested_title"],
            "suggested_week": week,
            "topics": [str(topic).strip() for topic in result["topics"] if str(topic).strip()][:6],
            "summary": result["summary"],
        }

    return await providers.ask_in_turn(
        CONTENT_EXTRACTION_PROMPT.format(text=sample_text), read,
        purpose="lecture_details", timeout=providers.MODEL_TIMEOUT_SECONDS)
