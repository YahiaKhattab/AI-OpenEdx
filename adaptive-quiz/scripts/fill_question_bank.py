"""Fill the question bank before learners need it.

    python -m scripts.fill_question_bank CSEN603               # up to 10 new questions
    python -m scripts.fill_question_bank CSEN603 --limit 40 --per-level 3
    python -m scripts.fill_question_bank CSEN603 --show        # only count, no AI calls

It writes one question at a time and waits in between, so it stays inside the free AI limits.
Run it again later to continue: it always starts with the topics that have the fewest questions.
"""
import argparse
import asyncio

from app.db import mongodb
from app.services import question_bank
from app.services.question_writer import write_question

LEVELS = (1, 2, 3, 4, 5)
FAILURES_BEFORE_STOPPING = 3


async def find_gaps(course_id: str, per_level: int) -> tuple[list[dict], int]:
    """Every topic and difficulty with too few questions, emptiest first, and the total in the bank."""
    db = mongodb.get_db()
    gaps, total = [], 0
    async for lecture in db.course_content.find({"course_id": course_id, "active": True}):
        text = str(lecture.get("source_text") or "")
        for topic in dict.fromkeys(str(name).strip() for name in lecture.get("topics") or []):
            if not text.strip() or not topic:
                continue
            for difficulty in LEVELS:
                have = await db.question_bank.count_documents({
                    "course_id": course_id, "topic": topic, "difficulty": difficulty,
                    "lecture_key": question_bank.lecture_key(
                        await question_bank.lecture_text_for(course_id, topic, text)),
                    "version": question_bank.BANK_VERSION,
                })
                total += have
                if have < per_level:
                    gaps.append({"have": have, "topic": topic, "difficulty": difficulty, "source_text": text})
    # Levels 2 to 4 come first: that is where most learners are.
    gaps.sort(key=lambda gap: (gap["have"], abs(gap["difficulty"] - 3)))
    return gaps, total


async def fill(course_id: str, *, limit: int, per_level: int, pause: float) -> int:
    added = failures = 0
    skipped = set()
    while added < limit and failures < FAILURES_BEFORE_STOPPING:
        gaps, _ = await find_gaps(course_id, per_level)
        gap = next((gap for gap in gaps if (gap["topic"], gap["difficulty"]) not in skipped), None)
        if gap is None:
            break
        name = f"{gap['topic']}, difficulty {gap['difficulty']}"
        size = await mongodb.get_db().question_bank.count_documents({})
        try:
            question = await write_question(
                student_id="", course_id=course_id, topic=gap["topic"],
                difficulty=gap["difficulty"], source_text=gap["source_text"])
            problem = "no second AI was free to check it" if question.get("verified") is False else ""
        except ValueError:
            question, problem = {}, "no AI wrote a usable question"
        if not problem and await mongodb.get_db().question_bank.count_documents({}) == size:
            problem = "the bank already has it"
        if problem or question["difficulty"] != gap["difficulty"]:  # do not get stuck on one topic
            skipped.add((gap["topic"], gap["difficulty"]))
        if problem:
            failures += 1
            print(f"  skipped  {name}: {problem}")
        else:
            failures = 0
            added += 1
            print(f"  added    {name}")
        await asyncio.sleep(pause)
    if failures >= FAILURES_BEFORE_STOPPING:
        print("Stopped after three problems in a row. The free limits are probably used up; try again later.")
    return added


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("course_id")
    parser.add_argument("--limit", type=int, default=10, help="most questions to add in this run (default 10)")
    parser.add_argument("--per-level", type=int, default=2, help="questions wanted per topic and difficulty (default 2)")
    parser.add_argument("--pause", type=float, default=30, help="seconds between questions (default 30)")
    parser.add_argument("--show", action="store_true", help="only show how full the bank is")
    args = parser.parse_args()

    await mongodb.connect_db()
    try:
        if not args.show:
            added = await fill(args.course_id, limit=args.limit, per_level=args.per_level, pause=args.pause)
            print(f"Added {added} questions.")
        gaps, total = await find_gaps(args.course_id, args.per_level)
        print(f"The bank has {total} questions for {args.course_id}. {len(gaps)} topic levels have fewer than {args.per_level}.")
    finally:
        await mongodb.close_db()


if __name__ == "__main__":
    asyncio.run(main())
