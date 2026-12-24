# API

The backend answers JSON over HTTP. In normal use only the XBlock calls it.

Every quiz route starts with `/api/quiz` and needs the header `X-Backend-Secret`. Without it the answer is `401`. While the backend runs, `http://localhost:8100/docs` lists every route with all fields.

| Code | Meaning |
|---|---|
| `401` | The secret is missing or wrong |
| `404` | The lecture, session or student does not exist |
| `409` | Not possible now, for example an answer for a finished session |
| `422` | Something in the request is missing or not valid |
| `503` | No AI could help just now |

## Example: one question

These replies come from the demo, shortened. Start the [demo](../README.md#try-it) to try it; its secret is not used anywhere else.

```bash
SECRET="X-Backend-Secret: demo-only-never-use-this-for-real"
curl -H "$SECRET" http://localhost:8100/api/quiz/courses
```

**Get a question:** `POST /api/quiz/generate`

```json
{
  "question": "What does it mean that merge sort is stable?",
  "options": {
    "A": "Equal items are removed from the list",
    "B": "The list never needs extra memory",
    "C": "Equal items keep their original order",
    "D": "The list is never split unevenly"
  },
  "correct_answer": "C",
  "topic": "Merge Sort",
  "difficulty": 3,
  "verified": true,
  "topic_mastery": 0.6129
}
```

When the question needs more time, the reply is `{"success": false, "still_preparing": true}`. Ask again to get the same one. The XBlock removes `correct_answer` before anything reaches the browser.

**Send the answer:** `POST /api/quiz/submit`

```json
{
  "is_correct": true,
  "updated_mastery": 0.6427,
  "mastery_change": 0.0298,
  "mastery_reason": "You got a question at your level right.",
  "next_topic": "Merge Sort",
  "next_difficulty": 3,
  "session_complete": false
}
```

## Sessions and answers

| Route | What it does |
|---|---|
| `POST /session/start` | Start a session, or say which lectures need a starting test |
| `POST /diagnostic/generate` | Next question of a starting test |
| `POST /diagnostic/complete` | Save the result of a starting test |
| `POST /session/finalize` | Start the session after the starting tests |
| `POST /generate` | Next question |
| `POST /submit` | Send an answer |
| `GET /session-resumable/{student}/{course}` | The unfinished session, if there is one |
| `POST /session/resume` | Continue it |
| `POST /session/retire` | Give it up |

## Help

| Route | What it does |
|---|---|
| `POST /support/explain` | Explain it more simply, with an analogy |
| `POST /support/explain_step_by_step` | Explain it in steps |
| `POST /support/concept_bridge` | Link it to an earlier topic |
| `POST /support/similar` | One more question like this |
| `POST /support/recovery/start` | Guided steps: the solved example |
| `POST /support/recovery/practice` | Guided steps: the question to try |
| `POST /support/recovery/submit` | Guided steps: the answer |
| `POST /support/recovery/decline` | No guided steps, thanks |

## Progress

| Route | What it does |
|---|---|
| `GET /mastery/{student}/{course}` | Level and label per topic |
| `GET /state/{student}/{course}` | Everything saved about this student in this course |
| `GET /sessions/{student}/{course}` | Finished sessions. Options: `limit`, `include_questions` |
| `GET /session/{student}/{course}/{session}` | One session with all its questions |
| `GET /mistake-journal/{student}/{course}` | Mistakes by lecture and topic |
| `GET /mistake-journal/review/{student}/{course}` | The questions behind one entry. Needs `lecture_key` and `topic` |

## Lectures

| Route | What it does |
|---|---|
| `GET /courses` | Courses that have lectures |
| `GET /content/{course}` | Lectures of a course. Option: `include_inactive` |
| `GET /content/item/{id}` | One lecture with its text |
| `POST /content/parse` | Read a PDF or text and suggest a title and topics |
| `POST /content/add` | Add a lecture |
| `POST /content/update` | Change a lecture |
| `POST /content/toggle` | Show or hide a lecture |

## Saved questions

| Route | What it does |
|---|---|
| `GET /bank/{course}` | Search the saved questions |
| `POST /bank/update` | Correct a question |
| `POST /bank/visibility` | Hide or show a question |
| `POST /bank/report` | A student reports a question |
| `POST /bank/resolve-reports` | The question is fine, close its reports |

The routes under `/api/analytics` belong to the click tracker and need no secret.
