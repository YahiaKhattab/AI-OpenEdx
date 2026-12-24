"""A second model answers each new question without seeing the key."""
import asyncio
import json
import logging
import os

import httpx

from app.ai import providers
from app.ai.cooldowns import record_failure_cooldown
from app.ai.replies import extract_json_object_text

logger = logging.getLogger(__name__)
# A second model answers each new question from the lecture, without seeing the key.
# Set VERIFY_QUESTIONS=false in .env to save AI calls.
VERIFY_QUESTIONS = os.getenv("VERIFY_QUESTIONS", "").strip().lower() not in {"0", "false", "no", "off"}
CHECK_TIMEOUT_SECONDS = 10
CHECK_MAX_TRIES = 2
# Keyword rules cannot tell a question about another topic from one that only mentions it, for
# example "pipeline" in a wrong option. The second model is asked about the topic instead.
TOPIC_REASONS = {
    "git_commit_quality_wrong_focus",
    "git_ci_cd_topic_drift",
    "git_topic_family_misalignment",
}
# Word and number counts cannot tell an invented fact from an ordinary example ("also",
# "available", "99%"). When these are the only complaints, the second model decides.
# The Git rules look for expected words in the right answer, so they can reject a correct one:
# "edit the file, stage it and commit" for a merge conflict lacks the word "resolve". The second
# model answers the question itself, without seeing the key.
GIT_ANSWER_REASONS = {
    "git_visibility_push_vs_pull_confusion",
    "git_local_update_wrong_action",
    "git_branch_isolation_wrong_action",
    "git_merge_conflict_logic_failure",
    "git_merge_conflict_wording_failure",
    "git_remote_ahead_sync_failure",
    "git_dual_correct_operational_options",
}
REASONS_LEFT_TO_CHECK = (
    {"unsupported_numeric_detail", "too_many_out_of_source_specifics"} | TOPIC_REASONS | GIT_ANSWER_REASONS
)
CHECK_PROMPT = """
You check quiz questions before students see them. Use ONLY the lecture text below.

Question: {question}
{options}

Work out the answer from the lecture text, then reply with ONLY this JSON:
{{"answer": "A", "also_correct": [], "supported": true, "about_topic": true}}

- "answer": the letter of the best option, or "none" if no option is right.
- "also_correct": letters of other options a fair teacher would also have to accept.
  Leave it empty when the other options are wrong or clearly less accurate.
- "supported": true if the lecture text contains what is needed to answer.
- "about_topic": true if answering needs an understanding of "{topic}".

Lecture text:
{source_text}
"""


def _read_check(raw: str, correct_answer: str, must_fit_topic: bool = False) -> str | None:
    """None when the question holds up, "" when the reply is unusable, else the problem."""
    try:
        reply = json.loads(extract_json_object_text(raw) or raw)
        answer = str(reply["answer"]).strip().upper()
        others = {str(letter).strip().upper() for letter in reply.get("also_correct") or []}
    except (AttributeError, KeyError, TypeError, ValueError):
        return ""
    if answer not in {"A", "B", "C", "D", "NONE"}:
        return ""
    if reply.get("supported") is False:
        return "not_supported_by_lecture"
    if must_fit_topic and reply.get("about_topic") is not True:
        return "about_another_topic"
    if answer != correct_answer:
        return "answer_key_disputed"
    if (others & {"A", "B", "C", "D"}) - {correct_answer}:
        return "more_than_one_correct_answer"
    return None


async def question_problem(
    client: httpx.AsyncClient,
    question: dict,
    source_text: str,
    author: tuple[str, str],
    must_fit_topic: bool = False,
) -> str | None:
    """Have another model answer the question. Returns the problem, or None if usable.

    Sets question["verified"]. When no model can check right now the question is still
    used, marked as not verified, so a busy provider does not stop the quiz.
    """
    if not VERIFY_QUESTIONS:
        return None

    prompt = CHECK_PROMPT.format(
        question=question["question"],
        options="\n".join(f"{letter}) {text}" for letter, text in question["options"].items()),
        source_text=source_text,
        topic=question.get("topic"),
    )
    for provider, model in providers.check_models(author)[:CHECK_MAX_TRIES]:
        try:
            raw = await asyncio.wait_for(providers.call_model(client, provider, model, prompt), CHECK_TIMEOUT_SECONDS)
        except providers.ProviderHTTPError as e:
            record_failure_cooldown(e.provider, e.model, e.status_code, e.message)
            continue
        except Exception as e:
            logger.info("[CHECK] No reply provider=%s model=%s error=%s", provider, model, providers.safe_exception_text(e))
            continue

        problem = _read_check(raw, question["correct_answer"], must_fit_topic)
        if problem == "":
            logger.info("[CHECK] Unusable reply provider=%s model=%s", provider, model)
            continue
        question["verified"] = problem is None
        logger.info(
            "[CHECK] topic=%s checked_by=%s/%s result=%s",
            question.get("topic"), provider, model, problem or "confirmed",
        )
        return problem

    question["verified"] = False
    logger.warning("[CHECK] Question could not be checked topic=%s", question.get("topic"))
    return None
