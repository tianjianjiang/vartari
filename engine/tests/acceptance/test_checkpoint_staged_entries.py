import contextlib
import json
import sqlite3
from pathlib import Path

import pytest

from tests.acceptance.support import (
    annotation_answers,
    dialogue_act,
    function_class,
    function_query,
    new_iri,
    turtle,
)
from tests.acceptance.test_checkpoint import (
    CHECKPOINT_BODY,
    LABEL,
    MODEL_PROPOSAL,
    USER_TURN,
    KernelCounter,
    chain_length,
    note_text,
    run,
)
from vartari.api import open_store
from vartari.kernel.gate import Kernel
from vartari.kernel.hermit_client import HermitServerError
from vartari.ontology import tbox_graph

PREFIXED_DANGLING_ANNOTATION = """
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix r: <urn:uuid:> .
r:0b0b0b0b-0000-4000-8000-000000000001 a om:DiscourseAnnotation ;
    om:annotates r:0b0b0b0b-0000-4000-8000-00000000dead .
"""


@pytest.fixture
def counter(kernel: Kernel) -> KernelCounter:
    return KernelCounter(kernel)


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "store"


def act(annotation: str, unit: str, name: str) -> str:
    return turtle(dialogue_act(annotation, unit, function_class(tbox_graph(), name)))


def note_turtle(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path, data: str
) -> None:
    source = store.parent / "block.ttl"
    source.write_text(data, encoding="utf-8")
    code, staged = run(capsys, ["note", str(source), "--store", str(store)], counter.opener(), repository)
    assert code == 0, staged


def checkpoint(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path, *extra: str
) -> tuple[int, dict]:
    argv = ["checkpoint", "--label", LABEL, "--store", str(store), *extra]
    return run(capsys, argv, counter.opener(), repository)


def acts_of(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path, name: str
) -> set[str]:
    argv = ["query", function_query(name), "--store", str(store)]
    code, answered = run(capsys, argv, counter.opener(), repository)
    assert code == 0, answered
    return set(annotation_answers(answered["annotations"]))


def body_file(tmp_path: Path) -> str:
    body = tmp_path / "body.md"
    body.write_text(CHECKPOINT_BODY, encoding="utf-8")
    return str(body)


def journal_bytes(store: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in (store / "journal").iterdir()}


def test_should_keep_a_staged_block_with_a_reason_when_its_record_is_accepted_with_other_content(
    store: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    annotation = new_iri()
    note_turtle(capsys, counter, store, repository, act(annotation, user, "Instruct"))
    assert checkpoint(capsys, counter, store, repository)[0] == 0
    changed = act(annotation, user, "Inform")
    note_turtle(capsys, counter, store, repository, changed)
    code, compiled = checkpoint(capsys, counter, store, repository)
    assert code == 1
    assert [block["verdict"] for block in compiled["blocks"]] == ["rejected"]
    [entry] = compiled["journal"]
    assert entry["body"] == changed
    assert entry["reasons"] == [f"{annotation} is already accepted with other content"]
    assert acts_of(capsys, counter, store, repository, "Instruct") == {annotation}
    assert acts_of(capsys, counter, store, repository, "Inform") == set()


def test_should_not_compile_an_annotation_twice_when_the_process_ended_after_the_commit(
    store: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    note_turtle(capsys, counter, store, repository, act(new_iri(), user, "Instruct"))
    staged = journal_bytes(store)
    assert checkpoint(capsys, counter, store, repository)[0] == 0
    for name, content in staged.items():
        (store / "journal" / name).write_bytes(content)
    before = chain_length(store)
    code, again = checkpoint(capsys, counter, store, repository)
    assert code == 0, again
    assert (again["blocks"], again["journal"]) == ([], [])
    assert chain_length(store) == before


def test_should_keep_a_block_with_a_reason_when_it_restates_an_accepted_record_beside_a_new_one(
    tmp_path: Path, store: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    accepted, added = new_iri(), new_iri()
    first = act(accepted, user, "Instruct")
    note_turtle(capsys, counter, store, repository, first)
    assert checkpoint(capsys, counter, store, repository)[0] == 0
    note_turtle(capsys, counter, store, repository, first + act(added, user, "Inform"))
    other = note_text(capsys, counter, store, repository, MODEL_PROPOSAL, "model")
    code, compiled = checkpoint(capsys, counter, store, repository, "--body", body_file(tmp_path))
    assert code == 1
    assert {block["verdict"] for block in compiled["blocks"]} == {"accepted", "rejected"}
    assert compiled["checkpoint"] is not None
    [entry] = compiled["journal"]
    assert entry["reasons"] == [f"{accepted} is already accepted, and the block holds other records that are not"]
    with open_store(store) as opened:
        assert opened.state(other).state.value == "accepted"
        assert opened.record_entry(added) is None


def test_should_compile_the_other_blocks_at_every_checkpoint_when_a_rejected_block_names_its_record_by_a_prefix(
    tmp_path: Path, store: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    note_turtle(capsys, counter, store, repository, PREFIXED_DANGLING_ANNOTATION)
    body = body_file(tmp_path)
    rejected = []
    for text in (USER_TURN, MODEL_PROPOSAL, CHECKPOINT_BODY):
        note_text(capsys, counter, store, repository, text, "user")
        code, compiled = checkpoint(capsys, counter, store, repository, "--body", body)
        assert code == 1, compiled
        assert sorted(block["verdict"] for block in compiled["blocks"]) == ["accepted", "rejected"]
        assert compiled["checkpoint"] is not None
        [entry] = compiled["journal"]
        assert entry["reasons"]
        rejected += [block["records"][0] for block in compiled["blocks"] if block["verdict"] == "rejected"]
    assert len(set(rejected)) == len(rejected)


def test_should_keep_a_block_with_a_reason_and_compile_the_others_when_the_reasoner_fails_on_it(
    store: Path,
    repository: Path,
    counter: KernelCounter,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    annotation = new_iri()
    note_turtle(capsys, counter, store, repository, act(annotation, user, "Instruct"))
    propose_batch = Kernel.propose_batch

    def failing(kernel, opened, candidates):  # type: ignore[no-untyped-def]
        if [candidate.record_iri for candidate in candidates] == [annotation]:
            raise HermitServerError("the reasoner cannot read this block")
        return propose_batch(kernel, opened, candidates)

    monkeypatch.setattr(Kernel, "propose_batch", failing)
    code, compiled = checkpoint(capsys, counter, store, repository)
    assert code == 1
    assert [block["verdict"] for block in compiled["blocks"]] == ["accepted", "rejected"]
    assert compiled["journal"][0]["reasons"] == ["HermitServerError: the reasoner cannot read this block"]


def test_should_brake_and_leave_the_journal_and_the_chain_untouched_when_a_chain_row_was_altered(
    tmp_path: Path, store: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    note_text(capsys, counter, store, repository, USER_TURN, "user")
    assert checkpoint(capsys, counter, store, repository)[0] == 0
    note_text(capsys, counter, store, repository, MODEL_PROPOSAL, "model")
    with contextlib.closing(sqlite3.connect(store / "ledger.db")) as ledger, ledger:
        ledger.execute("UPDATE chain SET at = '2020-01-01T00:00:00+00:00' WHERE seq = 1")
    staged, before = journal_bytes(store), chain_length(store)
    code, braked = checkpoint(capsys, counter, store, repository, "--body", body_file(tmp_path))
    assert code == 3
    assert braked["brake"] is True
    assert (braked["verify"]["ok"], braked["verify"]["first_bad_seq"]) == (False, 1)
    assert (braked["blocks"], braked["checkpoint_block"]) == ([], None)
    assert (journal_bytes(store), chain_length(store)) == (staged, before)


def test_should_keep_a_block_staged_with_the_limit_as_the_reason_when_the_time_limit_is_too_short(
    store: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    note_text(capsys, counter, store, repository, USER_TURN, "user")
    code, compiled = checkpoint(capsys, counter, store, repository, "--time-limit", "0.000001")
    assert code == 1
    assert [block["verdict"] for block in compiled["blocks"]] == ["timeout"]
    [entry] = [json.loads(content) for content in journal_bytes(store).values()]
    assert entry["reasons"] == ["timeout after 1e-06 s"]
