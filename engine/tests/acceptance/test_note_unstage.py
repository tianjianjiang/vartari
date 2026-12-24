import hashlib
from pathlib import Path

import pytest

from tests.acceptance.test_checkpoint import KernelCounter, note_text, run
from vartari.api import open_store
from vartari.kernel.gate import Kernel

USER_TURN = "stage this by mistake"
KEPT_TURN = "keep this one"
BODY = "## Completed\n- [x] unstage\n"
LABEL = "ontology_memory_project_scope"
DISCARDED = "discarded"
UNKNOWN_IRI = "urn:uuid:5d0c2f0e-6a43-4a56-9d55-1c1f1e0b7a99"


@pytest.fixture
def counter(kernel: Kernel) -> KernelCounter:
    return KernelCounter(kernel)


def journal_entry_file(store: Path) -> Path:
    [path] = sorted((store / "journal").glob("*.json"))
    return path


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resume_journal(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path
) -> list[dict]:
    return run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)[1]["journal"]


def unstage(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path, iri: str
) -> tuple[int, dict]:
    return run(capsys, ["note", "--unstage", iri, "--store", str(store)], counter.opener(), repository)


def checkpoint(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path
) -> tuple[int, dict]:
    body = store.parent / "body.md"
    body.write_text(BODY, encoding="utf-8")
    argv = ["checkpoint", "--label", LABEL, "--body", str(body), "--session", "s-1", "--store", str(store)]
    return run(capsys, argv, counter.opener(), repository)


def test_unstage_moves_the_entry_file_to_the_discarded_folder_with_its_bytes_unchanged(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    mistaken = note_text(capsys, counter, store, repository, USER_TURN, "user")
    note_text(capsys, counter, store, repository, KEPT_TURN, "user")
    source = next(path for path in (store / "journal").glob("*.json") if mistaken.rsplit(":", 1)[-1] in path.name)
    before = sha256_of(source)
    code, unstaged = unstage(capsys, counter, store, repository, mistaken)
    assert code == 0, unstaged
    assert unstaged["unstaged"] == mistaken
    destination = store / DISCARDED / source.name
    assert unstaged["to"] == f"{DISCARDED}/{source.name}"
    assert destination.is_file()
    assert not source.exists()
    assert sha256_of(destination) == before
    remaining = resume_journal(capsys, counter, store, repository)
    assert [entry["body"] for entry in remaining] == [KEPT_TURN]


def test_unstage_erases_nothing_because_the_same_file_moves_and_no_other_name_remains(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    mistaken = note_text(capsys, counter, store, repository, USER_TURN, "user")
    source = journal_entry_file(store)
    before = source.stat()
    code, unstaged = unstage(capsys, counter, store, repository, mistaken)
    assert code == 0, unstaged
    after = (store / DISCARDED / source.name).stat()
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    assert after.st_nlink == 1
    assert after.st_size == before.st_size
    assert [path.name for path in (store / "journal").iterdir()] == []


def test_unstage_works_on_a_turtle_block_by_the_block_iri(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    unit = note_text(capsys, counter, store, repository, USER_TURN, "user")
    argv = ["note", "--annotates", unit, "--act", "Inform", "--model", "claude-opus-5-5", "--store", str(store)]
    code, staged = run(capsys, argv, counter.opener(), repository)
    assert code == 0, staged
    code, unstaged = unstage(capsys, counter, store, repository, staged["block"])
    assert code == 0, unstaged
    assert [entry["iri"] for entry in resume_journal(capsys, counter, store, repository)] == [unit]


def test_unstage_refuses_an_unknown_iri_and_moves_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    note_text(capsys, counter, store, repository, USER_TURN, "user")
    before = sha256_of(journal_entry_file(store))
    code, refused = unstage(capsys, counter, store, repository, UNKNOWN_IRI)
    assert code == 2
    assert UNKNOWN_IRI in refused["error"]
    assert sha256_of(journal_entry_file(store)) == before
    assert not (store / DISCARDED).exists()


def test_unstage_refuses_an_already_discarded_iri_and_moves_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    mistaken = note_text(capsys, counter, store, repository, USER_TURN, "user")
    assert unstage(capsys, counter, store, repository, mistaken)[0] == 0
    [discarded] = (store / DISCARDED).glob("*.json")
    before = sha256_of(discarded)
    code, refused = unstage(capsys, counter, store, repository, mistaken)
    assert code == 2
    assert mistaken in refused["error"]
    assert [path.name for path in (store / DISCARDED).iterdir()] == [discarded.name]
    assert sha256_of(discarded) == before


def test_unstage_never_overwrites_a_file_of_the_same_name_in_the_discarded_folder(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    mistaken = note_text(capsys, counter, store, repository, USER_TURN, "user")
    source = journal_entry_file(store)
    occupant = store / DISCARDED / source.name
    occupant.parent.mkdir()
    occupant.write_text("an earlier discarded file", encoding="utf-8")
    source_before = sha256_of(source)
    occupant_before = sha256_of(occupant)
    code, refused = unstage(capsys, counter, store, repository, mistaken)
    assert code == 2
    assert source.name in refused["error"]
    assert sha256_of(source) == source_before
    assert sha256_of(occupant) == occupant_before
    assert [entry["iri"] for entry in resume_journal(capsys, counter, store, repository)] == [mistaken]


def test_the_next_checkpoint_does_not_compile_a_discarded_entry(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    mistaken = note_text(capsys, counter, store, repository, USER_TURN, "user")
    kept = note_text(capsys, counter, store, repository, KEPT_TURN, "user")
    assert unstage(capsys, counter, store, repository, mistaken)[0] == 0
    code, compiled = checkpoint(capsys, counter, store, repository)
    assert code == 0, compiled
    [block] = compiled["blocks"]
    assert set(block["records"]) == {kept}
    with open_store(store) as opened:
        assert opened.record_entry(mistaken) is None
        assert opened.record_entry(kept) is not None


def test_a_manual_move_back_restages_a_discarded_entry(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    mistaken = note_text(capsys, counter, store, repository, USER_TURN, "user")
    source = journal_entry_file(store)
    before = sha256_of(source)
    assert unstage(capsys, counter, store, repository, mistaken)[0] == 0
    (store / DISCARDED / source.name).rename(source)
    assert sha256_of(source) == before
    assert [entry["iri"] for entry in resume_journal(capsys, counter, store, repository)] == [mistaken]


@pytest.mark.parametrize(
    "extra",
    [["--text", "words", "--channel", "user"], ["--annotates", UNKNOWN_IRI, "--act", "Inform", "--model", "m"]],
    ids=["with-text", "with-annotates"],
)
def test_unstage_refuses_a_mixed_request_and_moves_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    store = tmp_path / "store"
    mistaken = note_text(capsys, counter, store, repository, USER_TURN, "user")
    argv = ["note", "--unstage", mistaken, *extra, "--store", str(store)]
    code, refused = run(capsys, argv, counter.opener(), repository)
    assert code == 2
    assert "error" in refused
    assert [entry["iri"] for entry in resume_journal(capsys, counter, store, repository)] == [mistaken]
    assert not (store / DISCARDED).exists()


def test_unstage_refuses_a_value_that_is_not_an_iri(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    note_text(capsys, counter, store, repository, USER_TURN, "user")
    code, refused = unstage(capsys, counter, store, repository, "../journal")
    assert code == 2
    assert "error" in refused
    assert not (store / DISCARDED).exists()
