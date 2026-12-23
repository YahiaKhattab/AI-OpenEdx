from typing import Literal

from pydantic import BaseModel, Field, model_validator


class QuestionReport(BaseModel):
    student_id: str
    course_id:  str
    reason:     Literal["wrong_answer", "unclear", "not_in_lecture"]
    # The question as the student saw it.
    question:   dict


class QuestionEdit(BaseModel):
    question_id:    str
    question:       str = Field(min_length=5, max_length=2000)
    options:        dict[str, str]
    correct_answer: str
    explanation:    str = Field(min_length=5, max_length=3000)

    @model_validator(mode="after")
    def check_options(self):
        self.question = self.question.strip()
        self.explanation = self.explanation.strip()
        self.options = {letter: " ".join(text.split()) for letter, text in self.options.items()}
        if sorted(self.options) != ["A", "B", "C", "D"] or not all(self.options.values()):
            raise ValueError("Please fill in all four options.")
        if len({text.lower() for text in self.options.values()}) < 4:
            raise ValueError("Two options are the same.")
        if self.correct_answer not in self.options:
            raise ValueError("Please choose the right answer.")
        return self


class QuestionVisibility(BaseModel):
    question_id: str
    hidden:      bool


class QuestionId(BaseModel):
    question_id: str
