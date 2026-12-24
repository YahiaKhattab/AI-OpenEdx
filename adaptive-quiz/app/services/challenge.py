"""Challenge mode opens when the learner is strong enough."""
from app.services.adaptation import TARGET_BAND
from app.services.common import dedupe_keep_order
from app.services.student_state import mastery_label

CHALLENGE_READY_AVG_MASTERY = TARGET_BAND[0]
CHALLENGE_NOT_READY_ERROR = "challenge_not_ready"


def build_challenge_readiness(topic_mastery: dict, scoped_topics: list[str]) -> dict:
    normalized_topics = dedupe_keep_order([
        str(topic).strip()
        for topic in (scoped_topics or [])
        if str(topic).strip()
    ])
    if not normalized_topics:
        return {
            "ready": False,
            "scoped_topic_count": 0,
            "avg_mastery": 0.0,
            "proficient_topic_count": 0,
            "required_proficient_topics": 0,
        }

    scoped_scores = [
        float(topic_mastery.get(topic, 0.5))
        for topic in normalized_topics
    ]
    avg_mastery = sum(scoped_scores) / len(scoped_scores)
    proficient_topic_count = sum(
        1 for score in scoped_scores
        if mastery_label(score) in {"Proficient", "Mastered"}
    )
    required_proficient_topics = 1 if len(normalized_topics) == 1 else (len(normalized_topics) + 1) // 2

    if len(normalized_topics) == 1:
        ready = scoped_scores[0] >= CHALLENGE_READY_AVG_MASTERY
    else:
        ready = (
            avg_mastery >= CHALLENGE_READY_AVG_MASTERY
            and proficient_topic_count >= required_proficient_topics
        )

    return {
        "ready": ready,
        "scoped_topic_count": len(normalized_topics),
        "avg_mastery": round(avg_mastery, 4),
        "proficient_topic_count": proficient_topic_count,
        "required_proficient_topics": required_proficient_topics,
    }


def challenge_not_ready_response(readiness: dict) -> dict:
    return {
        "success": False,
        "error": CHALLENGE_NOT_READY_ERROR,
        "message": "Challenge mode is not available for this lecture yet.",
        "challenge_readiness": readiness,
    }
