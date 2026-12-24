# Setup with Open edX

This connects the quiz to an Open edX that runs on your own computer with Tutor. I use it on Windows with WSL 2 (Ubuntu) and Docker Desktop. For a quick look without Open edX, use the [demo](../README.md#try-it) instead.

## You need

- Open edX running with [Tutor](https://docs.tutor.edly.io) 21 (`tutor local`). The first installation downloads several GB.
- Python 3.12
- A key from at least one AI provider: Groq, Gemini, Mistral, OpenRouter, Cerebras, Hugging Face or Fireworks. Two providers are better, because one can check what the other wrote.
- A MongoDB. The free plan of MongoDB Atlas is enough, or use the one in Docker (step 4).

## 1. Get the code

```bash
git clone https://github.com/YahiaKhattab/AI-OpenEdx.git
cd AI-OpenEdx
```

## 2. Settings

```bash
cp adaptive-quiz/.env.example adaptive-quiz/.env
```

Open `adaptive-quiz/.env` and fill in `MONGODB_URI` and your AI keys. Leave `BACKEND_SECRET` empty, the next step fills it in. Never commit this file.

## 3. Connect Open edX

Docker has to be running.

```bash
bash connect-openedx.sh
```

The script saves a copy of Tutor's settings first. Then it adds the quiz to Open edX, creates the shared secret, restarts Open edX and checks the result. It ends with:

```
Open edX uses the XBlock from this folder. Now start the backend.
```

You can run it again at any time. If something fails, it prints how to go back.

## 4. Start the backend

With your own MongoDB:

```bash
cd adaptive-quiz
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8100
```

Or in Docker, together with a MongoDB, from the main folder:

```bash
docker compose up --build
```

> [!WARNING]
> Port 8100 must not be reachable from the internet. The click tracker and its dashboard need no login and hold real user names.

## 5. Add the quiz to a course

1. In Studio, open your course, then **Settings > Advanced Settings**.
2. Find **Advanced Module List**, add `"adaptivequiz"` to the list, and save. An empty list becomes `["adaptivequiz"]`.
3. Open a unit, choose **Advanced**, then **Adaptive Quiz**.
4. Press **Edit** on the new block. Under **Lectures**, add a lecture as a PDF or as text. Check the title and topics the AI suggests, then save.
5. Publish the unit and open it as a student.

## Optional

**Fill the question bank before students arrive.** Otherwise the first students wait while questions are written.

```bash
cd adaptive-quiz && source venv/bin/activate
python -m scripts.fill_question_bank YOUR_COURSE_ID --show        # how full is it?
python -m scripts.fill_question_bank YOUR_COURSE_ID --limit 20    # add 20 questions
```

The course id is the one in the block's settings. The script pauses 30 seconds between questions to stay within free AI plans.

**Other settings in `.env`:**

| Setting | What it does |
|---|---|
| `VERIFY_QUESTIONS=false` | Skip the check by a second model. Saves AI calls, but more wrong answers get through |
| `MASTERY_RULE=thesis` | Use the level rule from the thesis |
| `PROVIDER_ORDER=groq,gemini` | Which providers to try first |
| `GROQ_MODELS=...` | Other models for a provider, for example when one is retired |

## After a change in the code

| You changed | Do this |
|---|---|
| `adaptive-quiz/` | Restart the backend. With `--reload` it restarts by itself |
| `adaptive-quiz-xblock/` | `tutor local restart lms cms`, then `Ctrl+Shift+R` in the browser |

## When something does not work

| You see | Likely reason |
|---|---|
| Studio: "The quiz server does not accept this site" | The secrets differ. Run `bash connect-openedx.sh` again and restart the backend |
| No lectures in the quiz | The backend is not running, or the lecture is hidden |
| "Adaptive Quiz" is not in the Advanced list | `adaptivequiz` is missing in the Advanced Module List |
| `No module named 'fastapi'` | The virtual environment is not active: `source venv/bin/activate` |
| Questions take long or fail | Look at the backend's log. `429` means the free limit of an AI provider is used up for now |
| A PDF is refused | It has no text, only scanned images. Paste the text instead |
| Docker on Linux: Open edX cannot reach the backend | `host.docker.internal` may be unknown there. Set another address: `tutor config save --set ADAPTIVEQUIZ_BACKEND_URL=http://YOUR_IP:8100`, then `tutor local restart lms cms` |
