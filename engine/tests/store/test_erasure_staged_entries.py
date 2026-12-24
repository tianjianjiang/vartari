import hashlib
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.store.support import USER_IRI, NullIndex, TickingClock, confirm, files_under, opaque_iri
from vartari import journal
from vartari.journal import Staged
from vartari.store.chain import ChainEntry, ErasureReason, EventKind
from vartari.store.states import RecordState
from vartari.store.store import Store
from vartari.trash import TrashError, TrashMover

PASSAGE_NEEDLE = "zqxstagedneedle7204"
PASSAGE = f"the phrase to erase is {PASSAGE_NEEDLE} indeed"
SOURCE_IRI = opaque_iri("staged-entries-source")
SOURCE_BYTES = f"The user wrote: {PASSAGE}.".encode()
LATER_IRI = opaque_iri("staged-entries-later")
LATER_BYTES = b"A later passage about lunch in the garden."
OBSERVED_AT = "2026-12-22T10:00:00+09:00"


def scratch_trash(folder: Path) -> TrashMover:
    def move(path: Path) -> None:
        folder.mkdir(exist_ok=True)
        shutil.move(path, folder / path.name)

    return move


def failing_trash(path: Path) -> None:
    raise TrashError(f"the scratch Trash refused {path.name}")


def unrunnable_trash(path: Path) -> None:
    raise PermissionError(f"the scratch Trash cannot run on {path.name}")


@pytest.fixture
def trash_folder(tmp_path: Path) -> Path:
    return tmp_path / "scratch-trash"


@pytest.fixture
def store(tmp_path: Path, trash_folder: Path) -> Iterator[Store]:
    with Store.open(
        tmp_path / "store", USER_IRI, NullIndex, clock=TickingClock(), trash=scratch_trash(trash_folder)
    ) as opened:
        yield opened


def stage_text(store: Store, name: str, body: str, kind: str = journal.TEXT) -> Path:
    staged = journal.stage(store.root, Staged(iri=opaque_iri(name), kind=kind, observed_at=OBSERVED_AT, body=body))
    return journal.journal_dir(store.root) / staged.name


def discard_text(store: Store, name: str, body: str) -> Path:
    path = stage_text(store, name, body)
    return journal.discard(store.root, journal.entry_of(path))


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files_holding(root: Path, needle: str) -> list[str]:
    return [path.name for path in files_under(root) if needle.encode() in path.read_bytes()]


def test_should_move_staged_and_discarded_entries_to_the_trash_when_they_hold_the_erased_passage(
    store: Store, trash_folder: Path
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    staged = stage_text(store, "staged-holder", f"Earlier the user wrote: {PASSAGE}")
    discarded = discard_text(store, "discarded-holder", f"A discarded note repeats it: {PASSAGE}")
    before = {staged.name: sha256_of(staged), discarded.name: sha256_of(discarded)}
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert not staged.exists()
    assert not discarded.exists()
    assert {path.name: sha256_of(path) for path in trash_folder.iterdir()} == before
    assert files_holding(store.root, PASSAGE_NEEDLE) == []


def test_should_move_a_staged_entry_to_the_trash_when_it_names_an_erased_record(
    store: Store, trash_folder: Path
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    staged = stage_text(store, "staged-naming", f"A note about <{SOURCE_IRI}> and nothing it says")
    before = sha256_of(staged)
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert not staged.exists()
    assert {path.name: sha256_of(path) for path in trash_folder.iterdir()} == {staged.name: before}


@pytest.mark.parametrize(
    "turtle",
    [
        f'<urn:x:note> <urn:x:says> "{"".join(f"\\u{ord(character):04X}" for character in PASSAGE)}" .',
        f"@prefix r: <urn:uuid:> .\n<urn:x:note> <urn:x:about> r:{SOURCE_IRI.removeprefix('urn:uuid:')} .",
        f'@prefix r: <urn:uuid:> .\n<urn:x:note> <urn:x:says> "x"^^r:{SOURCE_IRI.removeprefix("urn:uuid:")} .',
    ],
    ids=["passage in escapes", "record under a prefix", "record as a datatype"],
)
def test_should_move_a_staged_turtle_block_to_the_trash_when_its_terms_hold_what_is_erased(
    store: Store, trash_folder: Path, turtle: str
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    staged = stage_text(store, "staged-turtle", turtle, journal.TURTLE)
    assert PASSAGE not in turtle
    assert SOURCE_IRI not in turtle
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert not staged.exists()
    assert [path.name for path in trash_folder.iterdir()] == [staged.name]


def test_should_erase_when_a_staged_turtle_block_is_nested_too_deep_to_parse(store: Store, trash_folder: Path) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    nested = f"<urn:x:note> <urn:x:list> {'(' * 2000}1{')' * 2000} ."
    staged = stage_text(store, "staged-nested", nested, journal.TURTLE)
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert staged.exists()
    assert files_holding(store.root, PASSAGE_NEEDLE) == []


def test_should_keep_a_staged_entry_when_it_shares_no_passage_with_the_erased_unit(
    store: Store, trash_folder: Path
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    staged = stage_text(store, "staged-unrelated", "An unrelated note about the weather in the afternoon")
    before = sha256_of(staged)
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert sha256_of(staged) == before
    assert not trash_folder.exists()


def test_should_refuse_the_erasure_and_keep_the_staged_entry_when_the_trash_move_fails(tmp_path: Path) -> None:
    with Store.open(tmp_path / "store", USER_IRI, NullIndex, clock=TickingClock(), trash=failing_trash) as store:
        confirmation = confirm(store)
        source = store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
        staged = stage_text(store, "staged-holder", f"Earlier the user wrote: {PASSAGE}")
        before = sha256_of(staged)
        with pytest.raises(TrashError, match=re.escape(staged.name)):
            store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
        assert sha256_of(staged) == before
        assert store.state(SOURCE_IRI).state is RecordState.PENDING
        assert store.content(str(source.content_sha256)) == SOURCE_BYTES


@pytest.mark.parametrize("trash", [failing_trash, unrunnable_trash])
def test_should_refuse_the_erasure_when_an_entry_that_names_an_earlier_erased_record_cannot_move(
    tmp_path: Path, trash_folder: Path, trash: TrashMover
) -> None:
    root = tmp_path / "store"
    with Store.open(root, USER_IRI, NullIndex, clock=TickingClock(), trash=scratch_trash(trash_folder)) as store:
        confirmation = confirm(store)
        store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
        later = store._append(EventKind.LAYER1_UNIT, LATER_IRI, LATER_BYTES)
        store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
        staged = stage_text(store, "staged-naming", f"A note about <{SOURCE_IRI}> and nothing it says")
    with Store.open(root, USER_IRI, NullIndex, clock=TickingClock(), trash=trash) as store:
        with pytest.raises(TrashError, match=re.escape(staged.name)):
            store._erase([LATER_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
        assert store.state(LATER_IRI).state is RecordState.PENDING
        assert store.content(str(later.content_sha256)) == LATER_BYTES
        assert staged.exists()


@pytest.mark.parametrize("trash", [failing_trash, unrunnable_trash])
def test_should_owe_the_scrub_and_still_open_when_a_move_fails_after_the_erasure_is_recorded(
    tmp_path: Path, trash_folder: Path, monkeypatch: pytest.MonkeyPatch, trash: TrashMover
) -> None:
    root = tmp_path / "store"
    with Store.open(root, USER_IRI, NullIndex, clock=TickingClock(), trash=trash) as store:
        confirmation = confirm(store)
        store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)

        def stage_meanwhile(entry: ChainEntry, body: bytes | None) -> None:
            stage_text(store, "staged-meanwhile", f"A note about <{SOURCE_IRI}> and nothing it says")

        monkeypatch.setattr(store._index, "_apply", stage_meanwhile)
        receipt = store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
        assert receipt.scrubbed is False
        assert store.state(SOURCE_IRI).state is RecordState.ERASED
        assert files_holding(root, PASSAGE_NEEDLE) == []
    with Store.open(root, USER_IRI, NullIndex, clock=TickingClock(), trash=trash) as store:
        assert store._ledger.scrub_owed() is True
        [staged] = journal.journal_dir(root).iterdir()
    with Store.open(root, USER_IRI, NullIndex, clock=TickingClock(), trash=scratch_trash(trash_folder)) as store:
        assert store._ledger.scrub_owed() is False
    assert [path.name for path in trash_folder.iterdir()] == [staged.name]
    assert not staged.exists()


def test_should_erase_when_a_file_of_the_journal_folder_is_not_utf8(store: Store, trash_folder: Path) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    stray = journal.journal_dir(store.root) / "stray.json"
    stray.parent.mkdir(exist_ok=True)
    stray.write_bytes(b"\xff\xfe")
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert store.state(SOURCE_IRI).state is RecordState.ERASED
    assert stray.read_bytes() == b"\xff\xfe"
    assert not trash_folder.exists()
