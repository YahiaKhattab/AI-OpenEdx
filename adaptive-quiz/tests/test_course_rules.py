"""The study used the course CSEN603, and some rules are only for it. Other courses must not notice them."""
import pytest

from app.ai.question_prompt import build_question_prompt
from app.ai.question_rules import validate_question
from app.courses.csen603.course import git_topic_bucket, is_csen603_git_workflow_scope

GIT = ("Git is a distributed version control system. Developers commit to a local repository, push to a remote "
       "repository, pull changes, and merge a branch into the mainline. ") * 20
RECURSION = "A recursive function calls itself. A base case stops the recursion. " * 20
WRONG_ACTION = {  # the right key would be A
    "question": "Your teammates do not see a commit that you made this morning. What should happen next?",
    "options": {"A": "Push the commit to the remote repository", "B": "Pull the latest changes from the remote",
                "C": "Delete the local repository", "D": "Rename the current branch"},
    "correct_answer": "B", "explanation": "Pull the changes.", "topic": "Local vs Remote", "difficulty": 3}


@pytest.mark.parametrize("course, is_checked", [("CSEN603", True), ("csen 603 - Spring", True), ("CSEN604", False), (None, False)])
def test_git_answers_are_only_checked_for_csen603(course, is_checked):
    reasons = validate_question(dict(WRONG_ACTION), GIT, course_id=course)[1]
    assert any(reason.startswith("git_") for reason in reasons) is is_checked


@pytest.mark.parametrize("course, has_style", [("CSEN603", True), ("ALG", False), (None, False)])
@pytest.mark.parametrize("profile", ["default", "diagnostic", "git_challenge"])
def test_the_course_style_is_only_in_prompts_for_csen603(course, has_style, profile):
    for difficulty in range(1, 6):
        prompt = build_question_prompt("Recursion", difficulty, RECURSION, course, profile)
        assert ("CSEN603" in prompt) is has_style
        assert "Topic: Recursion" in prompt and RECURSION.strip() in prompt


def test_git_lectures_are_recognised_by_their_text():
    assert is_csen603_git_workflow_scope("CSEN603", "Teamwork", GIT)
    assert not is_csen603_git_workflow_scope("CSEN603", "Recursion", RECURSION)
    assert not is_csen603_git_workflow_scope("ALG", "Teamwork", GIT)


@pytest.mark.parametrize("topic, bucket", [
    ("Version Control", "distributed_vcs"), ("Working with a branch", "branching_and_merging"),
    ("Merge Conflicts", "merge_conflicts"), ("CI/CD", "ci_cd_fundamentals"), ("Recursion", None)])
def test_git_topics_have_one_name(topic, bucket):
    assert git_topic_bucket(topic) == bucket
