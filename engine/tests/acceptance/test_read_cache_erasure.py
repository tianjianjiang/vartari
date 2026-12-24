"""An erasure leaves no residue in the files derived from the chain: the read cache and the journal."""

import hashlib
import re
import shutil
import uuid
from pathlib import Path

import pytest

from tests.acceptance.support import function_query
from tests.acceptance.test_accepted_view_integrity import annotation_turtle
from tests.acceptance.test_kernel_only_writes import USER, confirmation, user_unit
from vartari import api, checkpoint, journal, read
from vartari.kernel.gate import Kernel
from vartari.store.chain import ErasureReason, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store
from vartari.trash import TrashError, TrashMover

NEEDLE = "zqxcacheneedle7731"
SESSION = "read-cache-erasure"
INFORMS = function_query("Inform")


def needle_files(root: Path) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and NEEDLE.encode() in path.read_bytes()
    )


def answered_annotations(kernel: Kernel, store: Store) -> list[object]:
    return [row["annotation"] for row in api.query_answers(kernel, store, INFORMS).rows]


def test_should_leave_no_needle_bytes_in_the_read_cache_when_an_answered_annotation_is_erased(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as store:
        unit = user_unit(kernel, store, "the deadline is Friday", repository)
        reading = f"urn:uuid:{uuid.uuid4()}"
        proposed = api.propose_turtle(kernel, store, annotation_turtle(unit, reading, prompt_version=NEEDLE))
        assert proposed.verdict is Verdict.ACCEPTED, proposed.to_json()
        assert answered_annotations(kernel, store) == [reading]
        assert {read.READ_CACHE, read.READ_CACHE_STATED} & set(needle_files(root))
        act = confirmation(kernel, store, repository, "Erase that reading?")
        kernel.erase(store, [reading], ErasureReason.PRIVACY, act, USER)
        assert store.state(reading).state is RecordState.ERASED
    assert needle_files(root) == []
    with api.open_store(root, kernel) as store:
        assert answered_annotations(kernel, store) == []
    assert needle_files(root) == []


def test_should_leave_no_needle_bytes_in_the_journal_when_a_staged_unit_is_erased(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    staged = checkpoint.note_text(root, f"my secret is {NEEDLE}", "user", repository, SESSION)
    with api.open_store(root, impatient_kernel) as store:
        [block] = checkpoint.compile_staged(impatient_kernel, store, root)
        assert block.verdict == str(Verdict.TIMEOUT)
    assert [entry.iri for entry in journal.staged_entries(root)] == [staged.iri]
    with api.open_store(root, kernel, trash=fake_trash(tmp_path / "fake-trash")) as store:
        act = confirmation(kernel, store, repository, "Erase the staged secret?")
        kernel.erase(store, [staged.iri], ErasureReason.PRIVACY, act, USER)
        assert journal.staged_entries(root) == []
        assert checkpoint.compile_staged(kernel, store, root) == []
    assert needle_files(root) == []


def fake_trash(folder: Path) -> TrashMover:
    def move(path: Path) -> None:
        folder.mkdir(exist_ok=True)
        shutil.move(path, folder / path.name)

    return move


def failing_trash(path: Path) -> None:
    raise TrashError(f"the fake Trash refused {path.name}")


def discard_a_timed_out_secret(root: Path, repository: Path, impatient_kernel: Kernel) -> checkpoint.Staged:
    staged = checkpoint.note_text(root, f"my secret is {NEEDLE}", "user", repository, SESSION)
    with api.open_store(root, impatient_kernel) as store:
        [block] = checkpoint.compile_staged(impatient_kernel, store, root)
        assert block.verdict == str(Verdict.TIMEOUT)
    checkpoint.unstage_entry(root, staged.iri)
    return staged


def test_should_move_an_erased_units_discarded_file_to_the_trash_with_its_bytes_unchanged(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    staged = discard_a_timed_out_secret(root, repository, impatient_kernel)
    discarded = root / "discarded" / staged.name
    before = hashlib.sha256(discarded.read_bytes()).hexdigest()
    trash = tmp_path / "fake-trash"
    with api.open_store(root, kernel, trash=fake_trash(trash)) as store:
        act = confirmation(kernel, store, repository, "Erase the discarded secret?")
        kernel.erase(store, [staged.iri], ErasureReason.PRIVACY, act, USER)
    assert not discarded.exists()
    assert [path.name for path in trash.iterdir()] == [staged.name]
    assert hashlib.sha256((trash / staged.name).read_bytes()).hexdigest() == before
    assert needle_files(root) == []


def test_should_keep_the_discarded_file_and_report_an_error_when_the_trash_move_fails(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    staged = discard_a_timed_out_secret(root, repository, impatient_kernel)
    discarded = root / "discarded" / staged.name
    before = hashlib.sha256(discarded.read_bytes()).hexdigest()
    with api.open_store(root, kernel, trash=failing_trash) as store:
        act = confirmation(kernel, store, repository, "Erase the discarded secret?")
        with pytest.raises(TrashError, match=re.escape(staged.name)):
            kernel.erase(store, [staged.iri], ErasureReason.PRIVACY, act, USER)
    assert hashlib.sha256(discarded.read_bytes()).hexdigest() == before


def test_should_leave_an_unrelated_discarded_file_in_place_when_another_unit_is_erased(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    staged = discard_a_timed_out_secret(root, repository, impatient_kernel)
    other = checkpoint.note_text(root, "an unrelated note", "user", repository, SESSION)
    checkpoint.unstage_entry(root, other.iri)
    trash = tmp_path / "fake-trash"
    with api.open_store(root, kernel, trash=fake_trash(trash)) as store:
        act = confirmation(kernel, store, repository, "Erase the discarded secret?")
        kernel.erase(store, [staged.iri], ErasureReason.PRIVACY, act, USER)
    assert (root / "discarded" / other.name).is_file()
    assert [path.name for path in trash.iterdir()] == [staged.name]
