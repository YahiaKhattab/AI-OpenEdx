"""Everything that has to be decided before the first question of a session.

A new lecture needs a few questions about the starting level first, so a session is planned twice:
by /session/start, and by /session/finalize once the starting level is known.
"""
import logging
from dataclasses import dataclass

from bson import ObjectId

from app.db.mongodb import get_db
from app.models.quiz import GenerateRequest, SessionFinalizeRequest
from app.services.adaptation import (
    is_content_diagnosed,
    make_content_key,
    select_next_topic,
    select_session_start_difficulty,
)
from app.services.challenge import build_challenge_readiness, challenge_not_ready_response
from app.services.common import dedupe_keep_order
from app.courses.csen603.git_challenge import apply_git_challenge_opening_guard
from app.services.lectures import get_content_source_version
from app.services.recovery import clear_recovery_state
from app.services.session_history import create_session_history
from app.services.student_state import (
    add_missing_topics,
    load_state,
    normalize_session_origin,
    save_state,
    set_session_followup_state,
)

logger = logging.getLogger(__name__)
MODES = {"auto", "normal_practice", "weakness_review", "challenge"}


async def selected_lectures(course_id: str, content_ids: list[str]) -> list[dict]:
    """The chosen lectures that exist and are switched on."""
    lectures = []
    for content_id in content_ids:
        if not ObjectId.is_valid(content_id):
            continue
        lecture = await get_db().course_content.find_one(
            {"_id": ObjectId(content_id), "course_id": course_id, "active": True})
        if lecture:
            lectures.append(lecture)
    return lectures


def lecture_topics(lectures: list[dict]) -> list[str]:
    return list(dict.fromkeys(topic for lecture in lectures for topic in lecture.get("topics", [])))


def needs_starting_level(state: dict, lecture: dict) -> bool:
    """True for a lecture that is new to this learner, or was changed since."""
    return not is_content_diagnosed(
        state, make_content_key(str(lecture["_id"]), get_content_source_version(lecture)))


def apply_focus_topics(
    resolved_topics: list[str],
    focus_topics: list[str] | None,
) -> tuple[list[str], list[str], str | None]:
    normalized_focus_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (focus_topics or [])
        if str(topic).strip()
    ])
    valid_focus_topics = [topic for topic in normalized_focus_topics if topic in resolved_topics][:2]
    if not valid_focus_topics:
        return resolved_topics, [], None

    return valid_focus_topics, valid_focus_topics, valid_focus_topics[0]


@dataclass
class SessionPlan:
    request: GenerateRequest | SessionFinalizeRequest
    lectures: list[dict]
    mode: str
    origin: str
    state: dict
    topics: list[str]
    focus_topics: list[str]
    focused_topic: str | None
    refusal: dict | None = None  # the reply when challenge mode is not open yet
    effective_mode: str = ""

    @property
    def source_text(self) -> str:
        return "".join("\n\n" + lecture.get("source_text", "") for lecture in self.lectures)

    def choose_start(self) -> None:
        """Pick the first topic and its difficulty, and note both in the learner's state."""
        state = self.state
        start_topic, self.effective_mode = select_next_topic(
            {topic: state["topic_mastery"].get(topic, 0.5) for topic in self.topics},
            mode=self.mode,
            recent_answers=state.get("recent_answers", []),
            total_answers=state.get("total_answers", 0),
        )
        topics = [start_topic] + [topic for topic in self.topics if topic != start_topic]

        state["current_session_mode"] = self.mode
        clear_recovery_state(state)
        set_session_followup_state(
            state=state,
            mode=self.mode,
            focus_topics=self.focus_topics,
            focused_topic=self.focused_topic,
            session_origin=self.origin,
        )
        self.topics, state["current_difficulty"] = apply_git_challenge_opening_guard(
            topics,
            difficulty=select_session_start_difficulty(state.get("topic_mastery", {}), topics, mode=self.mode),
            course_id=self.request.course_id,
            source_text=self.source_text,
            mode=self.mode,
        )
        state["session_topics"] = self.topics

    async def create_session(self) -> str:
        session_id = await create_session_history(
            student_id=self.request.student_id,
            course_id=self.request.course_id,
            session_topics=self.topics,
            mastery_before={topic: self.state["topic_mastery"].get(topic, 0.5) for topic in self.topics},
            start_difficulty=self.state["current_difficulty"],
            target_questions=self.request.question_count,
            selected_content_ids=self.request.content_ids,
            selected_content_titles=dedupe_keep_order([lecture.get("title", "") for lecture in self.lectures]),
            selected_mode=self.mode,
            session_origin=self.origin,
        )
        self.state["session_count"] = self.state.get("session_count", 0) + 1
        await save_state(self.state)
        return session_id


async def plan_session(
    req: GenerateRequest | SessionFinalizeRequest,
    lectures: list[dict],
    step: str,
) -> SessionPlan:
    mode = req.mode if req.mode in MODES else "normal_practice"
    all_topics = lecture_topics(lectures)
    topics, focus_topics, focused_topic = apply_focus_topics(all_topics, req.focus_topics)
    if focus_topics:
        logger.info("[SESSION] Focus topics applied topics=%s mode=%s", focus_topics, mode)
    elif req.focus_topics:
        logger.info("[SESSION] Focus topic unavailable requested=%s mode=%s", req.focus_topics, mode)

    state = await load_state(req.student_id, req.course_id, topics)
    add_missing_topics(state, [*topics, *all_topics])
    plan = SessionPlan(
        request=req,
        lectures=lectures,
        mode=mode,
        origin=normalize_session_origin(req.session_origin),
        state=state,
        topics=topics,
        focus_topics=focus_topics,
        focused_topic=focused_topic,
    )

    if mode == "challenge":
        readiness = build_challenge_readiness(topic_mastery=state["topic_mastery"], scoped_topics=all_topics)
        if not readiness["ready"]:
            await save_state(state)
            logger.info(
                "[CHALLENGE] Blocked %s course=%s topics=%s avg=%.3f proficient=%s/%s",
                step,
                req.course_id,
                len(all_topics),
                readiness["avg_mastery"],
                readiness["proficient_topic_count"],
                readiness["required_proficient_topics"],
            )
            plan.refusal = challenge_not_ready_response(readiness)
    return plan
