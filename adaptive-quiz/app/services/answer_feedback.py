"""The sentence under an answer that says what comes next."""
from app.services.student_state import is_followup_origin


def _difficulty_label(diff: int) -> str:
    return {
        1: "very easy",
        2: "easy",
        3: "medium",
        4: "hard",
        5: "very hard",
    }.get(diff, "medium")


def build_narrative_bridge(
    is_correct: bool,
    current_topic: str,
    next_topic: str,
    next_mode: str,
    session_origin: str | None,
    current_difficulty: int,
    next_difficulty: int,
    consecutive_wrong: int,
    current_topic_mastery: float,
    next_topic_mastery: float,
) -> str:
    current_diff_label = _difficulty_label(current_difficulty)
    next_diff_label = _difficulty_label(next_difficulty)

    mode = (next_mode or "normal_practice").lower()

    def _topic_relation() -> str:
        if next_topic == current_topic:
            return "the same topic"
        return next_topic

    if is_followup_origin(session_origin):
        if is_correct:
            if next_topic == current_topic:
                if next_difficulty > current_difficulty:
                    return (
                        f"You are improving on {current_topic}, so this follow-up stays focused there "
                        f"and raises the challenge from {current_diff_label} to {next_diff_label}."
                    )
                return (
                    f"You answered correctly, and this follow-up keeps reinforcing {current_topic} "
                    f"so you can stabilise it through focused practice."
                )
            return (
                f"You answered correctly, and this follow-up now continues on {next_topic} "
                f"to keep reinforcing the same weak area from a slightly different angle."
            )

        if consecutive_wrong >= 2:
            return (
                f"This follow-up keeps the focus on {current_topic} because repeated errors suggest "
                f"the concept still needs steady, step-by-step reinforcement."
            )

        if next_topic != current_topic:
            return (
                f"This follow-up now shifts to {next_topic} to keep reinforcing the same area of weakness."
            )

        if next_difficulty < current_difficulty:
            return (
                f"This follow-up stays on {current_topic} and lowers the difficulty from "
                f"{current_diff_label} to {next_diff_label} so you can rebuild confidence."
            )

        return (
            f"This follow-up keeps the focus on {current_topic} so you can strengthen it before moving on."
        )

    if mode == "weakness_review":
        if is_correct:
            if next_topic == current_topic:
                if next_difficulty > current_difficulty:
                    return (
                        f"You are improving on {current_topic}, so weakness review keeps you there "
                        f"and raises the challenge from {current_diff_label} to {next_diff_label}."
                    )
                return (
                    f"You answered correctly, and weakness review keeps the focus on {current_topic} "
                    f"to stabilise it through guided repetition."
                )
            return (
                f"You answered correctly, and weakness review now rotates to {next_topic} "
                f"because it is another area that still needs reinforcement."
            )

        if consecutive_wrong >= 2:
            return (
                f"Weakness review is staying close to {current_topic} because repeated errors suggest "
                f"this concept still needs step-by-step support."
            )

        if next_topic != current_topic:
            return (
                f"This answer suggests {next_topic} also needs reinforcement, so weakness review rotates there next."
            )

        if next_difficulty < current_difficulty:
            return (
                f"Weakness review keeps you on {current_topic} and lowers the difficulty from "
                f"{current_diff_label} to {next_diff_label} to rebuild confidence."
            )

        return (
            f"Weakness review keeps the focus on {current_topic} so you can strengthen it before moving on."
        )

    if mode == "challenge":
        if is_correct:
            if next_topic != current_topic:
                return (
                    f"You handled {current_topic} well, so challenge mode now pushes you toward {next_topic}, "
                    f"one of your stronger areas, at a {next_diff_label} level."
                )
            if next_difficulty > current_difficulty:
                return (
                    f"You answered correctly, so challenge mode keeps you on {current_topic} "
                    f"and increases the difficulty from {current_diff_label} to {next_diff_label}."
                )
            return (
                f"You answered correctly, so challenge mode continues on {current_topic} "
                f"to stretch your understanding at a {next_diff_label} level."
            )

        if next_topic != current_topic:
            return (
                f"Even though that one was difficult, challenge mode keeps the session ambitious "
                f"by moving to {_topic_relation()}."
            )

        if next_difficulty < current_difficulty:
            return (
                f"Challenge mode is still pushing your stronger path, but it eases from "
                f"{current_diff_label} to {next_diff_label} so the stretch stays productive."
            )

        return (
            f"Challenge mode keeps the pressure on {current_topic} so you continue working at the edge of mastery."
        )

    # normal_practice / auto-resolved normal
    if is_correct:
        if next_topic != current_topic:
            if next_topic_mastery > 0.70:
                return f"Next: {next_topic}, to keep it fresh."
            if next_topic_mastery < 0.45:
                return f"Next: {next_topic}, because it still looks weaker."
            return f"Next: {next_topic}, a good place to grow."

        if next_difficulty > current_difficulty:
            return (
                f"You answered correctly, so normal practice keeps the focus on {current_topic} "
                f"and increases the challenge from {current_diff_label} to {next_diff_label}."
            )

        return (
            f"You answered correctly, so normal practice stays on {current_topic} "
            f"to consolidate it at a {next_diff_label} level."
        )

    if consecutive_wrong >= 2:
        return (
            f"Normal practice is slowing down around {current_topic} because repeated errors suggest "
            f"this concept needs more guided reinforcement before moving on."
        )

    if next_topic != current_topic:
        if next_topic_mastery > 0.70:
            return (
                f"Normal practice now shifts to {next_topic} as a spaced-review checkpoint, "
                f"so the session stays balanced instead of drilling one area too long."
            )
        if next_topic_mastery < 0.45:
            return (
                f"This answer suggests {next_topic} needs attention, so normal practice redirects there next."
            )
        return (
            f"Normal practice now moves to {next_topic} because it is the most useful next topic for progress."
        )

    if next_difficulty < current_difficulty:
        return (
            f"This concept still needs support, so normal practice stays on {current_topic} "
            f"and lowers the difficulty from {current_diff_label} to {next_diff_label}."
        )

    return (
        f"Normal practice keeps the focus on {current_topic} so you can strengthen it before the session moves on."
    )
