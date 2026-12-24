import json
from pathlib import Path

import pytest

from gates.live_store_answers.expected_answers import (
    EXPECTED_ANSWERS_ENV,
    ExpectedAnswersError,
    load_questions,
    named_expected_answers,
    named_questions,
)

TYPED_QUESTION = {
    "key": "current-task",
    "typed_query": "SELECT ?assertion WHERE { ?assertion ?relation ?task . }",
    "miss_reason": "",
    "source_units": ["urn:uuid:00000000-0000-4000-8000-000000000001"],
    "excluded_units": [],
    "quotes": {"urn:uuid:00000000-0000-4000-8000-000000000001": "run the resume check"},
    "write_side_misses": [],
    "expected_assertions": ["urn:uuid:00000000-0000-4000-8000-000000000002"],
}
UNTYPED_QUESTION = {
    "key": "location",
    "typed_query": "",
    "miss_reason": "no relation states where the work is",
    "source_units": [],
    "excluded_units": [],
    "quotes": {},
    "write_side_misses": [],
}


def written(path: Path, document: object) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_should_fail_naming_the_variable_when_no_expected_answers_are_named() -> None:
    with pytest.raises(ExpectedAnswersError, match=EXPECTED_ANSWERS_ENV):
        named_expected_answers({"VARTARI_STORE": "/somewhere/else"})


def test_should_fail_naming_the_path_when_the_named_file_is_absent(tmp_path: Path) -> None:
    absent = tmp_path / "absent.json"
    with pytest.raises(ExpectedAnswersError, match=f"{EXPECTED_ANSWERS_ENV}=.*absent.json is not a file"):
        named_expected_answers({EXPECTED_ANSWERS_ENV: str(absent)})


def test_should_give_the_named_file(tmp_path: Path) -> None:
    path = written(tmp_path / "expected.json", {"questions": [TYPED_QUESTION]})
    assert named_expected_answers({EXPECTED_ANSWERS_ENV: str(path)}) == path


def test_should_load_the_questions_of_the_named_file(tmp_path: Path) -> None:
    path = written(tmp_path / "expected.json", {"design": {}, "questions": [TYPED_QUESTION, UNTYPED_QUESTION]})
    assert named_questions({EXPECTED_ANSWERS_ENV: str(path)}) == [TYPED_QUESTION, UNTYPED_QUESTION]


def test_should_fail_when_the_named_file_is_not_json(tmp_path: Path) -> None:
    path = tmp_path / "expected.json"
    path.write_text("questions: none", encoding="utf-8")
    with pytest.raises(ExpectedAnswersError, match="is not JSON"):
        load_questions(path)


@pytest.mark.parametrize("document", [{}, {"questions": []}, {"questions": {"key": "location"}}, ["location"]])
def test_should_fail_when_the_named_file_holds_no_list_of_questions(tmp_path: Path, document: object) -> None:
    path = written(tmp_path / "expected.json", document)
    with pytest.raises(ExpectedAnswersError, match="holds no list of questions"):
        load_questions(path)


def test_should_fail_naming_the_fields_a_question_lacks(tmp_path: Path) -> None:
    without_quotes = {field: value for field, value in UNTYPED_QUESTION.items() if field != "quotes"}
    path = written(tmp_path / "expected.json", {"questions": [TYPED_QUESTION, without_quotes]})
    with pytest.raises(ExpectedAnswersError, match="question 2 lacks quotes"):
        load_questions(path)


def test_should_fail_when_a_typed_question_lacks_its_expected_assertions(tmp_path: Path) -> None:
    without_assertions = {field: value for field, value in TYPED_QUESTION.items() if field != "expected_assertions"}
    path = written(tmp_path / "expected.json", {"questions": [without_assertions]})
    with pytest.raises(ExpectedAnswersError, match="question 1 lacks expected_assertions"):
        load_questions(path)
