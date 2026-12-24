from dataclasses import dataclass
from pathlib import Path

import pytest
from rdflib import Graph, Literal, URIRef

from tests.acceptance.support import OM
from tests.acceptance.test_checkpoint import KernelCounter, run
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.kernel.tbox import AS
from vartari.store.states import RecordState

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/claude_code/going_forward_session.jsonl"
LABEL = "going_forward_ingestion"
BODY = "## Completed\n\n- going-forward ingestion fixture\n"


@dataclass(frozen=True)
class Prompt:
    position: str
    text: str
    replies_to: str | None


FIRST_ANSWER = "11111111-1111-4111-8111-000000000004"
SECOND_ANSWER = "11111111-1111-4111-8111-000000000007"
PROMPTS = (
    Prompt(
        "11111111-1111-4111-8111-000000000001",
        'First prompt:  keep "quotes", it\'s two  spaces\nand a second line ',
        None,
    ),
    Prompt("11111111-1111-4111-8111-000000000006", "次は？ the second prompt \\ here", FIRST_ANSWER),
    Prompt("11111111-1111-4111-8111-000000000008", "ok", SECOND_ANSWER),
)
ANSWERS = {FIRST_ANSWER: "First answer: done.\n", SECOND_ANSWER: "Second answer."}


def checkpoint_with_source(
    capsys: pytest.CaptureFixture[str], kernel: Kernel, store: Path, repository: Path, body: Path
) -> dict:
    argv = ["checkpoint", "--label", LABEL, "--body", str(body), "--source", str(FIXTURE), "--store", str(store)]
    code, compiled = run(capsys, argv, KernelCounter(kernel).opener(), repository)
    assert code == 0, compiled
    return compiled


def units_at(view: Graph, position: str) -> set[URIRef]:
    return {
        unit
        for unit in view.subjects(OM.sourceCoordinates, None)
        for coordinates in view.objects(unit, OM.sourceCoordinates)
        if (coordinates, OM.positionInContainer, Literal(position)) in view
    }


def stored_text(store: api.Store, unit: URIRef) -> str:
    return store.content(store.record_entry(str(unit)).content_sha256).decode("utf-8")


def read_back(store_dir: Path, kernel: Kernel) -> tuple[Graph, dict[str, RecordState], dict[str, str]]:
    with api.open_store(store_dir, kernel) as store:
        view = api.accepted_view(store)
        positions = [prompt.position for prompt in PROMPTS] + list(ANSWERS)
        units = {unit for position in positions for unit in units_at(view, position)}
        states = {str(unit): store.state(str(unit)).state for unit in units}
        texts = {str(unit): stored_text(store, unit) for unit in units}
    return view, states, texts


@pytest.fixture
def body(tmp_path: Path) -> Path:
    path = tmp_path / "body.md"
    path.write_text(BODY, encoding="utf-8")
    return path


def the_unit(view: Graph, position: str) -> URIRef:
    found = units_at(view, position)
    assert len(found) == 1, (position, found)
    return next(iter(found))


def test_should_leave_every_user_prompt_as_one_accepted_verbatim_user_unit_after_a_checkpoint_with_source(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, states, texts = read_back(store, kernel)
    for prompt in PROMPTS:
        unit = the_unit(view, prompt.position)
        assert states[str(unit)] is RecordState.ACCEPTED, prompt
        assert texts[str(unit)] == prompt.text, prompt
        assert set(view.objects(unit, OM.channel)) == {OM.userChannel}, prompt


def test_should_leave_every_end_of_turn_model_text_as_one_accepted_verbatim_model_unit(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, states, texts = read_back(store, kernel)
    for position, text in ANSWERS.items():
        unit = the_unit(view, position)
        assert states[str(unit)] is RecordState.ACCEPTED, position
        assert texts[str(unit)] == text, position
        assert set(view.objects(unit, OM.channel)) == {OM.modelChannel}, position


def test_should_link_each_user_unit_by_in_reply_to_to_the_model_unit_its_parent_uuid_chain_gives(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, _, _ = read_back(store, kernel)
    for prompt in PROMPTS:
        expected = set() if prompt.replies_to is None else {the_unit(view, prompt.replies_to)}
        assert set(view.objects(the_unit(view, prompt.position), AS.inReplyTo)) == expected, prompt


def test_should_add_no_duplicate_unit_when_the_same_checkpoint_with_source_runs_again(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    first = checkpoint_with_source(capsys, kernel, store, repository, body)
    view_before, _, texts_before = read_back(store, kernel)
    again = checkpoint_with_source(capsys, kernel, store, repository, body)
    view_after, _, texts_after = read_back(store, kernel)
    assert first["ingested"]["staged"] != []
    assert again["ingested"]["staged"] == []
    assert texts_after == texts_before
    for position in [prompt.position for prompt in PROMPTS] + list(ANSWERS):
        assert units_at(view_after, position) == units_at(view_before, position) == {the_unit(view_after, position)}
