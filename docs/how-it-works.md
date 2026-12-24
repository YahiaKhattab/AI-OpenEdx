# How it works

This page follows one question from the lecture to the student's next step. All paths start in `adaptive-quiz/`, unless they say otherwise.

1. [Finding a question](#1-finding-a-question)
2. [Checking a new question](#2-checking-a-new-question)
3. [Changing the level](#3-changing-the-level)
4. [Choosing what comes next](#4-choosing-what-comes-next)
5. [Helping a student who is stuck](#5-helping-a-student-who-is-stuck)
6. [Keeping answers and data safe](#6-keeping-answers-and-data-safe)
7. [Where to find things](#7-where-to-find-things)

## 1. Finding a question

The quiz knows which topic and difficulty it wants. It takes the first of these that works:

```mermaid
flowchart TD
    want[Topic and difficulty] --> bank(["Saved question this<br>student has not seen?"])
    bank -- yes --> show[Show it]
    bank -- no --> write["Ask an AI to write one"]
    write --> check(["Passes the rules and<br>the second model?"])
    check -- yes --> save[Save it for everyone] --> show
    check -- no --> next(["Another model to try,<br>and time left?"])
    next -- yes --> write
    next -- no --> near["Closest saved question<br>on these topics"] --> show
```

Saved questions belong to the exact text of one lecture. When an instructor changes the text, the old questions are no longer used.

Writing a question can take longer than Open edX waits for a reply. So a question is a background job. The quiz starts it as soon as the previous answer arrives, while the student is still reading the explanation:

```python
# app/routers/quiz.py, after an answer was saved
prepare_next_question(
    student_id=req.student_id,
    course_id=req.course_id,
    session_doc=session,
    topic=next_topic,
    difficulty=next_difficulty,
)
```

If the student is faster, the backend replies "still preparing" and the page asks again. It gets the same job and not a new one.

## 2. Checking a new question

A question has to pass two checks.

**Rules** (`app/ai/question_rules.py`) are quick and run first. They look for missing parts, questions about exams and deadlines, hard questions that only ask for a definition, and numbers or terms that are not in the lecture.

**A second model** (`app/ai/second_opinion.py`) gets the lecture text, the question and the four options, but not the right answer. It has to answer the question itself:

```python
if reply.get("supported") is False:
    return "not_supported_by_lecture"
if must_fit_topic and reply.get("about_topic") is not True:
    return "about_another_topic"
if answer != correct_answer:
    return "answer_key_disputed"
if (others & {"A", "B", "C", "D"}) - {correct_answer}:
    return "more_than_one_correct_answer"
return None
```

A question with any of these problems is thrown away. If no model has time to check, the quiz goes on: that student gets the question, but it is not saved for others.

This makes wrong answers less likely. It cannot rule them out, because both models can make the same mistake. That is why students can report a question, and instructors can edit or hide it.

## 3. Changing the level

The level of a student in a topic is a number *M* between 0 and 1. A new topic starts at 0.5, or at the result of the starting test.

**First, a prediction.** How likely is a right answer, given the level and the difficulty *d* from 1 to 5?

```math
P = \frac{1}{1 + e^{-(8(M - 0.5) - b_d)}} \qquad b_d = -2, -1, 0, 1, 2
```

This is the shape of a Rasch model from item response theory, with values set by hand and not estimated from data.

**Then the level moves by the surprise**, where *result* is 1 for right and 0 for wrong:

```math
E = M + 0.6 \cdot w \cdot (\text{result} - P) \qquad M_{new} = 0.85 \cdot M + 0.15 \cdot E
```

The weight *w* comes from two things. Very quick and very slow answers count less, unless the student says they were distracted. An answer the student was sure about counts more than a guess.

For a student at 50%, answering in 15 seconds:

| Answer | New level |
|---|---|
| Right, hard question | 56.6% |
| Right, very easy question | 51.1% |
| Wrong, very easy question | 42.1% |

The thesis used a fixed step of about 0.75 points per right answer, whatever the difficulty. That was too slow: from 50%, it took 14 right answers in a row to reach the next difficulty. Both rules are in `app/services/adaptation.py`, and `MASTERY_RULE=thesis` switches back.

I compared them on simulated students with a known true level, 40 questions each, where a student who does not know the answer still guesses right in a quarter of the cases:

| | Thesis rule | Current rule |
|---|---|---|
| Average error of the level | 0.136 | 0.091 |
| Questions at the ideal difficulty | 29% | 53% |

Students who improve steadily are the exception: the thesis rule follows them a little better (0.051 against 0.073). Run it yourself with `python -m scripts.compare_mastery_rules`. These are simulated students, so this compares the rules and says nothing about learning.

## 4. Choosing what comes next

**Difficulty.** The quiz picks the difficulty where the predicted chance of a right answer is closest to 77.5%, the middle of a target range from 70% to 85%:

```python
for difficulty, b in DIFFICULTY_B.items():
    p = p_correct(theta, b)
    d = abs(p - band_center)
    if d < best_dist:
        best_dist = d
        best_diff = difficulty
```

| Level | Difficulty |
|---|---|
| below 48% | Very easy |
| 48% to 60% | Easy |
| 60% to 73% | Medium |
| 73% to 85% | Hard |
| above 85% | Very hard |

**Topic.** That depends on the mode. Normal practice mixes topics that are ready to grow with weak ones and an occasional strong one. Weakness review rotates through the weakest topics and recent mistakes. Challenge uses the strongest topics.

After every answer the page says in a sentence what comes next and why.

## 5. Helping a student who is stuck

A second mistake on the same topic, or a wrong answer after a long time of thinking, brings an offer: a solved example first, then a similar question to try. It is optional, and it changes neither the score nor the level. The code is in `app/services/recovery.py`.

## 6. Keeping answers and data safe

- **The right answer stays on the server** until the student has answered. One function in the XBlock sends questions to the browser, and it removes the answer first.
- **An answer counts once.** Every question on screen has its own id, so a double click or a lost connection cannot count twice.
- **The backend accepts only Open edX.** Both sides share a secret:

```python
# app/security.py
given = request.headers.get(SECRET_HEADER, "")
if not hmac.compare_digest(given.encode("utf-8"), BACKEND_SECRET.encode("utf-8")):
    return JSONResponse({"detail": "..."}, status_code=401)
```

- **Only course staff** can open or change lectures and questions.
- **The quiz stores an anonymous id** from Open edX and no names. The click tracker is a separate project and does store user names. It is also open to anyone who reaches port 8100, so keep that port private.

## 7. Where to find things

| Folder or file | What is in it |
|---|---|
| `app/routers/` | The HTTP routes, one file per area |
| `app/services/` | Levels, sessions, saved questions, guided steps, mistakes |
| `app/services/adaptation.py` | All the maths on this page. No database and no AI |
| `app/ai/` | Writing, checking and explaining with AI |
| `app/ai/providers.py` | The AI providers, their models and their order |
| `app/courses/csen603/` | Extra rules for the course of the study |
| `demo/` | The demo lecture and the demo AI |
| `scripts/fill_question_bank.py` | Fills the question bank before students arrive |
| `adaptive-quiz-xblock/quiz/quiz.py` | The part that runs inside Open edX |
| `adaptive-quiz-xblock/quiz/static/` | The quiz page and the Studio page |
| `tutor-plugin/`, `connect-openedx.sh` | Connect a local Open edX to the backend |
