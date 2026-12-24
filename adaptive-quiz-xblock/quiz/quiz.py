"""
AdaptiveQuizXBlock
Calls the FastAPI backend for all adaptive logic.
XBlock fields store only rendering/session state (never adaptive state).
All mastery, IRT, and difficulty live in MongoDB via the FastAPI backend.
"""

import functools
import json
import logging
import requests
from importlib.resources import files
from urllib.parse import quote, urlencode
from uuid import uuid4

from xblock.core import XBlock
from xblock.fields import Scope, Integer, String, Boolean, Dict
from xblock.fragment import Fragment

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Default FastAPI backend URL — can override in Studio
# ---------------------------------------------------------------------------
# The LMS calls this address from inside its container, where "localhost" is the
# container itself. host.docker.internal is the computer that runs Docker Desktop.
DEFAULT_BACKEND_URL = "http://host.docker.internal:8100"

# Open edX's web server gives up on a request after about 60 seconds. The backend answers sooner:
# with the question, or with "still preparing", and then the page asks again.
QUESTION_GENERATE_TIMEOUT = 50
DIAGNOSTIC_GENERATE_TIMEOUT = 50
PARSE_TIMEOUT = 50
STILL_PREPARING = {"success": False, "still_preparing": True}
SIMILAR_QUESTION_TIMEOUT = 120
SESSION_START_TIMEOUT = 60
ANSWER_SUBMIT_TIMEOUT = 45
CONCEPT_BRIDGE_TIMEOUT = 45

# Never sent to the browser until the learner has answered.
ANSWER_FIELDS = ("correct_answer", "explanation")
# What a student may choose in the quiz settings. The first value is the default.
LEARNER_SETTINGS = {
    "answer_mode": ("check", "instant"),
    "ask_confidence": (True, False),
    "appearance": ("auto", "light", "dark"),
}
ANSWER_FIRST = {"success": False, "error": "Please answer the question first."}
# Open edX's name for "this person is staff in this course".
USER_IS_STAFF = "edx-platform.user_is_staff"


def author_only(handler):
    """Refuse people who may not edit the course. Every handler has an address that anyone can call."""
    @functools.wraps(handler)
    def guarded(self, data, suffix=""):
        if not self._may_author():
            log.warning("Refused author action %s", handler.__name__)
            return {"success": False, "error": "Only course staff can do this."}
        return handler(self, data, suffix)
    return guarded


@XBlock.wants("user")
@XBlock.wants("studio_user_permissions")
@XBlock.wants("settings")
class AdaptiveQuizXBlock(XBlock):
    """
    AI-Powered Adaptive Quiz XBlock.

    Instructor-configurable fields (set in Studio):
      - display_name
      - course_id       (logical course identifier sent to backend)
      - backend_url     (FastAPI server base URL)
      - max_questions   (session length)

    Per-student session fields (Scope.user_state):
      - questions_seen  (count this session)
      - session_score   (correct answers this session)
      - session_active  (whether a session is in progress)
      - current_topic   (topic of current question)
      - current_difficulty
      - current_question_json  (serialized question dict)
      - session_topics  (topics available this session, serialized JSON list)
      - session_source_text    (source text chosen for this session)
    """

    # Where the site's administrator keeps this block's private settings (tutor-plugin/adaptivequiz.yml).
    block_settings_key = "adaptivequiz"

    # ------------------------------------------------------------------ #
    # Instructor-facing fields (Scope.settings = editable in Studio)      #
    # ------------------------------------------------------------------ #
    display_name = String(
        display_name="Display Name",
        default="Adaptive Quiz",
        scope=Scope.settings,
        help="Name shown to students above the quiz block.",
    )

    course_id = String(
        display_name="Course ID",
        default="demo_course_01",
        scope=Scope.settings,
help="Default fallback course identifier used if no learner-selected course is active.",
    )

    backend_url = String(
        display_name="Backend URL",
        default=DEFAULT_BACKEND_URL,
        scope=Scope.settings,
        help="Only used when the site's administrator has not set an address for the quiz backend.",
    )

    max_questions = Integer(
        display_name="Questions Per Session",
        default=10,
        scope=Scope.settings,
        help="How many questions a student answers before seeing their session score.",
    )

    # ------------------------------------------------------------------ #
    # Per-student session fields (Scope.user_state)                       #
    # ------------------------------------------------------------------ #
    # Scope.preferences: one choice per student, in every quiz and on every device.
    learner_settings = Dict(default={}, scope=Scope.preferences)
    questions_seen = Integer(default=0, scope=Scope.user_state)
    session_score = Integer(default=0, scope=Scope.user_state)
    session_active = Boolean(default=False, scope=Scope.user_state)
    current_topic = String(default="", scope=Scope.user_state)
    current_difficulty = Integer(default=3, scope=Scope.user_state)
    current_question_json = String(default="", scope=Scope.user_state)
    # Result shown for the current question. Empty until it has been answered.
    current_result_json = String(default="", scope=Scope.user_state)
    session_topics_json = String(default="", scope=Scope.user_state)
    session_source_text = String(default="", scope=Scope.user_state)
    session_target_questions = Integer(default=0, scope=Scope.user_state)
    selected_course_id = String(default="", scope=Scope.user_state)
    active_session_id = String(default="", scope=Scope.user_state)
    selected_session_mode = String(default="normal_practice", scope=Scope.user_state)
    selected_session_origin = String(default="standard", scope=Scope.user_state)
    # Diagnostic placement fields
    diagnostic_pending          = Boolean(default=False,  scope=Scope.user_state)
    diagnostic_items_json       = String(default="",      scope=Scope.user_state)
    diagnostic_item_index       = Integer(default=0,      scope=Scope.user_state)
    diagnostic_question_index   = Integer(default=0,      scope=Scope.user_state)
    diagnostic_results_json     = String(default="",      scope=Scope.user_state)
    diagnostic_all_content_ids_json = String(default="",  scope=Scope.user_state)
    diagnostic_question_count   = Integer(default=10,     scope=Scope.user_state)
    diagnostic_resolved_source_text = String(default="",  scope=Scope.user_state)
    pending_focus_topics_json   = String(default="",      scope=Scope.user_state)

    # ------------------------------------------------------------------ #
    # Helpers                                                             #
    # ------------------------------------------------------------------ #

    def _student_id(self):
        """Return a stable anonymous student ID from the Open edX runtime."""
        return self.runtime.anonymous_student_id

    @staticmethod
    def _truncate_backend_body(body, limit=300):
        text = str(body or "").strip()
        if len(text) <= limit:
            return text
        return text[:limit] + "..."

    def _site_settings(self):
        """The backend's address and secret, set once for the whole site."""
        service = self.runtime.service(self, "settings")
        return (service.get_settings_bucket(self) if service else None) or {}

    def _api(self, path, method="POST", payload=None, timeout=30, return_error_payload=False):
        """Make a synchronous call to the FastAPI backend."""
        site = self._site_settings()
        address = site.get("BACKEND_URL")
        url = f"{address or self.backend_url}{path}"
        # Course authors can change backend_url, so the secret only goes to the administrator's address.
        headers = {"X-Backend-Secret": site.get("BACKEND_SECRET", "")} if address else {}

        def _error_response(error, failure_type, status_code=None):
            if not return_error_payload:
                return None
            payload = {
                "success": False,
                "error": error,
                "failure_type": failure_type,
            }
            if status_code is not None:
                payload["status_code"] = status_code
            return payload

        try:
            if method == "GET":
                resp = requests.get(url, headers=headers, timeout=timeout)
            else:
                resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
        except requests.Timeout as exc:
            log.error("Backend call timeout [%s %s timeout=%ss]: %s", method, url, timeout, exc)
            return _error_response("Quiz backend timed out. Please try again.", "timeout")
        except requests.RequestException as exc:
            log.error("Backend call request exception [%s %s]: %s", method, url, exc)
            return _error_response("Could not reach quiz backend.", "request_exception")
        except Exception:
            log.exception("Backend call unexpected exception [%s %s]", method, url)
            return _error_response("Unexpected quiz backend error.", "unexpected_exception")

        body_preview = self._truncate_backend_body(resp.text)
        if resp.status_code >= 400:
            detail = f"Quiz backend returned status {resp.status_code}."
            try:
                error_payload = resp.json()
                detail = error_payload.get("detail")
                if isinstance(detail, list):  # FastAPI's list of invalid fields
                    detail = str(detail[0].get("msg", "")).removeprefix("Value error, ")
                detail = (
                    detail
                    or error_payload.get("error")
                    or error_payload.get("message")
                    or detail
                )
            except ValueError:
                pass
            log.error(
                "Backend call non-200 [%s %s]: status=%s body=%s",
                method,
                url,
                resp.status_code,
                body_preview,
            )
            return _error_response(str(detail), "upstream_non_200", resp.status_code)

        try:
            return resp.json()
        except ValueError as exc:
            log.error(
                "Backend call invalid JSON [%s %s]: status=%s error=%s body=%s",
                method,
                url,
                resp.status_code,
                exc,
                body_preview,
            )
            return _error_response(
                "Quiz backend returned an invalid response. Please try again.",
                "invalid_json",
                resp.status_code,
            )

    def resource_string(self, path):
        """Return the contents of a static resource file."""
        return files(__package__).joinpath(path).read_text(encoding="utf-8")
    
    def _current_question(self):
        """The question on the learner's screen, including its answer."""
        return json.loads(self.current_question_json) if self.current_question_json else {}

    def _show_question(self, question):
        """Make this the current question and return the version the browser may see."""
        question = {**question, "question_uid": uuid4().hex}
        self.current_question_json = json.dumps(question)
        self.current_result_json = ""
        return {key: value for key, value in question.items() if key not in ANSWER_FIELDS}

    def _record_result(self, result):
        """Remember the result, so answering the same question again changes nothing."""
        self.current_result_json = json.dumps(result)
        return result

    def _may_author(self):
        """True for course staff. Studio and the LMS each have their own way to tell."""
        studio = self.runtime.service(self, "studio_user_permissions")
        if studio:
            return bool(studio.can_write(self.scope_ids.usage_id.context_key))
        users = self.runtime.service(self, "user")
        user = users.get_current_user() if users else None
        return bool(user and user.opt_attrs.get(USER_IS_STAFF))

    def _active_course_id(self):
        """Use the learner-selected course if available, otherwise fall back to Studio default."""
        return self.selected_course_id or self.course_id

    # ------------------------------------------------------------------ #
    # Student view                                                         #
    # ------------------------------------------------------------------ #

    def student_view(self, context=None):
        """Render the student-facing quiz UI."""
        html = self.resource_string("static/html/quiz.html")
        frag = Fragment(html)
        frag.add_css(self.resource_string("static/css/quiz.css"))
        frag.add_css(self.resource_string("static/css/question.css"))
        frag.add_javascript(self.resource_string("static/js/quiz.js"))

        # Pass configuration to JS
        frag.initialize_js("AdaptiveQuizXBlock", {
            "max_questions": self.max_questions,
            "display_name": self.display_name,
            "session_active": self.session_active,
            "questions_seen": self.questions_seen,
            "session_score": self.session_score,
            "settings": self._settings(),
            "course_id": self.selected_course_id or self.course_id,
        })
        return frag

    def _settings(self):
        """The student's own choices, with the default for anything missing or invalid."""
        saved = self.learner_settings or {}
        return {
            name: saved[name] if saved.get(name) in allowed else allowed[0]
            for name, allowed in LEARNER_SETTINGS.items()
        }

    @XBlock.json_handler
    def save_settings(self, data, suffix=""):
        """Save the choices that are valid and return the settings now in use."""
        valid = {name: data[name] for name, allowed in LEARNER_SETTINGS.items() if data.get(name) in allowed}
        self.learner_settings = {**self._settings(), **valid}
        return {"success": True, "settings": self._settings()}

    # ------------------------------------------------------------------ #
    # Studio (author) view                                                 #
    # ------------------------------------------------------------------ #

    def studio_view(self, context=None):
        """The page instructors use for lectures, saved questions and settings."""
        frag = Fragment(self.resource_string("static/html/studio.html"))
        for name in ("quiz", "question", "studio"):
            # The same look as the quiz. Its own id keeps it apart from the quiz preview on the same page.
            frag.add_css(self.resource_string(f"static/css/{name}.css").replace("#aq-root", "#aq-studio"))
        frag.add_javascript(self.resource_string("static/js/studio.js"))
        frag.initialize_js("AdaptiveQuizStudio", {
            "display_name": self.display_name,
            "course_id": self.course_id,
            "backend_url": self._site_settings().get("BACKEND_URL") or self.backend_url,
            "max_questions": self.max_questions,
            "address_is_fixed": bool(self._site_settings().get("BACKEND_URL")),
        })
        return frag

    # ------------------------------------------------------------------ #
    # Handlers — called by quiz.js via runtime.handlerUrl()              #
    # ------------------------------------------------------------------ #

    @XBlock.json_handler
    def start_session(self, data, suffix=""):
        requested_q     = max(1, min(50, int(data.get("question_count", self.max_questions))))
        selected_course = data.get("selected_course_id") or self._active_course_id()
        content_ids     = data.get("content_ids", [])
        selected_mode   = data.get("mode") or "normal_practice"
        session_origin  = str(data.get("session_origin") or "standard").strip().lower() or "standard"
        focus_topics    = [
            str(topic).strip()
            for topic in (data.get("focus_topics") or [])
            if str(topic).strip()
        ]

        self.selected_course_id        = selected_course
        self.selected_session_mode     = selected_mode
        self.selected_session_origin   = session_origin
        self.questions_seen            = 0
        self.session_score             = 0
        self.session_active            = True
        self.session_source_text       = ""
        self.session_topics_json       = json.dumps([])
        self.session_target_questions  = requested_q
        self.pending_focus_topics_json = json.dumps(focus_topics)

        if not content_ids:
            return {"success": False, "error": "Please select at least one content item."}

        start_resp = self._api(
            "/api/quiz/session/start",
            payload={
                "student_id": self._student_id(),
                "course_id": selected_course,
                "topic": "",
                "source_text": "",
                "content_ids": content_ids,
                "question_count": requested_q,
                "mode": selected_mode,
                "session_origin": session_origin,
                "focus_topics": focus_topics,
            },
            timeout=SESSION_START_TIMEOUT,
        )

        if not start_resp:
            return {"success": False, "error": "Could not reach quiz backend."}

        if start_resp.get("success") is False:
            return {
                "success": False,
                "error": start_resp.get("error", "Could not start quiz."),
                "message": start_resp.get("message", ""),
            }

        if start_resp.get("diagnostic_needed"):
            items = start_resp.get("diagnostic_items", [])
            self.diagnostic_pending               = True
            self.diagnostic_items_json            = json.dumps(items)
            self.diagnostic_item_index            = 0
            self.diagnostic_question_index        = 0
            self.diagnostic_results_json          = json.dumps({})
            self.diagnostic_all_content_ids_json  = json.dumps(
                start_resp.get("all_content_ids", content_ids)
            )
            self.diagnostic_question_count        = requested_q
            self.diagnostic_resolved_source_text  = start_resp.get("resolved_source_text", "")

            return {
                "success": True,
                "diagnostic_needed": True,
                "diagnostic_items": items,
                "diagnostic_questions_per_item": start_resp.get("diagnostic_questions_per_item", 3),
                "topics": start_resp.get("topics", []),
                "selected_mode": start_resp.get("selected_mode", selected_mode),
                "effective_mode": start_resp.get("effective_mode", selected_mode),
            }

        self.diagnostic_pending       = False
        self.pending_focus_topics_json = ""
        self.active_session_id        = start_resp.get("session_id", "")
        self.session_topics_json      = json.dumps(start_resp.get("topics", []))
        self.session_source_text      = start_resp.get("resolved_source_text", "")
        self.current_difficulty       = start_resp.get("current_difficulty", 3)
        self.current_topic            = (start_resp.get("topics") or [""])[0]

        # The page asks for the first question the same way as for every other one.
        return {"success": True, "question": None}

    @XBlock.json_handler
    def get_resumable_session(self, data, suffix=""):
        student_id = self._student_id()
        active_course = data.get("selected_course_id") or self._active_course_id()

        if active_course:
            self.selected_course_id = active_course

        resp = self._api(
            f"/api/quiz/session-resumable/{student_id}/{active_course}",
            method="GET",
        )

        if resp and resp.get("success"):
            return {"success": True, "session": resp.get("session")}
        return {"success": True, "session": None}

    @XBlock.json_handler
    def retire_resumable_session(self, data, suffix=""):
        selected_course = data.get("selected_course_id") or self._active_course_id()
        session_id = data.get("session_id")

        if not selected_course or not session_id:
            return {"success": False, "error": "Missing course or session."}

        resp = self._api(
            "/api/quiz/session/retire",
            payload={
                "student_id": self._student_id(),
                "course_id": selected_course,
                "session_id": session_id,
            },
            timeout=SESSION_START_TIMEOUT,
        )

        if not resp or not resp.get("success"):
            return {"success": False, "error": "Could not retire previous session."}

        if self.active_session_id == session_id:
            self.session_active = False
            self.active_session_id = ""
            self.current_question_json = ""

        return {"success": True}

    @XBlock.json_handler
    def resume_session(self, data, suffix=""):
        selected_course = data.get("selected_course_id") or self._active_course_id()
        session_id = data.get("session_id")

        if not selected_course or not session_id:
            return {"success": False, "error": "Missing course or session."}

        self.selected_course_id = selected_course

        resp = self._api(
            "/api/quiz/session/resume",
            payload={
                "student_id": self._student_id(),
                "course_id": selected_course,
                "session_id": session_id,
            },
            timeout=SESSION_START_TIMEOUT,
        )

        if resp and resp.get("still_preparing"):
            return STILL_PREPARING
        if not resp or not resp.get("success") or not resp.get("question"):
            return {
                "success": False,
                "error": (resp or {}).get("error", "Could not resume previous session."),
            }

        self.diagnostic_pending = False
        self.diagnostic_items_json = ""
        self.diagnostic_results_json = ""
        self.diagnostic_all_content_ids_json = ""
        self.diagnostic_item_index = 0
        self.diagnostic_question_index = 0
        self.pending_focus_topics_json = ""

        self.session_active = True
        self.active_session_id = resp.get("session_id", session_id)
        self.session_topics_json = json.dumps(resp.get("topics", []))
        self.session_source_text = resp.get("resolved_source_text", "")
        self.session_target_questions = int(resp.get("max_questions", self.max_questions) or self.max_questions)
        self.questions_seen = int(resp.get("questions_seen", 0) or 0)
        self.session_score = int(resp.get("session_score", 0) or 0)
        self.selected_session_mode = resp.get("selected_mode", self.selected_session_mode)
        self.selected_session_origin = resp.get("session_origin", self.selected_session_origin)
        self.current_difficulty = int(resp.get("current_difficulty", 3) or 3)
        self.current_topic = resp.get("next_topic") or resp["question"].get("topic", "")
        question = self._show_question(resp["question"])

        return {
            "success": True,
            "question": question,
            "questions_seen": self.questions_seen,
            "session_score": self.session_score,
            "max_questions": self.session_target_questions,
            "current_difficulty": self.current_difficulty,
            "selected_mode": self.selected_session_mode,
            "effective_mode": resp.get("effective_mode", self.selected_session_mode),
            "selected_content_ids": resp.get("selected_content_ids", []),
        }

    @XBlock.json_handler
    def get_question(self, data, suffix=""):
        """Fetch a new question (called after submitting an answer)."""
        return self._fetch_and_store_question()
    
    @XBlock.json_handler
    def get_diagnostic_question(self, data, suffix=""):
        """Fetch the current diagnostic question from the backend."""
        items = json.loads(self.diagnostic_items_json or "[]")
        item_index = self.diagnostic_item_index
        q_index = self.diagnostic_question_index

        if item_index >= len(items):
            return {"success": False, "error": "Diagnostic already complete."}

        item = items[item_index]
        topics = item.get("topics", [])
        if not topics:
            return {"success": False, "error": "No topics for this content item."}

        content_id = item.get("content_id", "")
        all_results = json.loads(self.diagnostic_results_json or "{}")
        results_so_far = all_results.get(content_id, [])
        target_questions = int(item.get("diagnostic_target_questions", 5))

        log.info("[DIAG] Using extended timeout for diagnostic generate")
        resp = self._api("/api/quiz/diagnostic/generate", payload={
            "student_id": self._student_id(),
            "course_id": self._active_course_id(),
            "question_index": q_index,
            "topics": topics,
            "source_text": item.get("source_text", ""),
            "results_so_far": results_so_far,
            "target_questions": target_questions,
        }, timeout=DIAGNOSTIC_GENERATE_TIMEOUT)

        if resp and resp.get("still_preparing"):
            return STILL_PREPARING
        if not resp or not resp.get("success"):
            return {"success": False, "error": "Could not generate diagnostic question."}

        question = self._show_question(resp["question"])
        self.current_topic = resp.get("topic") or question.get("topic", "")

        return {
            "success": True,
            "question": question,
            "question_index": q_index,
            "total_questions": resp.get("total_questions", target_questions),
            "coverage_goal": resp.get("coverage_goal"),
            "phase": resp.get("phase"),
            "lecture_baseline_preview": resp.get("lecture_baseline_preview"),
            "item_index": item_index,
            "total_items": len(items),
            "content_id": content_id,
            "content_title": item.get("title", ""),
            "difficulty": resp.get("difficulty", 3),
        }


    @XBlock.json_handler
    def submit_diagnostic_answer(self, data, suffix=""):
        """
        Record a diagnostic answer locally.
        No mastery update here — results are batched and sent in complete_diagnostic_item.
        """
        selected  = data.get("selected_answer", "")
        question  = self._current_question()
        if not question:
            return {"success": False, "error": "No active diagnostic question."}
        if self.current_result_json:
            return json.loads(self.current_result_json)

        is_correct    = selected == question.get("correct_answer", "")
        time_spent_ms = int(data.get("time_spent_ms", 15000))
        difficulty    = question.get("difficulty", 3)
        items         = json.loads(self.diagnostic_items_json or "[]")
        item_index    = self.diagnostic_item_index
        q_index       = self.diagnostic_question_index
        total_q       = int(items[item_index].get("diagnostic_target_questions", 5)) if item_index < len(items) else 5

        content_id = items[item_index]["content_id"] if item_index < len(items) else ""

        all_results = json.loads(self.diagnostic_results_json or "{}")
        if content_id not in all_results:
            all_results[content_id] = []

        all_results[content_id].append({
            "difficulty": difficulty,
            "correct":    is_correct,
            "time_ms":    time_spent_ms,
            "topic":      self.current_topic,
        })
        self.diagnostic_results_json = json.dumps(all_results)

        last_q_for_item = (q_index + 1) >= total_q
        last_item       = (item_index + 1) >= len(items)
        
        if not last_q_for_item:
            self.diagnostic_question_index += 1

        return self._record_result({
            "success":                True,
            "is_correct":             is_correct,
            "correct_answer":         question.get("correct_answer", ""),
            "explanation":            question.get("explanation", ""),
            "question_index":         q_index,
            "total_questions":        total_q,
            "item_index":             item_index,
            "total_items":            len(items),
            "last_question_for_item": last_q_for_item,
            "last_item":              last_item,
        })


    @XBlock.json_handler
    def complete_diagnostic_item(self, data, suffix=""):
        """
        Send one content item's results to the backend.
        If all items are done, advance to finalize_session.
        """
        items       = json.loads(self.diagnostic_items_json or "[]")
        all_results = json.loads(self.diagnostic_results_json or "{}")
        item_index  = self.diagnostic_item_index

        if item_index >= len(items):
            return {"success": False, "error": "No more items to complete."}

        item        = items[item_index]
        content_id  = item["content_id"]
        source_ver  = item.get("source_version", "")
        topics      = item.get("topics", [])
        results     = all_results.get(content_id, [])

        resp = self._api("/api/quiz/diagnostic/complete", payload={
            "student_id":     self._student_id(),
            "course_id":      self._active_course_id(),
            "content_id":     content_id,
            "source_version": source_ver,
            "topics":         topics,
            "results":        results,
        }, timeout=30)

        if not resp or not resp.get("success"):
            return {"success": False, "error": "Failed to process diagnostic results."}

        next_item_index = item_index + 1
        all_done        = next_item_index >= len(items)

        if not all_done:
            self.diagnostic_item_index    = next_item_index
            self.diagnostic_question_index = 0

        return {
            "success":           True,
            "item_complete":     True,
            "all_done":          all_done,
            "lecture_baseline":  resp.get("lecture_baseline", 0.5),
            "lecture_label":     resp.get("lecture_label", "Developing"),
            "topic_masteries":   resp.get("topic_masteries", {}),
            "topics_calibrated": resp.get("topics_calibrated", []),
            "correct_answers":   resp.get("correct_answers", 0),
            "total_questions":   resp.get("total_questions", 3),
            "content_id":        content_id,
            "content_title":     item.get("title", ""),
        }


    @XBlock.json_handler
    def finalize_session(self, data, suffix=""):
        all_content_ids = json.loads(self.diagnostic_all_content_ids_json or "[]")
        selected_mode = data.get("mode") or self.selected_session_mode or "normal_practice"
        session_origin = str(
            data.get("session_origin")
            or self.selected_session_origin
            or "standard"
        ).strip().lower() or "standard"
        focus_topics = [
            str(topic).strip()
            for topic in (
                data.get("focus_topics")
                or json.loads(self.pending_focus_topics_json or "[]")
            )
            if str(topic).strip()
        ]

        resp = self._api("/api/quiz/session/finalize", payload={
            "student_id": self._student_id(),
            "course_id": self._active_course_id(),
            "content_ids": all_content_ids,
            "question_count": self.diagnostic_question_count or self.max_questions,
            "mode": selected_mode,
            "session_origin": session_origin,
            "focus_topics": focus_topics,
        }, timeout=45)

        if not resp or not resp.get("success"):
            return {
                "success": False,
                "error": (resp or {}).get("error", "Could not finalize session."),
                "message": (resp or {}).get("message", ""),
            }

        self.diagnostic_pending               = False
        self.diagnostic_items_json            = ""
        self.diagnostic_results_json          = ""
        self.diagnostic_all_content_ids_json  = ""
        self.diagnostic_item_index            = 0
        self.diagnostic_question_index        = 0
        self.pending_focus_topics_json        = ""

        self.active_session_id   = resp.get("session_id", "")
        self.session_topics_json = json.dumps(resp.get("topics", []))
        self.session_source_text = resp.get("resolved_source_text", "")
        self.current_difficulty  = resp.get("current_difficulty", 3)
        topics                   = resp.get("topics", [])
        self.current_topic       = topics[0] if topics else ""

        # The page asks for the first question the same way as for every other one.
        return {"success": True, "question": None}

    @XBlock.json_handler
    def submit_answer(self, data, suffix=""):
        """
        Student submits an answer.
        1. POST /api/quiz/submit to update mastery + get next params.
        2. Return correctness + explanation + updated mastery.
        3. Tell the frontend whether the session is complete.
        """
        selected = data.get("selected_answer", "")
        question = self._current_question()

        if not question:
            return {"success": False, "error": "No active question found."}
        if self.current_result_json:
            return json.loads(self.current_result_json)

        student_id = self._student_id()
        time_spent_ms = int(data.get("time_spent_ms", 15000))
        time_context = data.get("time_context")
        confidence = data.get("confidence")

        submit_resp = self._api(
            "/api/quiz/submit",
            payload={
                "student_id": student_id,
                "course_id": self._active_course_id(),
                "question_uid": question.get("question_uid"),
                "question_id": question.get("question", "")[:80],
                "question_text": question.get("question", ""),
                "options": question.get("options", {}),
                "explanation": question.get("explanation", ""),
                "selected_answer": selected,
                "correct_answer": question.get("correct_answer", ""),
                "topic": question.get("topic", self.current_topic),
                "difficulty": question.get("difficulty", self.current_difficulty),
                "time_spent_ms": time_spent_ms,
                "time_context": time_context,
                "confidence": confidence,
                "session_id": self.active_session_id or None,
            },
            timeout=ANSWER_SUBMIT_TIMEOUT,
            return_error_payload=True,
        )

        if not submit_resp or submit_resp.get("success") is False:
            return {
                "success": False,
                "error": (submit_resp or {}).get("error", "Could not reach quiz backend."),
            }

        is_correct = submit_resp.get("is_correct", False)
        if is_correct:
            self.session_score += 1
        self.questions_seen += 1

        # Update local state from backend's adaptive decision
        self.current_difficulty = submit_resp.get("next_difficulty", self.current_difficulty)
        self.current_topic = submit_resp.get("next_topic", self.current_topic)

        target_questions = self.session_target_questions or self.max_questions
        backend_complete = submit_resp.get("session_complete", False)
        session_complete = backend_complete or (self.questions_seen >= target_questions)

        if session_complete:
            self.session_active = False
            self.active_session_id = ""
            grade_pct = self.session_score / target_questions
            self.runtime.publish(self, "grade", {
                "value": grade_pct,
                "max_value": 1.0,
            })

        return self._record_result({
            "success": True,
            "is_correct": is_correct,
            "correct_answer": question.get("correct_answer", ""),
            "explanation": question.get("explanation", ""),
            "updated_mastery": submit_resp.get("updated_mastery", 0.5),
            "mastery_change": submit_resp.get("mastery_change"),
            "mastery_reason": submit_resp.get("mastery_reason"),
            "next_difficulty": self.current_difficulty,
            "support_features": submit_resp.get("support_features", []),
            "questions_seen": self.questions_seen,
            "session_score": self.session_score,
            "max_questions": target_questions,
            "session_complete": session_complete,
            "session_recommendation": submit_resp.get("session_recommendation"),
            "recommendation_code": submit_resp.get("recommendation_code"),
            "recommendation_title": submit_resp.get("recommendation_title"),
            "recommendation_text": submit_resp.get("recommendation_text"),
            "weakest_topic_this_session": submit_resp.get("weakest_topic_this_session"),
            "strongest_topic_this_session": submit_resp.get("strongest_topic_this_session"),
            "session_accuracy": submit_resp.get("session_accuracy"),
            "avg_time_spent_ms": submit_resp.get("avg_time_spent_ms"),
            "lectures_practised_count": submit_resp.get("lectures_practised_count"),
            "topics_practised_count": submit_resp.get("topics_practised_count"),
            "content_mastery_summaries": submit_resp.get("content_mastery_summaries", []),
            "focused_topic_mastery_summary": submit_resp.get("focused_topic_mastery_summary"),
            "recommended_review_topic": submit_resp.get("recommended_review_topic"),
            "recommended_review_topics": submit_resp.get("recommended_review_topics", []),
            "selected_content_ids": submit_resp.get("selected_content_ids", []),
            "course_id": submit_resp.get("course_id"),
            "session_origin": submit_resp.get("session_origin", self.selected_session_origin),
            "followup_topics_practised": submit_resp.get("followup_topics_practised", []),
            "followup_topic_mastery_summaries": submit_resp.get("followup_topic_mastery_summaries", []),
            "narrative_bridge": submit_resp.get("narrative_bridge"),
            "recovery_step_available": submit_resp.get("recovery_step_available", False),
            "recovery_message": submit_resp.get("recovery_message"),
            "recovery_reason": submit_resp.get("recovery_reason"),
            "recovery_topic": submit_resp.get("recovery_topic"),
        })

    @XBlock.json_handler
    def explain_simpler(self, data, suffix=""):
        """Proxy to /api/quiz/support/explain for simpler re-explanation."""
        if not self.current_result_json:
            return ANSWER_FIRST
        question = self._current_question()
        resp = self._api("/api/quiz/support/explain", payload={
            "topic": question.get("topic", self.current_topic),
            "question": question.get("question", ""),
            "explanation": question.get("explanation", ""),
        })
        if resp:
            return {"success": True, "simpler_explanation": resp.get("simpler_explanation", "")}
        return {"success": False, "error": "Could not reach backend."}

    @XBlock.json_handler
    def explain_step_by_step(self, data, suffix=""):
        """Proxy to /api/quiz/support/explain_step_by_step for a structured walkthrough."""
        if not self.current_result_json:
            return ANSWER_FIRST
        question = self._current_question()
        resp = self._api("/api/quiz/support/explain_step_by_step", payload={
            "topic": question.get("topic", self.current_topic),
            "question": question.get("question", ""),
            "options": question.get("options", {}),
            "selected_answer": data.get("selected_answer", ""),
            "correct_answer": question.get("correct_answer", ""),
            "difficulty": question.get("difficulty", self.current_difficulty),
            "explanation": question.get("explanation", ""),
        })
        if resp:
            return {
                "success": True,
                "step_by_step_explanation": resp.get("step_by_step_explanation", {})
            }
        return {"success": False, "error": "Could not reach backend."}

    @XBlock.json_handler
    def concept_bridge(self, data, suffix=""):
        """Proxy to /api/quiz/support/concept_bridge for an on-demand topic bridge."""
        if not self.current_result_json:
            return ANSWER_FIRST
        question = self._current_question()
        candidate = data.get("candidate") or {}
        resp = self._api(
            "/api/quiz/support/concept_bridge",
            payload={
                "student_id": self._student_id(),
                "course_id": self._active_course_id(),
                "session_id": self.active_session_id or None,
                "content_id": candidate.get("contentId") or candidate.get("content_id") or "",
                "content_title": candidate.get("contentTitle") or candidate.get("content_title") or "",
                "selected_content_ids": data.get("selected_content_ids") or [],
                "from_topic": candidate.get("fromTopic") or candidate.get("from_topic") or "",
                "to_topic": candidate.get("toTopic") or candidate.get("to_topic") or question.get("topic", self.current_topic),
                "topic": question.get("topic", self.current_topic),
                "question_text": question.get("question", ""),
                "options": question.get("options", {}),
                "selected_answer": data.get("selected_answer", ""),
                "correct_answer": question.get("correct_answer", ""),
                "difficulty": question.get("difficulty", self.current_difficulty),
                "explanation": question.get("explanation", ""),
            },
            timeout=CONCEPT_BRIDGE_TIMEOUT,
        )
        if resp:
            return {
                "success": True,
                "concept_bridge": resp.get("concept_bridge", {})
            }
        return {"success": False, "error": "Could not reach backend."}

    @XBlock.json_handler
    def similar_question(self, data, suffix=""):
        """Proxy to /api/quiz/support/similar for one-more-like-this."""
        # current_topic already points at the *next* question, so use the one just answered.
        question = self._current_question()
        resp = self._api(
            "/api/quiz/support/similar",
            payload={
                "student_id": self._student_id(),
                "course_id": self._active_course_id(),
                "topic": question.get("topic", self.current_topic),
                "difficulty": question.get("difficulty", self.current_difficulty),
                "source_text": self.session_source_text,
                "session_id": self.active_session_id or None,
            },
            timeout=SIMILAR_QUESTION_TIMEOUT,
        )
        if resp:
            return {"success": True, "question": self._show_question(resp)}
        return {"success": False, "error": "Could not generate similar question."}

    @XBlock.json_handler
    def start_recovery_step(self, data, suffix=""):
        question = self._current_question()
        if not question or not self.active_session_id:
            return {"success": False, "error": "Recovery step is not available right now."}

        resp = self._api(
            "/api/quiz/support/recovery/start",
            payload={
                "student_id": self._student_id(),
                "course_id": self._active_course_id(),
                "session_id": self.active_session_id,
                "question_id": question.get("question", "")[:80],
                "question_text": question.get("question", ""),
                "explanation": question.get("explanation", ""),
                "topic": question.get("topic", self.current_topic),
                "difficulty": question.get("difficulty", self.current_difficulty),
                "source_text": self.session_source_text,
            },
            timeout=SIMILAR_QUESTION_TIMEOUT,
        )
        if not resp or not resp.get("success", True):
            return {
                "success": False,
                "error": (resp or {}).get("error", "Could not start the guided recovery step."),
            }

        return {
            "success": True,
            "worked_example_primer": resp.get("worked_example_primer"),
            "recovery_topic": resp.get("recovery_topic"),
            "recovery_reason": resp.get("recovery_reason"),
            "recovery_reason_label": resp.get("recovery_reason_label"),
        }

    @XBlock.json_handler
    def practice_recovery_step(self, data, suffix=""):
        question = self._current_question()
        if not question or not self.active_session_id:
            return {"success": False, "error": "Recovery practice is not available right now."}

        resp = self._api(
            "/api/quiz/support/recovery/practice",
            payload={
                "student_id": self._student_id(),
                "course_id": self._active_course_id(),
                "session_id": self.active_session_id,
                "question_id": question.get("question", "")[:80],
                "question_text": question.get("question", ""),
                "explanation": question.get("explanation", ""),
                "topic": question.get("topic", self.current_topic),
                "difficulty": question.get("difficulty", self.current_difficulty),
                "source_text": self.session_source_text,
            },
            timeout=SIMILAR_QUESTION_TIMEOUT,
        )
        if not resp or not resp.get("success", True):
            return {
                "success": False,
                "error": (resp or {}).get("error", "Could not start recovery practice."),
            }

        recovery_question = resp.get("question")
        if recovery_question:
            recovery_question = self._show_question(recovery_question)

        return {
            "success": True,
            "question": recovery_question,
            "recovery_topic": resp.get("recovery_topic"),
            "recovery_reason": resp.get("recovery_reason"),
            "recovery_reason_label": resp.get("recovery_reason_label"),
        }

    @XBlock.json_handler
    def decline_recovery_step(self, data, suffix=""):
        question = self._current_question()
        topic = question.get("topic", self.current_topic)
        resp = self._api(
            "/api/quiz/support/recovery/decline",
            payload={
                "student_id": self._student_id(),
                "course_id": self._active_course_id(),
                "session_id": self.active_session_id or "",
                "topic": topic,
            },
            timeout=ANSWER_SUBMIT_TIMEOUT,
        )
        if resp:
            return {"success": True}
        return {"success": False, "error": "Could not continue normally right now."}

    @XBlock.json_handler
    def submit_recovery_answer(self, data, suffix=""):
        question = self._current_question()
        if not question or not self.active_session_id:
            return {"success": False, "error": "No active recovery question found."}
        if self.current_result_json:
            return json.loads(self.current_result_json)

        time_spent_ms = int(data.get("time_spent_ms", 15000))
        time_context = data.get("time_context")
        selected = data.get("selected_answer", "")
        confidence = data.get("confidence")
        resp = self._api(
            "/api/quiz/support/recovery/submit",
            payload={
                "student_id": self._student_id(),
                "course_id": self._active_course_id(),
                "session_id": self.active_session_id,
                "question_id": question.get("question", "")[:80],
                "question_text": question.get("question", ""),
                "options": question.get("options", {}),
                "explanation": question.get("explanation", ""),
                "selected_answer": selected,
                "correct_answer": question.get("correct_answer", ""),
                "topic": question.get("topic", self.current_topic),
                "difficulty": question.get("difficulty", self.current_difficulty),
                "time_spent_ms": time_spent_ms,
                "time_context": time_context,
                "confidence": confidence,
                "recovery_for_topic": question.get("recovery_for_topic") or question.get("topic", self.current_topic),
            },
            timeout=ANSWER_SUBMIT_TIMEOUT,
        )
        if not resp or not resp.get("success", True):
            return {
                "success": False,
                "error": (resp or {}).get("error", "Could not submit recovery answer."),
            }

        return self._record_result({
            "success": True,
            "is_correct": resp.get("is_correct", False),
            "correct_answer": question.get("correct_answer", ""),
            "explanation": question.get("explanation", ""),
            "support_features": resp.get("support_features", ["explain_simpler", "explain_step_by_step"]),
            "questions_seen": self.questions_seen,
            "session_score": self.session_score,
            "max_questions": self.session_target_questions or self.max_questions,
            "session_complete": False,
            "recovery_step_result": True,
            "recovery_result_message": resp.get("recovery_result_message"),
            "recovery_topic": resp.get("recovery_topic"),
            "recovery_outcome": resp.get("recovery_outcome"),
        })
    
    @XBlock.json_handler
    def get_progress(self, data, suffix=""):
        """Return dashboard data by combining mastery + state + course content."""
        student_id = self._student_id()
        active_course = data.get("selected_course_id") or self._active_course_id()

        if active_course:
            self.selected_course_id = active_course

        mastery_resp = self._api(
            f"/api/quiz/mastery/{student_id}/{active_course}",
            method="GET"
        )
        state_resp = self._api(
            f"/api/quiz/state/{student_id}/{active_course}",
            method="GET"
        )
        content_resp = self._api(
            f"/api/quiz/content/{active_course}",
            method="GET"
        )

        content_items = content_resp.get("items", []) if content_resp else []

        if not mastery_resp and not state_resp:
            return {
                "success": True,
                "has_progress": False,
                "student_id": student_id,
                "course_id": active_course,
                "topic_mastery": {},
                "topic_labels": {},
                "weak_topics": [],
                "strong_topics": [],
                "session_count": 0,
                "total_answers": 0,
                "overall_accuracy": None,
                "overall_avg_time_spent_ms": None,
                "content_items": content_items,
            }

        if not mastery_resp:
            return {"success": False, "error": "Mastery endpoint failed."}

        if not state_resp:
            return {"success": False, "error": "State endpoint failed."}

        return {
            "success": True,
            "has_progress": True,
            "student_id": student_id,
            "course_id": active_course,
            "topic_mastery": mastery_resp.get("topic_mastery", {}),
            "topic_labels": mastery_resp.get("topic_labels", {}),
            "weak_topics": mastery_resp.get("weak_topics", []),
            "strong_topics": mastery_resp.get("strong_topics", []),
            "session_count": state_resp.get("completed_sessions", state_resp.get("session_count", 0)),
            "total_answers": state_resp.get("completed_questions_answered", state_resp.get("total_answers", 0)),
            "overall_accuracy": state_resp.get("overall_accuracy"),
            "overall_avg_time_spent_ms": state_resp.get("overall_avg_time_spent_ms"),
            "content_items": content_items,
        }

    @XBlock.json_handler
    @author_only
    def studio_submit(self, data, suffix=""):
        """Save Studio editor fields."""
        self.display_name = data.get("display_name", self.display_name)
        self.course_id = data.get("course_id", self.course_id)
        self.backend_url = data.get("backend_url", self.backend_url)
        self.max_questions = int(data.get("max_questions", self.max_questions))
        return {"success": True}
    
    @XBlock.json_handler
    @author_only
    def parse_pdf(self, data, suffix=""):
        """
        Proxy PDF/text to backend parser for Studio content ingestion.
        """
        payload = {}
        if data.get("pdf_base64"):
            payload["pdf_base64"] = data["pdf_base64"]
        elif data.get("raw_text"):
            payload["raw_text"] = data["raw_text"]
        else:
            return {"success": False, "error": "No content provided."}
        return self._api("/api/quiz/content/parse", payload=payload, timeout=PARSE_TIMEOUT, return_error_payload=True)

    @XBlock.json_handler
    @author_only
    def save_content_item(self, data, suffix=""):
        """
        Save reviewed lecture content to MongoDB.
        """
        required = ["course_id", "course_name", "title", "week", "topics", "source_text"]
        for field in required:
            if not data.get(field):
                return {"success": False, "error": f"Missing required field: {field}"}

        payload = {
            "course_id": data["course_id"],
            "course_name": data.get("course_name"),
            "week": int(data["week"]),
            "content_type": "lecture",
            "title": data["title"],
            "topics": data["topics"],
            "source_text": data["source_text"],
            "active": True,
            "require_reassessment": bool(data.get("require_reassessment", False)),
        }

        resp = self._api("/api/quiz/content/add", payload=payload)
        if resp and resp.get("success"):
            return {"success": True, "message": resp.get("message", "Content saved.")}
        return {"success": False, "error": "Failed to save content item."}
    
    @XBlock.json_handler
    @author_only
    def update_content_item(self, data, suffix=""):
        required = ["content_id", "course_id", "course_name", "title", "week", "topics", "source_text"]
        for field in required:
            if not data.get(field):
                return {"success": False, "error": f"Missing required field: {field}"}

        payload = {
            "content_id": data["content_id"],
            "course_id": data["course_id"],
            "course_name": data.get("course_name"),
            "week": int(data["week"]),
            "title": data["title"],
            "topics": data["topics"],
            "source_text": data["source_text"],
            "active": bool(data.get("active", True)),
            "require_reassessment": bool(data.get("require_reassessment", False)),
        }

        resp = self._api("/api/quiz/content/update", payload=payload)
        if resp and resp.get("success"):
            return {"success": True, "message": resp.get("message", "Content updated.")}
        return {"success": False, "error": "Failed to update content item."}


    @XBlock.json_handler
    @author_only
    def toggle_content_item(self, data, suffix=""):
        content_id = data.get("content_id")
        if not content_id:
            return {"success": False, "error": "Missing content_id."}

        payload = {
            "content_id": content_id,
            "active": bool(data.get("active", True)),
        }

        resp = self._api("/api/quiz/content/toggle", payload=payload)
        if resp and resp.get("success"):
            return {"success": True, "message": resp.get("message", "Status updated.")}
        return {"success": False, "error": "Failed to update active status."}


    @XBlock.json_handler
    @author_only
    def get_content_item_studio(self, data, suffix=""):
        content_id = data.get("content_id")
        if not content_id:
            return {"success": False, "error": "Missing content_id."}

        resp = self._api(f"/api/quiz/content/item/{content_id}", method="GET")
        if resp and resp.get("success"):
            return {"success": True, "item": resp.get("item", {})}
        return {"success": False, "error": "Could not load content item."}

    @XBlock.json_handler
    @author_only
    def list_content_studio(self, data, suffix=""):
        course_id = data.get("course_id") or self.course_id
        resp = self._api(
            f"/api/quiz/content/{quote(course_id, safe='')}?include_inactive=true", method="GET", return_error_payload=True)
        if resp.get("success") is False:
            return resp
        return {"success": True, "items": resp.get("items", [])}

    @XBlock.json_handler
    @author_only
    def list_bank_questions(self, data, suffix=""):
        """One page of the saved questions of the course, with their answers and reports."""
        course_id = quote(data.get("course_id") or self.course_id, safe="")
        filters = {name: data[name] for name in ("lecture_id", "status", "search", "page") if data.get(name)}
        return self._api(f"/api/quiz/bank/{course_id}?{urlencode(filters)}", method="GET", return_error_payload=True)

    @XBlock.json_handler
    @author_only
    def update_bank_question(self, data, suffix=""):
        return self._api("/api/quiz/bank/update", payload=data, return_error_payload=True)

    @XBlock.json_handler
    @author_only
    def set_bank_question_visibility(self, data, suffix=""):
        return self._api("/api/quiz/bank/visibility", payload=data, return_error_payload=True)

    @XBlock.json_handler
    @author_only
    def resolve_bank_reports(self, data, suffix=""):
        return self._api("/api/quiz/bank/resolve-reports", payload=data, return_error_payload=True)

    @XBlock.json_handler
    def report_question(self, data, suffix=""):
        """A student says that the question on their screen has a problem."""
        if not self.current_result_json:
            return ANSWER_FIRST
        return self._api("/api/quiz/bank/report", return_error_payload=True, payload={
            "student_id": self._student_id(),
            "course_id": self._active_course_id(),
            "reason": data.get("reason"),
            "question": self._current_question(),
        })
    
    @XBlock.json_handler
    def get_content(self, data, suffix=""):
        selected_course = data.get("selected_course_id") or self._active_course_id()
        resp = self._api(f"/api/quiz/content/{selected_course}", method="GET")
        if resp:
            return {
                "success": True,
                "course_id": selected_course,
                "items": resp.get("items", [])
            }
        return {"success": True, "course_id": selected_course, "items": []}
    
    @XBlock.json_handler
    def get_courses(self, data, suffix=""):
        resp = self._api("/api/quiz/courses", method="GET")
        if resp:
            return {"success": True, "courses": resp.get("courses", [])}
        return {"success": True, "courses": []}
    
    @XBlock.json_handler
    def get_session_history(self, data, suffix=""):
        """Return session history for dashboard preview or full history screen."""
        student_id = self._student_id()
        active_course = data.get("selected_course_id") or self._active_course_id()

        if active_course:
            self.selected_course_id = active_course

        limit = int(data.get("limit", 5))
        include_questions = bool(data.get("include_questions", False))

        resp = self._api(
            f"/api/quiz/sessions/{student_id}/{active_course}?limit={limit}&include_questions={'true' if include_questions else 'false'}",
            method="GET"
        )

        if resp:
            return {"success": True, "sessions": resp.get("sessions", [])}
        return {"success": True, "sessions": []}

    @XBlock.json_handler
    def get_session_detail(self, data, suffix=""):
        """Return one completed session with question log for review flows."""
        student_id = self._student_id()
        active_course = data.get("selected_course_id") or self._active_course_id()
        session_id = data.get("session_id")

        if active_course:
            self.selected_course_id = active_course

        if not session_id:
            return {"success": False, "error": "Missing session_id."}

        resp = self._api(
            f"/api/quiz/session/{student_id}/{active_course}/{session_id}",
            method="GET"
        )

        if resp and resp.get("success"):
            return {"success": True, "session": resp.get("session")}
        return {"success": False, "error": "Could not load session review."}

    @XBlock.json_handler
    def get_mistake_journal(self, data, suffix=""):
        """Return grouped wrong-answer review entries derived from session history."""
        student_id = self._student_id()
        active_course = data.get("selected_course_id") or self._active_course_id()

        if active_course:
            self.selected_course_id = active_course

        resp = self._api(
            f"/api/quiz/mistake-journal/{student_id}/{active_course}",
            method="GET"
        )

        if resp and resp.get("success"):
            return {
                "success": True,
                "course_id": active_course,
                "groups": resp.get("groups", []),
            }
        return {"success": True, "course_id": active_course, "groups": []}

    @XBlock.json_handler
    def get_mistake_review(self, data, suffix=""):
        """Return focused mistake-review entries for one lecture/topic group."""
        student_id = self._student_id()
        active_course = data.get("selected_course_id") or self._active_course_id()
        lecture_key = str(data.get("lecture_key") or "").strip()
        topic = str(data.get("topic") or "").strip()

        if active_course:
            self.selected_course_id = active_course

        if not lecture_key or not topic:
            return {"success": False, "error": "Missing lecture_key or topic."}

        resp = self._api(
            f"/api/quiz/mistake-journal/review/{student_id}/{active_course}?lecture_key={quote(lecture_key, safe='')}&topic={quote(topic, safe='')}",
            method="GET"
        )

        if resp and resp.get("success"):
            return resp
        return {"success": False, "error": "Could not load mistake review."}

    # ------------------------------------------------------------------ #
    # Internal helpers                                                    #
    # ------------------------------------------------------------------ #

    def _fetch_and_store_question(self):
        """Call /api/quiz/generate, store result in user_state, return to JS."""
        topics = json.loads(self.session_topics_json) if self.session_topics_json else ["General"]

        # Rotate topic if multiple topics available
         # Backend's next_topic drives this after first answer; before that pick first
        topic = self.current_topic if self.current_topic else topics[0]
        if topic not in topics:
            topic = topics[0]
            self.current_topic = topic
        resp = self._api(
            "/api/quiz/generate",
            payload={
                "student_id": self._student_id(),
                "course_id": self._active_course_id(),
                "topic": self.current_topic,
                "difficulty": self.current_difficulty,
                "source_text": self.session_source_text,
            },
            timeout=QUESTION_GENERATE_TIMEOUT,
            return_error_payload=True,
        )

        if resp and resp.get("still_preparing"):
            return STILL_PREPARING
        if not resp or resp.get("success") is False:
            upstream_error = (resp or {}).get("error", "Could not generate question. Try again.")
            failure_type = (resp or {}).get("failure_type", "unknown")
            status_code = (resp or {}).get("status_code")
            if failure_type == "timeout":
                error_message = "Question generation timed out. Please try again."
            elif failure_type == "invalid_json":
                error_message = "Quiz backend returned an invalid response. Please try again."
            else:
                error_message = "Could not generate question. Try again."
            log.error(
                "Question fetch failed student=%s course=%s topic=%s difficulty=%s failure_type=%s status=%s upstream_error=%s",
                self._student_id(),
                self._active_course_id(),
                self.current_topic,
                self.current_difficulty,
                failure_type,
                status_code,
                upstream_error,
            )
            return {"success": False, "error": error_message}

        # Store question so submit_answer can reference it
        question = self._show_question(resp)
        self.current_topic = resp.get("topic", topic)
        self.current_difficulty = resp.get("difficulty", self.current_difficulty)

        return {
            "success": True,
            "question": question,
            "questions_seen": self.questions_seen,
            "max_questions": self.session_target_questions or self.max_questions,
            "current_difficulty": self.current_difficulty,
        }

    @staticmethod
    def workbench_scenarios():
        """Scenarios for the XBlock Workbench (dev testing without full Open edX)."""
        return [
            ("Adaptive Quiz — Default", "<adaptivequiz/>"),
            ("Adaptive Quiz — 5 Questions", '<adaptivequiz max_questions="5"/>'),
        ]
