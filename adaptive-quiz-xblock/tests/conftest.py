"""Runs the real XBlock class with a fake Open edX runtime and a fake backend."""
import json
from unittest.mock import Mock

import pytest
from xblock.field_data import DictFieldData

from quiz.quiz import AdaptiveQuizXBlock


class FakeBackend:
    """Answers the XBlock's calls to the quiz backend and records them."""

    def __init__(self):
        self.calls = []
        self.questions = 0
        self.submit_reply = None

    def question(self, payload):
        self.questions += 1
        return {"question": f"Question {self.questions}?", "options": {"A": "1", "B": "2", "C": "3", "D": "4"},
                "correct_answer": "B", "explanation": "Because B.",
                "topic": payload["topic"], "difficulty": payload["difficulty"]}

    def __call__(self, path, method="POST", payload=None, **_):
        name = path.removeprefix("/api/quiz/")
        self.calls.append((name, payload))
        if name == "session/start":
            return {"session_id": "s1", "topics": ["Recursion", "Sorting"], "current_difficulty": 2,
                    "resolved_source_text": "text"}
        if name in ("generate", "support/similar"):
            return self.question(payload)
        if name == "session/resume":
            return {"success": True, "session_id": "s1", "topics": ["Recursion"], "max_questions": 3,
                    "question": self.question({"topic": "Recursion", "difficulty": 2})}
        if name == "session/finalize":
            return {"success": True, "session_id": "s1", "topics": ["Recursion"], "resolved_source_text": "text"}
        if name == "diagnostic/generate":
            return {"success": True, "topic": "Recursion",
                    "question": self.question({"topic": "Recursion", "difficulty": 2})}
        if name == "support/recovery/practice":
            return {"success": True, "question": self.question(payload)}
        if name == "submit":
            return self.submit_reply or {
                "is_correct": payload["selected_answer"] == payload["correct_answer"],
                "next_topic": "Sorting", "next_difficulty": 4, "updated_mastery": 0.5}
        if name == "support/explain":
            return {"simpler_explanation": "Simple."}
        return {"success": True}

    def last(self, name):
        return next(payload for called, payload in reversed(self.calls) if called == name)


@pytest.fixture
def backend():
    return FakeBackend()


@pytest.fixture
def block(backend):
    runtime = Mock(anonymous_student_id="anon")
    # Studio, with someone who may edit the course. Tests about access replace this.
    services = {"studio_user_permissions": Mock(can_write=lambda course: True)}
    runtime.service = lambda _, name: services.get(name)
    xblock = AdaptiveQuizXBlock(runtime, DictFieldData({}), Mock())
    xblock._api = backend
    return xblock


@pytest.fixture
def call(block):
    """Call a handler the way the browser does."""
    def _call(handler, **data):
        request = Mock(method="POST", body=json.dumps(data).encode())
        return json.loads(getattr(block, handler)(request).body)
    return _call
