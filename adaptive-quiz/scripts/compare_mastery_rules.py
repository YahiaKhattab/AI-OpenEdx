"""Compare the mastery rules on simulated learners.

    python -m scripts.compare_mastery_rules        (from the adaptive-quiz folder)

Each learner has a known true level. A learner answers 40 questions on one topic and
the quiz picks every difficulty as it does in production. A good rule finds the true
level and serves the difficulty that fits it. Simulated learners follow the same
answer model as the quiz, plus optional lucky guesses, so this checks the rules and
does not show that real learners learn more.
"""
import random

from app.services.adaptation import (
    DIFFICULTY_B, MASTERY_RULES, mastery_to_theta, p_correct, select_difficulty, update_mastery,
)

QUESTIONS = 40
RUNS = 400
START = 0.5


def line(first, last):
    return [first + (last - first) * i / (QUESTIONS - 1) for i in range(QUESTIONS)]


LEARNERS = {
    "strong": line(0.80, 0.80),
    "average": line(0.50, 0.50),
    "struggling": line(0.25, 0.25),
    "improving": line(0.40, 0.80),
    "forgetting": line(0.75, 0.45),
}


def simulate(rule, true_levels, guess_chance, rng):
    """Returns (average mastery error, share of questions at the ideal difficulty)."""
    error = ideal = 0
    for _ in range(RUNS):
        mastery = START
        for level in true_levels:
            difficulty = select_difficulty(mastery)
            knows = p_correct(mastery_to_theta(level), DIFFICULTY_B[difficulty])
            correct = rng.random() < guess_chance + (1 - guess_chance) * knows
            mastery = update_mastery(mastery, correct, 15_000, difficulty=difficulty, rule=rule)
            error += abs(mastery - level)
            ideal += difficulty == select_difficulty(level)
    total = RUNS * len(true_levels)
    return error / total, ideal / total


def main():
    for guess_chance in (0.0, 0.25):
        print(f"\nLucky guesses: {guess_chance:.0%}")
        print(f"{'learner':<12}" + "".join(f"{rule + ' error':>18}{'ideal level':>13}" for rule in MASTERY_RULES))
        totals = {rule: [0, 0] for rule in MASTERY_RULES}
        for name, levels in LEARNERS.items():
            row = f"{name:<12}"
            for rule in MASTERY_RULES:
                error, ideal = simulate(rule, levels, guess_chance, random.Random(7))
                totals[rule][0] += error / len(LEARNERS)
                totals[rule][1] += ideal / len(LEARNERS)
                row += f"{error:>18.3f}{ideal:>13.0%}"
            print(row)
        print(f"{'ALL':<12}" + "".join(
            f"{error:>18.3f}{ideal:>13.0%}" for error, ideal in totals.values()))


if __name__ == "__main__":
    main()
