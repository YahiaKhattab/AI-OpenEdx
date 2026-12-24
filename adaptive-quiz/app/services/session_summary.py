"""What a learner sees after the last question: results per topic and what to do next."""
from datetime import datetime, timezone

from bson import ObjectId

from app.db.mongodb import get_db
from app.services.challenge import build_challenge_readiness
from app.services.common import dedupe_keep_order
from app.services.recovery import (
    RECOVERY_REASON_REPEATED,
    RECOVERY_REASON_THOUGHTFUL,
    normalize_recovery_time_context,
)
from app.services.student_state import is_followup_origin, normalize_session_origin

RECOVERY_REVIEW_PRESSURE_THRESHOLD = 1.0


def _compute_topic_session_stats(question_log: list[dict]) -> dict[str, dict]:
    stats: dict[str, dict] = {}

    for entry in question_log:
        if entry.get("is_recovery_step") or entry.get("counts_toward_session_score") is False:
            continue

        topic = entry.get("topic")
        if not topic:
            continue

        if topic not in stats:
            stats[topic] = {
                "attempts": 0,
                "correct": 0,
                "wrong": 0,
                "total_time_spent_ms": 0,
                "accuracy": 0.0,
                "avg_time_spent_ms": 0,
            }

        stats[topic]["attempts"] += 1
        stats[topic]["total_time_spent_ms"] += int(entry.get("time_spent_ms", 0) or 0)

        if entry.get("is_correct"):
            stats[topic]["correct"] += 1
        else:
            stats[topic]["wrong"] += 1

    for topic, s in stats.items():
        attempts = s["attempts"]
        s["accuracy"] = round(s["correct"] / attempts, 4) if attempts > 0 else 0.0
        s["avg_time_spent_ms"] = int(s["total_time_spent_ms"] / attempts) if attempts > 0 else 0

    return stats


def _compute_topic_review_pressure(question_log: list[dict]) -> dict[str, dict]:
    pressure_by_topic: dict[str, dict] = {}

    for entry in question_log:
        topic = (
            str(entry.get("recovery_for_topic") or "").strip()
            if entry.get("is_recovery_step")
            else str(entry.get("topic") or "").strip()
        )
        if not topic:
            continue

        topic_pressure = pressure_by_topic.setdefault(topic, {
            "pressure": 0.0,
            "recovery_attempted": False,
            "recovery_successes": 0,
            "recovery_failures": 0,
            "weak_events": 0,
        })

        if entry.get("is_recovery_step"):
            topic_pressure["recovery_attempted"] = True
            if entry.get("is_correct"):
                topic_pressure["recovery_successes"] += 1
                topic_pressure["pressure"] = max(0.0, topic_pressure["pressure"] - 1.0)
            else:
                topic_pressure["recovery_failures"] += 1
                topic_pressure["pressure"] += 1.0
            continue

        if entry.get("is_correct"):
            continue

        base_pressure = 1.0
        if normalize_recovery_time_context(entry.get("time_context")) == "thinking":
            base_pressure += 0.25
        if entry.get("recovery_trigger_reason") == RECOVERY_REASON_REPEATED:
            base_pressure += 0.5
        elif entry.get("recovery_trigger_reason") == RECOVERY_REASON_THOUGHTFUL:
            base_pressure += 0.25

        topic_pressure["pressure"] += base_pressure
        topic_pressure["weak_events"] += 1

    for topic_data in pressure_by_topic.values():
        topic_data["pressure"] = round(max(0.0, topic_data["pressure"]), 4)

    return pressure_by_topic


def _select_recommended_review_topics(
    topic_session_stats: dict[str, dict],
    review_pressure_by_topic: dict[str, dict] | None = None,
    max_topics: int = 2,
) -> list[str]:
    review_pressure_by_topic = review_pressure_by_topic or {}
    all_topics = set(topic_session_stats) | set(review_pressure_by_topic)
    if not all_topics:
        return []

    review_candidates = []
    for topic in all_topics:
        stats = topic_session_stats.get(topic, {})
        pressure = (review_pressure_by_topic.get(topic) or {}).get("pressure", 0.0)
        recovery_failures = (review_pressure_by_topic.get(topic) or {}).get("recovery_failures", 0)
        multiple_weak_signals = (
            stats.get("wrong", 0) >= 2
            or (stats.get("attempts", 0) >= 2 and stats.get("accuracy", 1.0) < 0.6)
            or recovery_failures >= 1
        )
        isolated_weak_signal = stats.get("wrong", 0) >= 1 or pressure >= RECOVERY_REVIEW_PRESSURE_THRESHOLD

        if (
            pressure >= 1.5
            or (pressure >= RECOVERY_REVIEW_PRESSURE_THRESHOLD and isolated_weak_signal)
            or (multiple_weak_signals and pressure >= 0.75)
        ):
            review_candidates.append(topic)

    ranked = sorted(
        review_candidates,
        key=lambda topic: (
            -float((review_pressure_by_topic.get(topic) or {}).get("pressure", 0.0)),
            topic_session_stats.get(topic, {}).get("accuracy", 1.0),
            -topic_session_stats.get(topic, {}).get("wrong", 0),
            -topic_session_stats.get(topic, {}).get("attempts", 0),
            -topic_session_stats.get(topic, {}).get("avg_time_spent_ms", 0),
            topic,
        ),
    )
    return ranked[:max(0, max_topics)]


def _get_practiced_topics_from_doc(doc: dict) -> list[str]:
    practiced_topics = dedupe_keep_order([
        str(entry.get("topic", "")).strip()
        for entry in (doc.get("question_log") or [])
        if str(entry.get("topic", "")).strip()
    ])
    if practiced_topics:
        return practiced_topics

    return dedupe_keep_order([
        str(topic).strip()
        for topic in (doc.get("practiced_topics") or [])
        if str(topic).strip()
    ])


def _build_followup_topic_mastery_summaries(doc: dict, topic_mastery_after: dict) -> list[dict]:
    if not is_followup_origin(doc.get("session_origin")):
        return []

    topic_mastery_before = doc.get("topic_mastery_before", {}) or {}
    summaries: list[dict] = []

    for topic in _get_practiced_topics_from_doc(doc)[:2]:
        if topic not in topic_mastery_before or topic not in topic_mastery_after:
            continue

        before = float(topic_mastery_before[topic])
        after = float(topic_mastery_after[topic])
        summaries.append({
            "topic": topic,
            "mastery_before": round(before, 4),
            "mastery_after": round(after, 4),
            "mastery_delta": round(after - before, 4),
        })

    return summaries


def _join_topics(topics: list[str]) -> str:
    if not topics:
        return ""
    if len(topics) == 1:
        return topics[0]
    if len(topics) == 2:
        return f"{topics[0]} and {topics[1]}"
    return ", ".join(topics[:-1]) + f", and {topics[-1]}"


def _make_recommendation_payload(code: str, title: str, text: str) -> dict[str, str]:
    return {
        "code": code,
        "title": title,
        "text": text,
        "legacy_text": text,
    }


async def _get_selected_scope_topics(doc: dict) -> list[str]:
    db = get_db()
    selected_content_ids = doc.get("selected_content_ids", []) or []
    course_id = doc.get("course_id")

    if selected_content_ids and course_id:
        object_ids = []
        for content_id in selected_content_ids:
            try:
                object_ids.append(ObjectId(content_id))
            except Exception:
                continue

        if object_ids:
            content_docs = await db.course_content.find({
                "_id": {"$in": object_ids},
                "course_id": course_id,
            }).to_list(length=len(object_ids))

            scoped_topics: list[str] = []
            for item in content_docs:
                scoped_topics.extend(item.get("topics", []) or [])

            deduped_topics = dedupe_keep_order([
                str(topic).strip()
                for topic in scoped_topics
                if str(topic).strip()
            ])
            if deduped_topics:
                return deduped_topics

    fallback_topics = doc.get("session_topics") or doc.get("practiced_topics") or []
    return dedupe_keep_order([
        str(topic).strip()
        for topic in fallback_topics
        if str(topic).strip()
    ])


def _build_session_recommendation(
    *,
    accuracy: float,
    review_topics: list[str] | None,
    strongest_topic: str | None,
    selected_mode: str | None,
    session_origin: str | None,
    followup_topics: list[str] | None = None,
    scoped_topics: list[str] | None = None,
    topic_session_stats: dict[str, dict] | None = None,
    review_pressure_by_topic: dict[str, dict] | None = None,
    challenge_ready: bool = False,
    challenge_scope_topic_count: int = 0,
) -> dict[str, str] | None:
    normalized_review_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (review_topics or [])
        if str(topic).strip()
    ])
    followup_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (followup_topics or [])
        if str(topic).strip()
    ])
    scoped_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (scoped_topics or [])
        if str(topic).strip()
    ])
    topic_session_stats = topic_session_stats or {}
    review_pressure_by_topic = review_pressure_by_topic or {}

    normalized_mode = str(selected_mode or "").strip().lower() or "normal_practice"
    is_followup = is_followup_origin(session_origin)
    is_challenge = normalized_mode == "challenge"
    is_weakness_review = normalized_mode == "weakness_review"

    practiced_topic_count = max(len(topic_session_stats), len(scoped_topics))
    poor_topics: list[str] = []
    recovery_failures_total = 0

    for topic, stats in topic_session_stats.items():
        pressure = review_pressure_by_topic.get(topic, {}) or {}
        recovery_failures = int(pressure.get("recovery_failures", 0) or 0)
        recovery_failures_total += recovery_failures
        if (
            stats.get("wrong", 0) >= 2
            or stats.get("accuracy", 1.0) < 0.6
            or float(pressure.get("pressure", 0.0) or 0.0) >= 1.5
            or recovery_failures >= 1
        ):
            poor_topics.append(topic)

    focus_topics = (followup_topics or normalized_review_topics)[:2] if is_followup else normalized_review_topics[:2]
    focus_topic_text = _join_topics(focus_topics)
    primary_focus_topic = focus_topics[0] if focus_topics else None
    primary_focus_stats = topic_session_stats.get(primary_focus_topic or "", {})
    primary_focus_pressure = review_pressure_by_topic.get(primary_focus_topic or "", {}) or {}
    primary_focus_failures = int(primary_focus_pressure.get("recovery_failures", 0) or 0)
    primary_focus_successes = int(primary_focus_pressure.get("recovery_successes", 0) or 0)
    primary_focus_pressure_value = float(primary_focus_pressure.get("pressure", 0.0) or 0.0)

    broad_topic_threshold = 2 if practiced_topic_count <= 2 else (practiced_topic_count + 1) // 2
    broad_weakness = (
        len(poor_topics) >= 2
        and (
            accuracy < 0.6
            or len(poor_topics) >= broad_topic_threshold
            or len(normalized_review_topics) >= broad_topic_threshold
            or recovery_failures_total >= 2
        )
    )
    isolated_recovery_stabilized = (
        len(focus_topics) == 1
        and primary_focus_successes >= 1
        and primary_focus_failures == 0
        and accuracy >= 0.6
        and primary_focus_pressure_value < 1.5
    )
    focused_followup_justified = bool(focus_topics) and not broad_weakness and not isolated_recovery_stabilized
    strong_session = accuracy >= 0.8
    no_repair_signal = not normalized_review_topics and not poor_topics
    challenge_recommendable = challenge_ready and strong_session and no_repair_signal and not is_challenge

    if is_challenge:
        if broad_weakness or accuracy < 0.55:
            topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
            return _make_recommendation_payload(
                "revisit_lecture_content",
                "Recommended next step: Revisit this lecture first",
                (
                    f"This challenge exposed gaps across {topic_text}, so revisiting the lecture before another quiz is the best next step."
                ) if topic_text else
                "This challenge exposed broader gaps in this lecture, so revisiting the lecture before another quiz is the best next step."
            )
        if focused_followup_justified and focus_topic_text:
            return _make_recommendation_payload(
                "focused_follow_up",
                "Recommended next step: Do a focused follow-up",
                f"Challenge mode exposed the most difficulty in {focus_topic_text}, so a short targeted follow-up there is the best next step."
            )
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            "You handled this challenge well, so returning to normal practice is the best next step to keep building breadth."
        )

    if is_followup:
        if broad_weakness or accuracy < 0.55:
            if (
                focused_followup_justified
                and len(focus_topics) == 1
                and (primary_focus_pressure_value >= 1.5 or primary_focus_failures >= 1 or primary_focus_stats.get("wrong", 0) >= 2)
            ):
                return _make_recommendation_payload(
                    "focused_follow_up",
                    "Recommended next step: Do a focused follow-up",
                    f"{focus_topic_text} still needs concentrated work, so one more short focused follow-up there is the best next step."
                )
            topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
            return _make_recommendation_payload(
                "revisit_lecture_content",
                "Recommended next step: Revisit this lecture first",
                (
                    f"This follow-up still showed gaps across {topic_text}, so rereading the lecture before another quiz will help more than repeating the same practice loop."
                ) if topic_text else
                "This follow-up still showed broader gaps, so rereading the lecture before another quiz will help more than repeating the same practice loop."
            )
        if challenge_recommendable:
            return _make_recommendation_payload(
                "try_challenge_mode",
                "Recommended next step: Try challenge mode",
                "This follow-up was strong, and challenge mode is unlocked for this lecture scope, so a more demanding session is the best next step."
            )
        if focused_followup_justified and len(focus_topics) == 1 and accuracy < 0.75 and (
            primary_focus_pressure_value >= 1.5 or primary_focus_failures >= 1 or primary_focus_stats.get("wrong", 0) >= 2
        ):
            return _make_recommendation_payload(
                "focused_follow_up",
                "Recommended next step: Do a focused follow-up",
                f"{focus_topic_text} still needs a little more reinforcement, so a short focused follow-up there is the best next step."
            )
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            "This follow-up showed steadier performance, so returning to normal practice is the best next step."
        )

    if is_weakness_review:
        if broad_weakness:
            topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
            return _make_recommendation_payload(
                "revisit_lecture_content",
                "Recommended next step: Revisit this lecture first",
                (
                    f"Your mistakes were spread across {topic_text}, so revisiting the lecture before another quiz will help more than pushing further right now."
                ) if topic_text else
                "Your mistakes were spread across several topics, so revisiting the lecture before another quiz will help more than pushing further right now."
            )
        if focused_followup_justified and focus_topic_text:
            return _make_recommendation_payload(
                "focused_follow_up",
                "Recommended next step: Do a focused follow-up",
                f"{focus_topic_text} still needs concentrated reinforcement, so a short focused follow-up there is the best next step."
            )
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            "You stabilized this weak area without one dominant repair signal, so returning to normal practice is the best next step."
        )

    if broad_weakness:
        topic_text = _join_topics(normalized_review_topics[:2] or poor_topics[:2])
        return _make_recommendation_payload(
            "revisit_lecture_content",
            "Recommended next step: Revisit this lecture first",
            (
                f"Your mistakes were spread across {topic_text}, so rereading the lecture before another quiz will likely help more than jumping straight into more questions."
            ) if topic_text else
            "Your mistakes were spread across several topics, so rereading the lecture before another quiz will likely help more than jumping straight into more questions."
        )

    if focused_followup_justified and focus_topic_text:
        return _make_recommendation_payload(
            "focused_follow_up",
            "Recommended next step: Do a focused follow-up",
            (
                f"You struggled most with {focus_topic_text}, so a short targeted follow-up there will help more than switching topics now."
            ) if len(focus_topics) == 1 else
            f"You struggled most with {focus_topic_text}, so a short targeted follow-up on those topics is the best next step."
        )

    if challenge_recommendable:
        return _make_recommendation_payload(
            "try_challenge_mode",
            "Recommended next step: Try challenge mode",
            "Your performance in this lecture is strong and stable enough to try a more demanding practice path."
        )

    if strong_session and strongest_topic:
        return _make_recommendation_payload(
            "continue_normal_practice",
            "Recommended next step: Continue normal practice",
            f"You are improving without one dominant weak topic, so another normal session is the best way to keep building momentum from {strongest_topic}."
        )

    return _make_recommendation_payload(
        "continue_normal_practice",
        "Recommended next step: Continue normal practice",
        "You are improving without one dominant weak topic, so another normal session is the best way to keep building momentum."
    )


async def _build_content_mastery_summaries(doc: dict, topic_mastery_after: dict) -> list[dict]:
    db = get_db()

    selected_content_ids = doc.get("selected_content_ids", [])
    selected_content_titles = doc.get("selected_content_titles", [])
    course_id = doc.get("course_id")
    topic_mastery_before = doc.get("topic_mastery_before", {}) or {}

    if not selected_content_ids or not course_id:
        return []

    title_by_id = {}
    for idx, content_id in enumerate(selected_content_ids):
        if idx < len(selected_content_titles):
            title_by_id[content_id] = selected_content_titles[idx]

    object_ids = []
    for content_id in selected_content_ids:
        try:
            object_ids.append(ObjectId(content_id))
        except Exception:
            continue

    docs_by_id = {}
    if object_ids:
        content_docs = await db.course_content.find({
            "_id": {"$in": object_ids},
            "course_id": course_id,
        }).to_list(length=len(object_ids))
        docs_by_id = {str(item["_id"]): item for item in content_docs}

    summaries = []
    for content_id in selected_content_ids:
        content_doc = docs_by_id.get(content_id)
        topics = content_doc.get("topics", []) if content_doc else []
        matched_topics = [
            topic for topic in topics
            if topic in topic_mastery_before and topic in topic_mastery_after
        ]

        if not matched_topics:
            continue

        avg_before = sum(topic_mastery_before[topic] for topic in matched_topics) / len(matched_topics)
        avg_after = sum(topic_mastery_after[topic] for topic in matched_topics) / len(matched_topics)

        summaries.append({
            "content_id": content_id,
            "title": (
                (content_doc or {}).get("title")
                or title_by_id.get(content_id)
                or "Selected Lecture"
            ),
            "avg_mastery_before": round(avg_before, 4),
            "avg_mastery_after": round(avg_after, 4),
            "mastery_delta": round(avg_after - avg_before, 4),
            "topic_count": len(matched_topics),
        })

    return summaries


def _build_focused_topic_mastery_summary(doc: dict, topic_mastery_after: dict) -> dict | None:
    summaries = _build_followup_topic_mastery_summaries(doc, topic_mastery_after)
    if len(summaries) != 1:
        return None
    return summaries[0]


async def finalize_session_history(session_id: str, topic_mastery_after: dict) -> dict:
    db = get_db()
    doc = await db.student_session_history.find_one({"session_id": session_id})
    if not doc:
        return {}

    questions_answered = doc.get("questions_answered", 0)
    correct_answers = doc.get("correct_answers", 0)
    total_time_spent_ms = doc.get("total_time_spent_ms", 0)

    accuracy = (correct_answers / questions_answered) if questions_answered > 0 else 0.0
    avg_time = int(total_time_spent_ms / questions_answered) if questions_answered > 0 else 0

    question_log = doc.get("question_log", [])
    practiced_topics = _get_practiced_topics_from_doc(doc)

    lectures_practised_count = len(doc.get("selected_content_ids", []) or [])
    topics_practised_count = len(practiced_topics)
    content_mastery_summaries = await _build_content_mastery_summaries(doc, topic_mastery_after)
    followup_topic_mastery_summaries = _build_followup_topic_mastery_summaries(doc, topic_mastery_after)
    focused_topic_mastery_summary = _build_focused_topic_mastery_summary(doc, topic_mastery_after)
    followup_topics_practised = [summary["topic"] for summary in followup_topic_mastery_summaries]
    scoped_topics = await _get_selected_scope_topics(doc)
    challenge_readiness = build_challenge_readiness(topic_mastery_after, scoped_topics)

    topic_session_stats = _compute_topic_session_stats(question_log)
    review_pressure_by_topic = _compute_topic_review_pressure(question_log)

    weakest_topic = None
    strongest_topic = None
    recommended_review_topics: list[str] = []

    if topic_session_stats:
        # strongest = best session-local performance, preferring more evidence
        strongest_topic = max(
            topic_session_stats,
            key=lambda t: (
                topic_session_stats[t]["accuracy"],
                topic_session_stats[t]["attempts"],
                -topic_session_stats[t]["avg_time_spent_ms"],
            )
        )

        recommended_review_topics = _select_recommended_review_topics(
            topic_session_stats,
            review_pressure_by_topic=review_pressure_by_topic,
        )
        if recommended_review_topics:
            weakest_topic = recommended_review_topics[0]

    recommended_review_topic = weakest_topic

    recommendation_payload = _build_session_recommendation(
        accuracy=accuracy,
        review_topics=recommended_review_topics,
        strongest_topic=strongest_topic,
        selected_mode=doc.get("selected_mode"),
        session_origin=doc.get("session_origin"),
        followup_topics=followup_topics_practised,
        scoped_topics=scoped_topics,
        topic_session_stats=topic_session_stats,
        review_pressure_by_topic=review_pressure_by_topic,
        challenge_ready=bool(challenge_readiness.get("ready")),
        challenge_scope_topic_count=int(challenge_readiness.get("scoped_topic_count", 0) or 0),
    )
    recommendation = (recommendation_payload or {}).get("legacy_text")

    ended_at = datetime.now(timezone.utc).isoformat()

    await db.student_session_history.update_one(
        {"session_id": session_id},
        {
            "$set": {
                "ended_at": ended_at,
                "accuracy": accuracy,
                "avg_time_spent_ms": avg_time,
                "topic_mastery_after": topic_mastery_after,
                "practiced_topics": practiced_topics,
                "lectures_practised_count": lectures_practised_count,
                "topics_practised_count": topics_practised_count,
                "content_mastery_summaries": content_mastery_summaries,
                "focused_topic_mastery_summary": focused_topic_mastery_summary,
                "followup_topics_practised": followup_topics_practised,
                "followup_topic_mastery_summaries": followup_topic_mastery_summaries,
                "weakest_topic_this_session": weakest_topic,
                "strongest_topic_this_session": strongest_topic,
                "recommended_review_topic": recommended_review_topic,
                "recommended_review_topics": recommended_review_topics,
                "recommendation": recommendation,
                "recommendation_code": (recommendation_payload or {}).get("code"),
                "recommendation_title": (recommendation_payload or {}).get("title"),
                "recommendation_text": (recommendation_payload or {}).get("text"),
                "review_pressure_by_topic": review_pressure_by_topic,
            }
        }
    )

    return {
        "ended_at": ended_at,
        "accuracy": accuracy,
        "avg_time_spent_ms": avg_time,
        "practiced_topics": practiced_topics,
        "lectures_practised_count": lectures_practised_count,
        "topics_practised_count": topics_practised_count,
        "content_mastery_summaries": content_mastery_summaries,
        "focused_topic_mastery_summary": focused_topic_mastery_summary,
        "followup_topics_practised": followup_topics_practised,
        "followup_topic_mastery_summaries": followup_topic_mastery_summaries,
        "weakest_topic_this_session": weakest_topic,
        "strongest_topic_this_session": strongest_topic,
        "recommended_review_topic": recommended_review_topic,
        "recommended_review_topics": recommended_review_topics,
        "selected_content_ids": doc.get("selected_content_ids", []),
        "course_id": doc.get("course_id"),
        "recommendation": recommendation,
        "recommendation_code": (recommendation_payload or {}).get("code"),
        "recommendation_title": (recommendation_payload or {}).get("title"),
        "recommendation_text": (recommendation_payload or {}).get("text"),
        "session_origin": normalize_session_origin(doc.get("session_origin")),
    }
