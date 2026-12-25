import os
from collections.abc import Iterable
from pathlib import Path

import pytest

from gates.live_store_answers.expected_answers import named_questions
from gates.live_store_answers.live_store_copy import copy_live_store
from gates.live_store_answers.vartari_command import vartari as run_vartari
from tests.acceptance.support import PREFIXES
from vartari import api
from vartari.kernel.gate import Kernel

QUESTIONS = named_questions(os.environ)
CITING_KEYS = ("unit", "respondsTo", "annotates")
SOURCES_KEY = "sources"
TYPED_UNITS = f"{PREFIXES}SELECT ?unit WHERE {{ ?unit a om:DiscourseUnit . }}"
USER_CHANNEL = "https://w3id.org/vartari/ontology#userChannel"
USER_CONFIRMED_KEYS = ("validated-goals", "completed-tasks")
ASSERTION_KEYS = (*USER_CONFIRMED_KEYS, "current-task")


@pytest.fixture(scope="module")
def resume_store(live_store_copy_source: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    store = tmp_path_factory.mktemp("resume") / "store"
    copy_live_store(live_store_copy_source, store)
    return store


def typed_rows(sparql: str, store: Path) -> list[dict]:
    code, answer = run_vartari(["query", sparql], store)
    assert code == 0, answer
    answered = [rows for rows in answer.values() if isinstance(rows, list)]
    assert len(answered) == 1, answer
    return answered[0]


def cited_units(rows: list[dict]) -> set[str]:
    cited = {row[key] for row in rows for key in CITING_KEYS if row.get(key)}
    return cited | {source for row in rows for source in row.get(SOURCES_KEY, [])}


def recorded_units(questions: Iterable[dict]) -> set[str]:
    return {iri for question in questions for iri in (*question["source_units"], *question["excluded_units"])}


def unwritten_parts(question: dict) -> str:
    return "; ".join(f"{miss['part']}: {miss['reason']}" for miss in question["write_side_misses"])


def test_should_hold_every_recorded_unit_as_a_typed_unit_in_a_copy_of_the_live_store(
    resume_store: Path,
) -> None:
    held = cited_units(typed_rows(TYPED_UNITS, resume_store))
    assert recorded_units(QUESTIONS) - held == set()


def test_should_find_each_quote_verbatim_in_the_source_unit_it_cites(resume_store: Path) -> None:
    with Kernel.open() as kernel, api.open_store(resume_store, kernel) as store:
        texts = {iri: api.unit_text(store, iri) or "" for question in QUESTIONS for iri in question["quotes"]}
    assert {question["key"]: set(question["quotes"]) for question in QUESTIONS} == {
        question["key"]: set(question["source_units"]) for question in QUESTIONS
    }
    assert [
        (question["key"], iri)
        for question in QUESTIONS
        for iri, quote in question["quotes"].items()
        if quote not in texts[iri]
    ] == []


@pytest.mark.parametrize("key", ASSERTION_KEYS)
def test_should_answer_goals_and_tasks_with_assertion_rows_that_carry_their_channel(
    key: str, resume_store: Path
) -> None:
    [question] = [question for question in QUESTIONS if question["key"] == key]
    rows = typed_rows(question["typed_query"], resume_store)
    assert rows
    assert [row for row in rows if not row.get("assertion") or not row.get("channel")] == []
    if key in USER_CONFIRMED_KEYS:
        assert {row["channel"] for row in rows} == {USER_CHANNEL}


@pytest.mark.parametrize("question", QUESTIONS, ids=[question["key"] for question in QUESTIONS])
def test_should_answer_the_resume_question_by_a_typed_query_through_the_cli(question: dict, resume_store: Path) -> None:
    if not question["typed_query"]:
        pytest.fail(f"miss: no typed query: {question['miss_reason']}")
    cited = cited_units(typed_rows(question["typed_query"], resume_store))
    assert question["source_units"]
    assert set(question["source_units"]) - cited == set()
    assert set(question["excluded_units"]) & cited == set()
    if question["write_side_misses"]:
        pytest.fail(f"miss: no source unit: {unwritten_parts(question)}")


@pytest.mark.parametrize(
    "question",
    [question for question in QUESTIONS if question["typed_query"]],
    ids=[question["key"] for question in QUESTIONS if question["typed_query"]],
)
def test_should_answer_the_resume_question_with_exactly_its_expected_assertion_iris(
    question: dict, resume_store: Path
) -> None:
    answered = {row.get("assertion") for row in typed_rows(question["typed_query"], resume_store)}
    assert answered == set(question["expected_assertions"])


@pytest.mark.parametrize(
    "question",
    [question for question in QUESTIONS if question["typed_query"]],
    ids=[question["key"] for question in QUESTIONS if question["typed_query"]],
)
def test_should_select_fewer_units_than_the_store_holds_to_answer_a_resume_question(
    question: dict, resume_store: Path
) -> None:
    held = cited_units(typed_rows(TYPED_UNITS, resume_store))
    assert held - cited_units(typed_rows(question["typed_query"], resume_store))
