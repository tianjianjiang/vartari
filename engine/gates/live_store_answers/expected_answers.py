"""The expected answers that the live-store answers gate checks a store copy against, named explicitly.

The file quotes source units of its owner's sessions verbatim, so it stays outside the repository: name it in
VARTARI_EXPECTED_ANSWERS. A missing name, a missing file or a file that is not a list of questions is a failure,
never a skip.
"""

import json
from collections.abc import Mapping
from pathlib import Path

EXPECTED_ANSWERS_ENV = "VARTARI_EXPECTED_ANSWERS"
QUESTIONS_KEY = "questions"
QUESTION_FIELDS = (
    "key",
    "typed_query",
    "miss_reason",
    "source_units",
    "excluded_units",
    "quotes",
    "write_side_misses",
)
TYPED_QUESTION_FIELDS = ("expected_assertions",)


class ExpectedAnswersError(ValueError):
    pass


def named_expected_answers(environ: Mapping[str, str]) -> Path:
    named = environ.get(EXPECTED_ANSWERS_ENV)
    if not named:
        raise ExpectedAnswersError(
            f"no expected answers named: set {EXPECTED_ANSWERS_ENV} to the file of expected answers"
        )
    path = Path(named).expanduser()
    if not path.is_file():
        raise ExpectedAnswersError(f"{EXPECTED_ANSWERS_ENV}={named} is not a file")
    return path


def missing_fields(question: object) -> list[str]:
    if not isinstance(question, dict):
        return list(QUESTION_FIELDS)
    wanted = (*QUESTION_FIELDS, *(TYPED_QUESTION_FIELDS if question.get("typed_query") else ()))
    return [field for field in wanted if field not in question]


def load_questions(path: Path) -> list[dict]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ExpectedAnswersError(f"{EXPECTED_ANSWERS_ENV}={path} is not JSON: {error}") from error
    questions = document.get(QUESTIONS_KEY) if isinstance(document, dict) else None
    if not isinstance(questions, list) or not questions:
        raise ExpectedAnswersError(f"{EXPECTED_ANSWERS_ENV}={path} holds no list of {QUESTIONS_KEY}")
    incomplete = [
        f"question {position} lacks {', '.join(missing)}"
        for position, question in enumerate(questions, start=1)
        if (missing := missing_fields(question))
    ]
    if incomplete:
        raise ExpectedAnswersError(f"{EXPECTED_ANSWERS_ENV}={path}: {'; '.join(incomplete)}")
    return questions


def named_questions(environ: Mapping[str, str]) -> list[dict]:
    return load_questions(named_expected_answers(environ))
