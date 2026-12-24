# AI-OpenEdx

[![Tests](https://github.com/YahiaKhattab/AI-OpenEdx/actions/workflows/tests.yml/badge.svg)](https://github.com/YahiaKhattab/AI-OpenEdx/actions/workflows/tests.yml)

A quiz for [Open edX](https://openedx.org) that writes its questions from the course's own lectures and adjusts to each student while they answer.

![A student gave a wrong answer. The page explains it, shows how the level in this topic changed and why, and suggests a next step.](docs/images/answer.png)

It started as my bachelor thesis at the German University in Cairo (GUC), where students used it in a Software Engineering course in 2026. Since then I have rebuilt large parts of it, mostly to fix what those students complained about.

**Try it without any AI key:** [run the demo in Docker](#try-it).

## Why

Most quizzes in a learning platform ask everyone the same questions. Strong students get bored, others get lost, and a wrong answer often ends with just the right letter.

This project treats a quiz as a loop. It asks something that fits the student, looks at how they answered, explains, and chooses the next question from that. Students stay in control: the quiz suggests a next step but never forces one. There are no streaks, points or leaderboards, on purpose.

## Features

**For students**
- Questions written from the lectures they choose, with a short starting test for each new lecture
- Three modes: normal practice, weakness review, and challenge, which opens at a high enough level
- After every answer: an explanation, the new level in that topic, and the reason it changed
- More help on request: step by step, an analogy, a link to an earlier topic, a similar question
- Guided steps when stuck: a solved example, then one to try
- Progress page with levels, past mistakes and past sessions; unfinished quizzes can be continued
- Dark mode, read aloud, keyboard use, and small screens

**For instructors, inside Studio**
- Add a lecture as a PDF or text; the AI suggests a title and topics
- Search, edit or hide every saved question
- See which questions students reported, and why

**Behind the scenes**
- A second AI model answers each new question without seeing the key. If the two disagree, the question is thrown away
- Checked questions are saved and shared, so later students get them without waiting
- Seven AI providers; when one fails or is busy, the next one takes over

## Screenshots

From my own Open edX, with a test account.

| | |
|---|---|
| ![Start page with lectures, modes and number of questions](docs/images/start.png) **Start:** choose lectures, a mode and a length | ![A correct answer with a step by step explanation](docs/images/step-by-step.png) **Step by step:** one step at a time |
| ![Progress page with levels per topic and mistakes to review](docs/images/progress.png) **Progress:** weakest topics first | ![List of questions in Studio](docs/images/studio.png) **Studio:** instructors check the questions |

## How it works

```mermaid
flowchart TB
    student([Student]) --> xblock
    instructor([Instructor]) --> xblock
    xblock["XBlock inside Open edX<br>quiz and Studio page"] -- "HTTP, shared secret" --> api
    api["FastAPI backend<br>levels, sessions, questions"] --> mongo[("MongoDB")]
    api --> writer["AI model 1<br>writes a question"]
    writer --> checker["AI model 2<br>answers it without the key"]
    checker -- "same answer: save it" --> mongo
```

The quiz keeps a level between 0 and 1 for every topic. Before each answer it predicts how likely the student is to be right. The level moves only as far as the answer was a surprise:

```python
# adaptive-quiz/app/services/adaptation.py
predicted = p_correct(mastery_to_theta(mastery), DIFFICULTY_B[difficulty])
return mastery + SURPRISE_FACTOR * weight * (float(correct) - predicted)
```

A hard question answered right raises the level a lot, an easy one barely. Response time and how sure the student felt decide how much one answer counts. The rules are plain code and not a trained model, so the quiz can always say why a level changed.

More: [how the pieces work, with code](docs/how-it-works.md).

## Built with

| Part | Technology |
|---|---|
| Quiz inside Open edX | Custom XBlock: Python 3.11, plain JavaScript and CSS. Open edX Ulmo, run with Tutor 21 |
| Backend | Python 3.12, FastAPI, Pydantic, HTTPX |
| Data | MongoDB; SQLite for the click tracker |
| AI | Groq, Gemini, Mistral, OpenRouter, Cerebras, Hugging Face or Fireworks |
| Tests and tools | pytest, Docker Compose, GitHub Actions |

## Try it

### The demo: no Open edX, no keys

You need [Docker](https://docs.docker.com/get-docker/) with Compose 2.24.4 or newer.

```bash
git clone https://github.com/YahiaKhattab/AI-OpenEdx.git
cd AI-OpenEdx
docker compose -f docker-compose.yml -f docker-compose.demo.yml up --build --detach --wait
docker compose -f docker-compose.yml -f docker-compose.demo.yml exec backend python -m demo.play_quiz
```

It plays one short quiz in the terminal and prints how the level moves. A small demo AI with 17 questions I wrote by hand takes the place of a real one, so this shows how the quiz adapts and not how good AI questions are.

To remove it again:

```bash
docker compose -f docker-compose.yml -f docker-compose.demo.yml down --volumes
```

### The real quiz in Open edX

You need Open edX running with [Tutor](https://docs.tutor.edly.io) 21, and a key from at least one AI provider. Several have a free plan. Then follow the [setup guide](docs/setup.md).

> [!WARNING]
> Do not put port 8100 on the open internet. The quiz itself needs a secret, but the click tracker and its dashboard do not, and they store real user names.

## API

Open edX talks to the backend over HTTP. The main routes, all under `/api/quiz`:

| Route | What it does |
|---|---|
| `POST /session/start` | Start a session, or say which lectures need a starting test first |
| `POST /generate` | Get the next question |
| `POST /submit` | Send an answer; returns the new level, the reason, and what comes next |
| `POST /support/explain_step_by_step` | Explain an answer in steps |
| `GET /mastery/{student}/{course}` | Levels per topic |
| `POST /content/parse` | Read a lecture PDF and suggest a title and topics |

[All routes, with an example](docs/api.md). While the backend runs, `http://localhost:8100/docs` lists them too.

## Tests

396 automated tests: 322 for the backend and 74 for the XBlock. They need no internet, database or AI key. GitHub also starts everything in Docker after each push and plays a whole quiz.

```bash
cd adaptive-quiz
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```

A few examples of what they check:
- A repeated or double-clicked answer counts once.
- The right answer is not sent to the browser before the student has answered.
- A question whose answer the second model disputes is thrown away.
- When a provider returns an error, the next one is tried. This is tested for every feature that uses AI.
- Only course staff can change lectures and questions.

I also checked the pages in a real browser at four widths with axe-core, which found no WCAG A or AA violations. That does not replace testing with a real screen reader.

## What the study found

Students used the **thesis version** in May and June 2026. 25 of them answered a survey (scale 1 to 5).

| | Average |
|---|---|
| Questions were relevant | 3.88 |
| Easy to use | 3.85 |
| Feedback was useful | 3.68 |
| Satisfied overall | 3.40 |
| Trust, fairness and adapting | 3.25 |

40% reported high frustration. In their comments, students named wrong answers, slow loading and questions that did not appear. The survey is small, and there was no comparison with a normal quiz, so it says nothing about whether students learned more.

### What changed after it

| Complaint or weakness | Now |
|---|---|
| Wrong answers | A second model checks new questions, and students can report one |
| Waiting | Questions are saved and shared, and the next one is prepared while the student reads |
| Questions that failed to load | One provider's error no longer stops the others |
| The level hardly moved | New rule. On simulated students, its average error is 0.091 instead of 0.136 |
| Crowded pages | All pages redesigned |
| Hard to install, no tests | Docker, a setup script, and the tests above |

No new study has been done, so I cannot say yet how much this helps real students. The version from the thesis is still here as the tag [`thesis-version`](https://github.com/YahiaKhattab/AI-OpenEdx/tree/thesis-version), and `MASTERY_RULE=thesis` brings back its level rule.

## Status and known issues

It works, but it is not ready for a large course. What I know is missing or weak:

- AI questions can still be wrong. The second model makes that less likely, but it can make mistakes too.
- Free AI plans allow only a few requests per minute. New questions can take 20 to 30 seconds then.
- Multiple choice only. Results do not go to the Open edX gradebook, because this is for practice.
- PDFs need real text. Scanned pages are not read.
- The backend must run as a single process, because prepared questions live in its memory.
- Some extra rules for questions about Git apply only to the course of the study. They have their own folder, `app/courses/csen603`.
- Not tested yet: many students at once, and a real screen reader.

## Code style

- **Python:** PEP 8, `snake_case` names, type hints, small modules named after their job
- **JavaScript:** `camelCase`, no framework, and everything stays inside the block so it cannot disturb Open edX
- **CSS:** every rule starts with `#aq-root` or `#aq-studio`, for the same reason
- **Tests:** the name of a test is a sentence that says what must be true

## Contributing

Issues and pull requests are welcome. Good places to start: support for scanned PDFs, a second question type, or a test with a screen reader. For anything larger, please open an issue first. Run the tests before you send a change, and add one for what you fixed.

## Credits

- **Yahia Khattab:** quiz, backend, XBlock and thesis, *Design and Implementation of an AI-Powered Adaptive Quiz Generation System for Personalized Learning* (GUC, 2026), supervised by Assoc. Prof. Mervat Abulkheir and Eng. Aml Yasser.
- **[Nadine Amr](https://github.com/nadineamr2003/AI-openedx):** the click tracker and its dashboard (`tracker.js`, `analytics.html`, `routers/analytics.py`, `db/sqlite.py`, `main.html`). She studied how students used this quiz in her own thesis.
- Built on [Open edX](https://openedx.org), [Tutor](https://docs.tutor.edly.io), [FastAPI](https://fastapi.tiangolo.com), [MongoDB](https://www.mongodb.com) and [pypdf](https://pypdf.readthedocs.io).

This is a student project and not an official product of the GUC or Open edX.

## License

No license has been chosen yet, so all rights are reserved for now. `adaptive-quiz/main.html` is a modified file from Open edX and stays under the [AGPL-3.0](https://github.com/openedx/edx-platform/blob/master/LICENSE).
