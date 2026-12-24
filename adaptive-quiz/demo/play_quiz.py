"""Plays one quiz through the API and prints how the level changes.

The learner is made up: knows only the basics of merge sort at first, reads about it, and then gets everything right.
It adds a course called DEMO to the database that the backend uses.

    python -m demo.play_quiz
"""
import os
import sys
import time

import httpx

from app.config import BACKEND_SECRET
from demo.lecture import COURSE, TEXT, TITLE, TOPICS

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8100")
QUESTIONS = 6
NEW_TOPIC = TOPICS[1]

api = httpx.Client(base_url=f"{BACKEND_URL}/api/quiz", timeout=60, headers={"X-Backend-Secret": BACKEND_SECRET})
learner = {"student_id": f"demo-{int(time.time())}", "course_id": COURSE["course_id"]}


def call(method: str, path: str, **data) -> dict:
    """One request. Asks again while a question is still being prepared, like the quiz page does."""
    for _ in range(10):
        reply = api.request(method, path, **({"json": data} if data else {}))
        if reply.is_error:
            sys.exit(f"{method} {path} failed with {reply.status_code}: {reply.text[:300]}")
        if not reply.json().get("still_preparing"):
            return reply.json()
    sys.exit(f"{path} did not get a question.")


def find_lecture() -> str:
    def current():
        return next((item for item in call("GET", f"/content/{COURSE['course_id']}")["items"] if item["title"] == TITLE), None)
    if not current():
        call("POST", "/content/add", **COURSE, week=1, content_type="lecture", title=TITLE, topics=TOPICS, source_text=TEXT)
    return current()["id"]


def find_starting_level(lecture: dict) -> dict:
    results = []
    for index in range(lecture["diagnostic_target_questions"]):
        question = call("POST", "/diagnostic/generate", **learner, question_index=index, topics=lecture["topics"],
                        source_text=TEXT, results_so_far=results,
                        target_questions=lecture["diagnostic_target_questions"])["question"]
        results.append({"topic": question["topic"], "difficulty": question["difficulty"], "time_ms": 9000,
                        "correct": question["topic"] != NEW_TOPIC or question["difficulty"] <= 2})
    return call("POST", "/diagnostic/complete", **learner, content_id=lecture["content_id"], source_version=lecture["source_version"],
                topics=lecture["topics"], results=results)["topic_masteries"]


def main() -> None:
    lecture_id = find_lecture()
    chosen = {"content_ids": [lecture_id], "question_count": QUESTIONS}
    start = call("POST", "/session/start", **learner, **chosen, topic="", source_text="", mode="normal_practice")
    levels = find_starting_level(start["diagnostic_items"][0])
    print("Starting level:", ", ".join(f"{topic} {level:.0%}" for topic, level in levels.items()), "\n")

    session = call("POST", "/session/finalize", **learner, **chosen)
    following = {"topic": session["topics"][0], "difficulty": session["current_difficulty"]}
    for number in range(1, QUESTIONS + 1):
        question = call("POST", "/generate", **learner, **following, source_text=TEXT, session_id=session["session_id"])
        result = call("POST", "/submit", **learner, session_id=session["session_id"], question_id=question["question"][:80],
                      question_text=question["question"], options=question["options"], explanation=question["explanation"],
                      selected_answer=question["correct_answer"], correct_answer=question["correct_answer"], topic=question["topic"],
                      difficulty=question["difficulty"], time_spent_ms=15000, confidence="medium")
        print(f"{number}. {question['topic']}, difficulty {question['difficulty']}: {question['question']}")
        print(f"   {'Right' if result['is_correct'] else 'Wrong'}. Level in this topic is now {result['updated_mastery']:.0%}.")
        following = {"topic": result["next_topic"], "difficulty": result["next_difficulty"]}

    if not result["session_complete"]:
        sys.exit("The session did not finish.")
    print("\nFinished. Advice for the learner:", result["recommendation_text"])


if __name__ == "__main__":
    main()
