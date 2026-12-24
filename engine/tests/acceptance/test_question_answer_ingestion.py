import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from rdflib import Graph, URIRef

from tests.acceptance.support import OM
from tests.acceptance.test_checkpoint import KernelCounter, run
from tests.acceptance.test_going_forward_ingestion import stored_text, the_unit, units_at
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.kernel.tbox import AS
from vartari.store.states import RecordState

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/claude_code/question_answer_session.jsonl"
LABEL = "question_answer_ingestion"
BODY = "## Completed\n\n- question answer ingestion fixture\n"
MESSAGE_TYPES = frozenset({"user", "assistant", "attachment"})


@dataclass(frozen=True)
class Words:
    position: str
    text: str


PROMPT = Words("22222222-2222-4222-8222-000000000001", "Read the synthetic file, then ask me how to go on.")
USERS_WORDS = (
    Words("22222222-2222-4222-8222-000000000008", "(a) Accept"),
    Words("22222222-2222-4222-8222-000000000010", 'Neither: read "third.txt" first,  then\nsay why — 理由も'),
    Words("22222222-2222-4222-8222-000000000012", 'Stop asking; first explain "why"\nin two lines. '),
)
NOT_USERS_WORDS = (
    "22222222-2222-4222-8222-000000000003",
    "22222222-2222-4222-8222-000000000005",
    "22222222-2222-4222-8222-000000000014",
    "22222222-2222-4222-8222-000000000015",
)


def fixture_records() -> dict[str, dict]:
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    return {record["uuid"]: record for record in map(json.loads, lines)}


def nearest_message_record(position: str, records: dict[str, dict]) -> dict | None:
    parent = records.get(records[position].get("parentUuid"))
    while parent is not None and parent["type"] not in MESSAGE_TYPES:
        parent = records.get(parent.get("parentUuid"))
    return parent


def is_model_unit_record(record: dict) -> bool:
    message = record.get("message", {})
    content = message.get("content")
    asks = isinstance(content, list) and any(
        block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion" for block in content
    )
    return record["type"] == "assistant" and (message.get("stop_reason") == "end_turn" or asks)


def checkpoint_with_source(
    capsys: pytest.CaptureFixture[str], kernel: Kernel, store: Path, repository: Path, body: Path
) -> dict:
    argv = ["checkpoint", "--label", LABEL, "--body", str(body), "--source", str(FIXTURE), "--store", str(store)]
    code, compiled = run(capsys, argv, KernelCounter(kernel).opener(), repository)
    assert code == 0, compiled
    return compiled


def read_back(store_dir: Path, kernel: Kernel) -> tuple[Graph, dict[str, RecordState], dict[str, str]]:
    with api.open_store(store_dir, kernel) as store:
        view = api.accepted_view(store)
        units = {unit for position in fixture_records() for unit in units_at(view, position)}
        states = {str(unit): store.state(str(unit)).state for unit in units}
        texts = {str(unit): stored_text(store, unit) for unit in units}
    return view, states, texts


def user_units_at(view: Graph, position: str) -> set[URIRef]:
    return {unit for unit in units_at(view, position) if (unit, OM.channel, OM.userChannel) in view}


@pytest.fixture
def body(tmp_path: Path) -> Path:
    path = tmp_path / "body.md"
    path.write_text(BODY, encoding="utf-8")
    return path


def test_should_leave_each_question_answer_and_rejection_text_as_one_accepted_verbatim_user_unit(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, states, texts = read_back(store, kernel)
    for words in USERS_WORDS:
        unit = the_unit(view, words.position)
        assert states[str(unit)] is RecordState.ACCEPTED, words
        assert texts[str(unit)] == words.text, words
        assert set(view.objects(unit, OM.channel)) == {OM.userChannel}, words


def test_should_link_each_answer_unit_by_in_reply_to_only_to_the_model_unit_of_its_nearest_message_record(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, _, _ = read_back(store, kernel)
    records = fixture_records()
    for words in USERS_WORDS:
        parent = nearest_message_record(words.position, records)
        replied = parent is not None and is_model_unit_record(parent)
        expected = {the_unit(view, parent["uuid"])} if replied else set()
        assert set(view.objects(the_unit(view, words.position), AS.inReplyTo)) == expected, words


def test_should_leave_no_user_unit_for_a_tool_result_that_is_not_the_users_words(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, _, _ = read_back(store, kernel)
    assert user_units_at(view, PROMPT.position) == {the_unit(view, PROMPT.position)}
    for position in NOT_USERS_WORDS:
        assert user_units_at(view, position) == set(), position


def test_should_add_no_duplicate_question_answer_unit_when_the_same_checkpoint_with_source_runs_again(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view_before, _, texts_before = read_back(store, kernel)
    again = checkpoint_with_source(capsys, kernel, store, repository, body)
    view_after, _, texts_after = read_back(store, kernel)
    assert again["ingested"]["staged"] == []
    assert texts_after == texts_before
    for words in USERS_WORDS:
        assert units_at(view_after, words.position) == units_at(view_before, words.position)
        assert units_at(view_after, words.position) == {the_unit(view_after, words.position)}
