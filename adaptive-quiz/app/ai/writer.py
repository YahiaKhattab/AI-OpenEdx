"""Writes one checked question: asks the models in turn until a question holds up."""
import json
import logging
import random
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import httpx

from app.ai import providers, second_opinion
from app.ai.concepts import ensure_question_concept_focus
from app.ai.cooldowns import (
    INSTANT_REJECTION_STATUSES,
    git_challenge_model_suppression_remaining,
    model_rest_seconds,
    provider_rest_seconds,
    record_failure_cooldown,
    record_git_challenge_model_instability,
)
from app.ai.lecture_text import sanitize_source_text_for_questions, select_question_context
from app.ai.question_prompt import build_question_prompt
from app.ai.question_rules import validate_question, validate_question_core_only
from app.ai.replies import strip_markdown_fences
from app.courses.csen603.course import git_topic_bucket, is_csen603_git_workflow_scope
from app.courses.csen603.git_rules import (
    git_blocks_last_resort_accept,
    git_challenge_safe_blocks_reserve_candidate,
    git_challenge_soft_only_reserve_reasons,
    is_fragile_git_topic_bucket,
)

logger = logging.getLogger(__name__)

# A question with these is correct but plainer than hoped. It waits, in case nothing better comes.
STYLE_REASONS = {
    "plain_recall_high_difficulty",
    "too_direct_high_difficulty",
    "slogan_recall_high_difficulty",
    "generic_benefit_stem_high_difficulty",
    "weak_distractors_high_difficulty",
    "git_branching_stem_too_elaborate",
}
# No new model is tried after this, or sooner when a usable question is already waiting.
GENERATION_TIME_LIMIT_SECONDS = 25
TIME_LIMIT_WITH_RESERVE_SECONDS = 12

# Questions with these are not used, unless a second model confirms them.
LAST_RESORT_BLOCKING_REASONS = {
    "plain_recall_high_difficulty",
    "too_direct_high_difficulty",
    "generic_benefit_stem_high_difficulty",
    "ambiguous_multi_positive_options_high_difficulty",
    "slogan_recall_high_difficulty",
    "stem_option_mismatch_named_concept",
    "stem_option_mismatch_described_concept",
    "git_visibility_push_vs_pull_confusion",
    "git_local_update_wrong_action",
    "git_branch_isolation_wrong_action",
    "git_merge_conflict_logic_failure",
    "git_remote_ahead_sync_failure",
    "git_branching_stem_too_elaborate",
    "git_commit_quality_wrong_focus",
    "git_ci_cd_topic_drift",
    "git_topic_family_misalignment",
    "git_merge_conflict_wording_failure",
    "git_dual_correct_operational_options",
}
# A hard question about a short text often fails on these again and again, so the search stops early.
BRITTLE_REASONS = LAST_RESORT_BLOCKING_REASONS | {
    "weak_distractors_high_difficulty",
    "unsupported_numeric_detail",
    "too_many_out_of_source_specifics",
    "too_close_to_source",
}
BRITTLE_MAX_CHARS = 4000
BRITTLE_MAX_CHUNKS = 1
BRITTLE_MAX_ATTEMPTS = 4
BRITTLE_REJECTION_LIMIT = 2
BRITTLE_PROVIDER_FAILURE_LIMIT = 2

EASIER = {5: [4, 3], 4: [3]}


async def generate_question(
    topic: str,
    difficulty: int,
    source_text: str,
    *,
    course_id: str | None = None,
    generation_profile: str = "default",
    max_provider_model_attempts: int | None = None,
    allow_easier: bool = True,
) -> dict:
    """A question that passed the rules and the second opinion. Raises ValueError when there is none."""
    is_git_topic = is_csen603_git_workflow_scope(course_id, topic, source_text)
    is_fragile_git_topic = difficulty >= 5 and is_git_topic and is_fragile_git_topic_bucket(git_topic_bucket(topic))
    tried = [4 if generation_profile == "git_challenge" and is_git_topic and difficulty >= 5 else difficulty]
    started_at = time.monotonic()  # shared by every difficulty tried below
    while True:
        search = _start_search(
            topic, tried[-1], source_text, course_id, generation_profile, max_provider_model_attempts, started_at)
        try:
            return await _find_question(search)
        except NoValidQuestionError as error:
            easier = _next_difficulty(error, difficulty, tried, generation_profile, is_fragile_git_topic)
            if not allow_easier or easier is None:
                raise
            logger.warning(
                "[LLM] Falling back generation topic=%s requested_difficulty=%s current_difficulty=%s "
                "fallback_difficulty=%s exit_reason=%s",
                topic, difficulty, tried[-1], easier, error.reason)
            tried.append(easier)


class NoValidQuestionError(ValueError):
    def __init__(self, message: str, *, reason: str, is_brittle: bool):
        self.reason, self.is_brittle = reason, is_brittle
        super().__init__(message)


def _next_difficulty(
    error: NoValidQuestionError,
    requested: int,
    tried: list[int],
    generation_profile: str,
    is_fragile_git_topic: bool,
) -> int | None:
    candidates = []
    if generation_profile == "git_challenge":
        candidates += EASIER.get(tried[-1], [])
    if is_fragile_git_topic and tried[-1] >= 5:
        candidates.append(4)
    if error.is_brittle:
        candidates += EASIER.get(requested, [])
    return next((difficulty for difficulty in candidates if difficulty not in tried), None)


# ---------- one search, at one difficulty


@dataclass
class _Search:
    """What was asked for, and what happened with the models so far."""
    topic: str
    difficulty: int
    course_id: str | None
    profile: str
    context: str  # the part of the lecture the question is about
    is_brittle: bool  # hard question, short text: see BRITTLE_REASONS
    attempt_limit: int | None
    started_at: float
    attempts: int = 0
    brittle_rejections: int = 0
    provider_failures: int = 0
    failures: list[str] = field(default_factory=list)
    reserve: dict | None = None  # the best question that is usable, but not as good as hoped

    @property
    def is_git_challenge(self) -> bool:
        return self.profile == "git_challenge"

    @property
    def is_out_of_time(self) -> bool:
        limit = GENERATION_TIME_LIMIT_SECONDS if self.reserve is None else TIME_LIMIT_WITH_RESERVE_SECONDS
        return time.monotonic() - self.started_at > limit

    @property
    def is_out_of_attempts(self) -> bool:
        return self.attempt_limit is not None and self.attempts >= self.attempt_limit

    def has_only_soft_git_reasons(self, reasons: list[str]) -> bool:
        return self.is_git_challenge and git_challenge_soft_only_reserve_reasons(reasons)

    def fail(self, message: str) -> None:
        logger.warning(message)
        self.failures.append(message)

    def give_up(self, reason: str) -> NoValidQuestionError:
        message = "High-difficulty generation became brittle on this narrow source scope."
        if reason == "exhausted_provider_chain":
            message = "All providers/models failed to produce a valid question.\n" + "\n".join(self.failures)
        return NoValidQuestionError(message, reason=reason, is_brittle=self.is_brittle)

    def count_provider_failure(self, reason: str) -> None:
        self.provider_failures += 1
        if self.is_brittle and self.provider_failures >= BRITTLE_PROVIDER_FAILURE_LIMIT:
            raise self.give_up(reason)


def _start_search(
    topic: str,
    difficulty: int,
    source_text: str,
    course_id: str | None,
    generation_profile: str,
    attempt_limit: int | None,
    started_at: float,
) -> _Search:
    clean_text = sanitize_source_text_for_questions(source_text) or source_text
    context, context_mode, chunk_count = select_question_context(clean_text, topic)
    logger.info(
        "[LLM] Question context selected mode=%s original_chars=%s selected_chars=%s topic=%s seed_chunks=%s",
        context_mode, len(clean_text), len(context), topic, chunk_count)

    is_brittle = difficulty >= 4 and len(context) <= BRITTLE_MAX_CHARS and (
        context_mode == "full_cleaned_text" or chunk_count <= BRITTLE_MAX_CHUNKS)
    if is_brittle:
        attempt_limit = min(attempt_limit or BRITTLE_MAX_ATTEMPTS, BRITTLE_MAX_ATTEMPTS)
        logger.info(
            "[LLM] Hard question about a short text topic=%s difficulty=%s selected_chars=%s max_attempts=%s",
            topic, difficulty, len(context), attempt_limit)
    return _Search(
        topic=topic, difficulty=difficulty, course_id=course_id, profile=generation_profile, context=context,
        is_brittle=is_brittle, attempt_limit=attempt_limit, started_at=started_at)


async def _find_question(search: _Search) -> dict:
    prompt = build_question_prompt(
        search.topic, search.difficulty, search.context, search.course_id, search.profile)

    async with httpx.AsyncClient(timeout=providers.MODEL_TIMEOUT_SECONDS) as client:
        for provider, model in _models_in_turn(search):
            search.attempts += 1
            try:
                question = json.loads(strip_markdown_fences(
                    await providers.call_model(client, provider, model, prompt)))
                # Models reword these. Progress is tracked by exact topic name, so
                # keep what was asked for instead of what came back.
                question["topic"] = search.topic
                question["difficulty"] = search.difficulty
                question = ensure_question_concept_focus(question, course_id=search.course_id)
                is_accepted, reasons = await _judge(search, client, question, provider, model)
            except Exception as error:
                _note_failure(search, provider, model, error)
                continue
            if is_accepted:
                logger.info(
                    "[LLM] SUCCESS provider=%s model=%s topic=%s difficulty=%s",
                    provider, model, search.topic, search.difficulty)
                return _with_acceptance(question, reasons, is_reserve=False)

    return await _use_reserve(search)


def _models_in_turn(search: _Search) -> Iterator[tuple[str, str]]:
    """Every model that may be asked now. Stops when the time or the attempts are used up."""
    for provider in providers.provider_order_for_generation(search.profile):
        if provider not in providers.PROVIDERS:
            logger.warning("[LLM] Unknown provider in PROVIDER_ORDER: %s", provider)
            continue
        if (rest := provider_rest_seconds(provider)) > 0:
            logger.info("[LLM] Skipping provider=%s cooldown_remaining=%ss", provider, int(rest))
            continue
        if not providers.PROVIDERS[provider]["api_key"]:
            logger.info("[LLM] Skipping provider=%s (missing API key)", provider)
            continue
        models = providers.provider_models_for_generation(provider, search.profile)
        if not models:
            logger.info("[LLM] Skipping provider=%s (no models configured)", provider)
            continue

        logger.info("[LLM] Trying provider=%s models=%s", provider, models)
        for model in models:
            if search.is_out_of_time or search.is_out_of_attempts:
                break
            if (rest := model_rest_seconds(provider, model)) > 0:
                logger.info(
                    "[LLM] Skipping model cooldown provider=%s model=%s remaining=%ss", provider, model, int(rest))
                continue
            if search.is_git_challenge and (rest := git_challenge_model_suppression_remaining(provider, model)) > 0:
                logger.info(
                    "[LLM] Skipping unstable Git challenge model provider=%s model=%s remaining=%ss",
                    provider, model, int(rest))
                continue
            yield provider, model

        if search.is_out_of_time:
            logger.warning("[LLM] Time limit reached topic=%s attempts=%s", search.topic, search.attempts)
            return
        if search.is_out_of_attempts:
            logger.info("[LLM] Attempt limit reached topic=%s attempts=%s", search.topic, search.attempts)
            return


async def _judge(
    search: _Search,
    client: httpx.AsyncClient,
    question: dict,
    provider: str,
    model: str,
) -> tuple[bool, list[str]]:
    """Whether this question can be used now, and what the rules said about it."""
    is_valid, reasons = validate_question(
        question, search.context, validation_profile=search.profile, course_id=search.course_id)
    left_to_check = (
        second_opinion.VERIFY_QUESTIONS and bool(reasons) and set(reasons) <= second_opinion.REASONS_LEFT_TO_CHECK)

    if is_valid or left_to_check:
        _shuffle_options(question)
        problem = await second_opinion.question_problem(
            client, question, search.context, (provider, model),
            must_fit_topic=bool(second_opinion.TOPIC_REASONS & set(reasons)))
        if problem:
            search.fail(f"[LLM] Check failed provider={provider} model={model} problem={problem}")
            return False, reasons
        # A question the rules doubted needs a real confirmation, not just no objection.
        if is_valid or question["verified"]:
            return True, reasons

    search.fail(f"[LLM] Validation failed provider={provider} model={model} reasons={','.join(reasons)}")
    is_soft = search.has_only_soft_git_reasons(reasons)
    if BRITTLE_REASONS & set(reasons) and not is_soft:
        search.brittle_rejections += 1

    is_better = search.reserve is None or len(reasons) < len(search.reserve["reasons"])
    if is_better and _can_wait_as_reserve(search, question, reasons):
        search.reserve = {"question": question, "author": (provider, model), "reasons": reasons}
        logger.info("[LLM] Reserve candidate stored provider=%s model=%s reasons=%s", provider, model, ",".join(reasons))

    if (
        search.is_brittle
        and search.reserve is None
        and search.brittle_rejections >= BRITTLE_REJECTION_LIMIT
        and not is_soft
    ):
        raise search.give_up("repeated_strict_validation_failures")
    return False, reasons


def _can_wait_as_reserve(search: _Search, question: dict, reasons: list[str]) -> bool:
    if not validate_question_core_only(question)[0]:
        return False
    if search.has_only_soft_git_reasons(reasons):
        return True
    if second_opinion.VERIFY_QUESTIONS and set(reasons) <= second_opinion.REASONS_LEFT_TO_CHECK | STYLE_REASONS:
        return True
    if LAST_RESORT_BLOCKING_REASONS & set(reasons):
        return False
    if git_blocks_last_resort_accept(question, reasons, source_text=search.context, course_id=search.course_id):
        return False
    return not (
        search.is_git_challenge and git_challenge_safe_blocks_reserve_candidate(question, reasons, search.course_id))


def _note_failure(search: _Search, provider: str, model: str, error: Exception) -> None:
    """Remember why this model gave no question. Raises when it is not worth asking more of them."""
    if isinstance(error, NoValidQuestionError):
        raise error

    text = providers.safe_exception_text(error)
    if isinstance(error, providers.ProviderHTTPError):
        record_failure_cooldown(provider, model, error.status_code, error.message)
        if (
            search.is_git_challenge
            and provider == "mistral"
            and error.status_code == 503
            and any(marker in error.message.lower() for marker in ("overflow", "overload", "upstream"))
        ):
            record_git_challenge_model_instability(provider, model, "upstream_503_overflow")
        search.fail(
            f"[LLM] HTTP failure provider={provider} model={model} status={error.status_code} details={error.message}")
        if error.status_code in {429, 503}:
            search.count_provider_failure("repeated_provider_failures")
        # Dead models and rejected keys fail in milliseconds, so they do not
        # spend an attempt that a working provider could use.
        if error.status_code in INSTANT_REJECTION_STATUSES:
            search.attempts -= 1
        return

    if isinstance(error, json.JSONDecodeError):
        if search.is_git_challenge:
            record_git_challenge_model_instability(provider, model, "json_parse_failure")
        search.fail(f"[LLM] JSON parse failed provider={provider} model={model} error={text}")
        search.count_provider_failure("repeated_invalid_provider_responses")
        return

    if search.is_git_challenge and (
        isinstance(error, httpx.ReadTimeout) or "read timeout" in text.lower() or "timed out" in text.lower()
    ):
        record_git_challenge_model_instability(provider, model, "read_timeout")
    search.fail(f"[LLM] Unexpected error provider={provider} model={model} error={text}")
    search.count_provider_failure("repeated_unexpected_provider_errors")


async def _use_reserve(search: _Search) -> dict:
    """The question that was put aside, if a second model does not object to it."""
    if search.reserve is None:
        raise search.give_up("exhausted_provider_chain")

    question, reasons = search.reserve["question"], search.reserve["reasons"]
    if (
        search.is_brittle
        and BRITTLE_REASONS & set(reasons)
        and not search.has_only_soft_git_reasons(reasons)
        and not second_opinion.VERIFY_QUESTIONS
    ):
        raise search.give_up("skip_last_resort_for_brittle_high_difficulty")

    _shuffle_options(question)
    async with httpx.AsyncClient(timeout=30) as client:
        problem = await second_opinion.question_problem(
            client, question, search.context, search.reserve["author"],
            must_fit_topic=bool(second_opinion.TOPIC_REASONS & set(reasons)))
    if not problem and question.get("verified") is False and second_opinion.GIT_ANSWER_REASONS & set(reasons):
        problem = "doubtful answer that nobody could check"
    if problem:
        search.failures.append(f"[LLM] Last resort check failed problem={problem}")
        raise search.give_up("exhausted_provider_chain")

    provider, model = search.reserve["author"]
    logger.warning(
        "[LLM] LAST_RESORT_ACCEPT provider=%s model=%s strict_reasons=%s", provider, model, ",".join(reasons))
    return _with_acceptance(question, reasons, is_reserve=True)


def _with_acceptance(question: dict, reasons: list[str], *, is_reserve: bool) -> dict:
    question["accepted_via_last_resort"] = is_reserve
    question["validation_reasons_at_accept"] = list(reasons)
    return question


def _remap_explanation_letter(explanation: str, old_letter: str, new_letter: str) -> str:
    if not explanation or old_letter == new_letter:
        return explanation

    replacements = [
        (f"Option {old_letter}", f"Option {new_letter}"),
        (f"option {old_letter}", f"option {new_letter}"),
        (f"Choice {old_letter}", f"Choice {new_letter}"),
        (f"choice {old_letter}", f"choice {new_letter}"),
        (f"Answer {old_letter}", f"Answer {new_letter}"),
        (f"answer {old_letter}", f"answer {new_letter}"),
        (f"({old_letter})", f"({new_letter})"),
    ]

    for src, dst in replacements:
        explanation = explanation.replace(src, dst)

    return explanation


def _shuffle_options(q: dict) -> dict:
    letters = ["A", "B", "C", "D"]
    original_options = q["options"]
    original_correct = q["correct_answer"]

    pairs = list(original_options.items())
    random.shuffle(pairs)

    new_options = {}
    new_correct = None

    for new_letter, (old_letter, text) in zip(letters, pairs):
        new_options[new_letter] = text
        if old_letter == original_correct:
            new_correct = new_letter

    q["options"] = new_options
    q["correct_answer"] = new_correct
    q["explanation"] = _remap_explanation_letter(
        q.get("explanation", ""),
        original_correct,
        new_correct
    )

    return q
