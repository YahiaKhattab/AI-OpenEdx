"""Stands in for an AI provider: free, offline, and always the same.

It only knows the questions in demo/lecture.py. Start it with: uvicorn demo.fake_ai:app --port 9009
"""
import json
import re
from collections import Counter

from fastapi import FastAPI, HTTPException, Request

from demo.lecture import COURSE, QUESTIONS, TITLE, TOPICS

app = FastAPI(title="Demo AI")
_times_given: Counter = Counter()


def _write_question(topic: str, difficulty: int) -> dict:
    """The question closest to the wanted level that was given least often."""
    known = [item for item in QUESTIONS if item["topic"] == topic]
    if not known:
        raise HTTPException(status_code=400, detail="The demo AI only knows the demo lecture.")
    item = min(known, key=lambda item: (_times_given[item["question"]], abs(item["level"] - difficulty)))
    _times_given[item["question"]] += 1
    place = QUESTIONS.index(item) % 4  # so that the right answer is not always A
    texts = item["wrong"][:place] + [item["right"]] + item["wrong"][place:]
    return {"question": item["question"], "options": dict(zip("ABCD", texts)), "correct_answer": "ABCD"[place],
            "explanation": item["explanation"], "topic": topic, "difficulty": difficulty}


def _check_question(prompt: str) -> dict:
    """Answers from the question list, not from the key that the backend holds."""
    right = next((item["right"] for item in QUESTIONS if item["question"] in prompt), None)
    letter = next((letter for letter, text in re.findall(r"^([A-D])\) (.+)$", prompt, re.M) if text == right), "none")
    return {"answer": letter, "also_correct": [], "supported": right is not None, "about_topic": right is not None}


def _reply(prompt: str) -> str:
    if "You check quiz questions" in prompt:
        return json.dumps(_check_question(prompt))
    if "suggested_title" in prompt:
        return json.dumps({"course_name": COURSE["course_name"], "suggested_title": TITLE, "suggested_week": 1,
                           "topics": TOPICS, "summary": "How to search a sorted list and how to sort one."})
    topic = re.search(r"^- Topic: (.+)$", prompt, re.M)
    difficulty = re.search(r'"difficulty": (\d)', prompt)
    if topic and difficulty:
        return json.dumps(_write_question(topic[1].strip(), int(difficulty[1])))
    return next((item["explanation"] for item in QUESTIONS if item["question"] in prompt), "This is the demo AI.")


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    return {"choices": [{"message": {"role": "assistant", "content": _reply(body["messages"][-1]["content"])}}]}
