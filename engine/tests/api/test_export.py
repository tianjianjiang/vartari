import contextlib
import errno
import io
import json
import os
import shutil
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Self

import pytest

from tests.api.conftest import git_repository
from tests.store.support import ONTOLOGY_SHA256, opaque_iri, record_check
from vartari import cli, export
from vartari.api import STORE_USER_IRI, open_store
from vartari.hashing import canonical_json
from vartari.kernel.gate import Kernel
from vartari.store.chain import EventKind, Verdict
from vartari.store.store import Store

UNIT_TEXT = "zqxexport 逐字 body"
HELD_TEXT = "zqxheld body"
REJECTED_GRAPH = b'<https://w3id.org/vartari/example#a> <https://w3id.org/vartari/example#p> "zqxrejected" .\n'
HELD_IRI = opaque_iri("export-held")
REJECTED_IRI = opaque_iri("export-rejected")
SQLITE_SIDE_FILES = {"ledger.db-wal", "ledger.db-shm"}


def run(argv: list[str], kernel: Kernel, cwd: Path) -> tuple[int, dict]:
    output = io.StringIO()
    with contextlib.chdir(cwd), contextlib.redirect_stdout(output):
        code = cli.main(argv, open_kernel=lambda: contextlib.nullcontext(kernel))
    return code, json.loads(output.getvalue())


def files_of(store: Path) -> dict[str, bytes]:
    return {str(path.relative_to(store)): path.read_bytes() for path in sorted(store.rglob("*")) if path.is_file()}


@pytest.fixture
def seeded(tmp_path: Path, stub_kernel: Kernel) -> tuple[Path, str, Path]:
    repository = git_repository(tmp_path / "repo")
    store = tmp_path / "store"
    argv = ["propose_records", "--text", UNIT_TEXT, "--channel", "model", "--store", str(store)]
    code, proposed = run(argv, stub_kernel, repository)
    assert code == 0
    with open_store(store) as opened:
        opened._append(EventKind.LAYER1_UNIT, HELD_IRI, HELD_TEXT.encode())
        opened._append(EventKind.ONTOLOGY_ASSERTION, REJECTED_IRI, REJECTED_GRAPH)
        record_check(opened, opaque_iri("export-rejection"), REJECTED_IRI, Verdict.REJECTED, ONTOLOGY_SHA256)
    return store, proposed["records"][0], repository


def test_should_write_each_accepted_record_with_its_content_and_chain_entries(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, unit_iri, repository = seeded
    target = tmp_path / "export.json"
    code, printed = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 0
    exported = json.loads(target.read_text(encoding="utf-8"))
    [record] = exported["records"]
    assert record["iri"] == unit_iri
    assert record["kind"] == "layer1_unit"
    assert record["content"] == UNIT_TEXT
    [description] = record["descriptions"]
    assert f"<{unit_iri}>" in description
    with open_store(store) as opened:
        chain = {entry.seq: entry for entry in opened.entries()}
        tip_seq, tip_hash = opened.tip()
    concerning = [seq for seq, entry in chain.items() if unit_iri in (entry.record_iri, *entry.refs)]
    assert [entry["seq"] for entry in exported["entries"]] == concerning
    assert [entry["hash"] for entry in exported["entries"]] == [chain[seq].hash for seq in concerning]
    assert exported["tip"] == {"seq": tip_seq, "hash": tip_hash}
    assert printed == {
        "output": str(target),
        "records": 1,
        "entries": len(concerning),
        "tip": exported["tip"],
    }
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert HELD_TEXT not in target.read_text(encoding="utf-8")
    assert "zqxrejected" not in target.read_text(encoding="utf-8")


def test_should_leave_the_ledger_the_head_and_a_stale_index_byte_identical(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, _, repository = seeded
    stale = tmp_path / "stale-index.db"
    shutil.copy(store / "index.db", stale)
    with open_store(store) as opened:
        opened._append(EventKind.LAYER1_UNIT, opaque_iri("export-late"), b"zqxlate")
    shutil.copy(stale, store / "index.db")
    before = files_of(store)
    assert {"ledger.db", "ledger.head", "index.db"} <= before.keys()
    code, _ = run(["export", str(tmp_path / "export.json"), "--store", str(store)], stub_kernel, repository)
    assert code == 0
    after = files_of(store)
    assert {name: after.get(name) for name in before} == before
    assert after.keys() - before.keys() <= SQLITE_SIDE_FILES
    assert after.get("ledger.db-wal", b"") == b""


def test_should_never_overwrite_a_file(tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel) -> None:
    store, _, repository = seeded
    target = tmp_path / "export.json"
    target.write_text("zqxkeep", encoding="utf-8")
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "error" in payload
    assert target.read_text(encoding="utf-8") == "zqxkeep"


def test_should_refuse_an_output_inside_the_store(seeded: tuple[Path, str, Path], stub_kernel: Kernel) -> None:
    store, _, repository = seeded
    target = store / "journal" / ".." / "export.json"
    (store / "journal").mkdir(exist_ok=True)
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "inside the store" in payload["error"]
    assert not (store / "export.json").exists()


def test_should_create_nothing_when_there_is_no_store(tmp_path: Path, stub_kernel: Kernel) -> None:
    store = tmp_path / "absent"
    target = tmp_path / "export.json"
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, tmp_path)
    assert code == 2
    assert "error" in payload
    assert not store.exists()
    assert not target.exists()


@pytest.mark.parametrize(
    ("damaged", "content"),
    [("ledger.head", b'{"hash":"0","seq":0}'), ("ledger.head", b"zqxnot json")],
)
def test_should_brake_and_write_nothing_when_the_chain_does_not_verify(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, damaged: str, content: bytes
) -> None:
    store, _, repository = seeded
    (store / damaged).write_bytes(content)
    target = tmp_path / "export.json"
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 3
    assert payload["verify"]["ok"] is False
    assert not target.exists()
    assert (store / damaged).read_bytes() == content


def test_should_export_after_a_crash_left_the_head_one_commit_behind(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, _, repository = seeded
    with open_store(store) as opened:
        tip_seq, _ = opened.tip()
        trailing = canonical_json({"seq": tip_seq - 1, "hash": opened.hash_at(tip_seq - 1)})
    (store / "ledger.head").write_bytes(trailing)
    target = tmp_path / "export.json"
    code, printed = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 0
    assert printed["tip"]["seq"] == tip_seq
    assert (store / "ledger.head").read_bytes() == trailing


def test_should_refuse_an_output_inside_the_store_spelled_in_another_case(
    seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, _, repository = seeded
    respelled = store.with_name(store.name.upper())
    if not respelled.exists():
        pytest.skip("this file system tells the two spellings apart")
    code, payload = run(["export", str(respelled / "export.json"), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "inside the store" in payload["error"]
    assert not (store / "export.json").exists()


@pytest.mark.parametrize("damage", [b"", b"zqxnot a database" * 64])
def test_should_answer_in_json_when_the_ledger_cannot_be_read(
    tmp_path: Path, stub_kernel: Kernel, damage: bytes
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    (store / "ledger.db").write_bytes(damage)
    target = tmp_path / "export.json"
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, tmp_path)
    assert code == 2
    assert "cannot be read" in payload["error"]
    assert not target.exists()


def test_should_leave_no_file_behind_when_the_write_fails(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()

    def full_disk(descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "zqxfull")

    monkeypatch.setattr(os, "fsync", full_disk)
    code, payload = run(["export", str(outputs / "export.json"), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "zqxfull" in payload["error"]
    assert list(outputs.iterdir()) == []


def accept(opened: Store, name: str, kind: EventKind, body: bytes) -> str:
    record_iri = opaque_iri(f"export-{name}")
    opened._append(kind, record_iri, body)
    record_check(opened, opaque_iri(f"export-check-{name}"), record_iri, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    return record_iri


def naming(unit_iri: str) -> bytes:
    return f"<https://w3id.org/vartari/example#n> <https://w3id.org/vartari/example#p> <{unit_iri}> .\n".encode()


def exported_records(tmp_path: Path, store: Path, repository: Path, kernel: Kernel) -> dict[str, dict]:
    target = tmp_path / "export.json"
    code, _ = run(["export", str(target), "--store", str(store)], kernel, repository)
    assert code == 0
    return {record["iri"]: record for record in json.loads(target.read_text(encoding="utf-8"))["records"]}


def test_should_write_annotations_and_assertions_with_their_own_content(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, unit_iri, repository = seeded
    with open_store(store) as opened:
        annotation = accept(opened, "annotation", EventKind.ANNOTATION, naming(unit_iri))
        assertion = accept(opened, "assertion", EventKind.ONTOLOGY_ASSERTION, REJECTED_GRAPH)
    records = exported_records(tmp_path, store, repository, stub_kernel)
    assert records.keys() == {unit_iri, annotation, assertion}
    assert records[annotation] == {
        "iri": annotation,
        "kind": "annotation",
        "content": naming(unit_iri).decode(),
        "descriptions": [],
    }
    assert records[assertion]["kind"] == "ontology_assertion"
    assert records[assertion]["content"] == REJECTED_GRAPH.decode()
    assert records[assertion]["descriptions"] == []


def test_should_leave_out_a_retracted_record_and_the_records_that_name_it(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, unit_iri, repository = seeded
    with open_store(store) as opened:
        annotation = accept(opened, "annotation", EventKind.ANNOTATION, naming(unit_iri))
        act = accept(opened, "act", EventKind.LAYER1_UNIT, b"zqxretract it")
        opened._retract([unit_iri], act, STORE_USER_IRI)
    records = exported_records(tmp_path, store, repository, stub_kernel)
    assert records.keys() == {act}
    assert annotation not in records


def damage_content(store: Path) -> None:
    with contextlib.closing(sqlite3.connect(store / "ledger.db", isolation_level=None)) as connection:
        connection.execute("UPDATE content SET bytes = ? WHERE bytes = ?", (b"zqxforged", UNIT_TEXT.encode()))


def head_two_behind(store: Path) -> None:
    with open_store(store) as opened:
        seq = opened.tip()[0] - 2
        anchor = canonical_json({"seq": seq, "hash": opened.hash_at(seq)})
    (store / "ledger.head").write_bytes(anchor)


def head_one_behind_with_a_wrong_hash(store: Path) -> None:
    with open_store(store) as opened:
        seq = opened.tip()[0] - 1
    (store / "ledger.head").write_bytes(canonical_json({"seq": seq, "hash": "0"}))


@pytest.mark.parametrize("damage", [damage_content, head_two_behind, head_one_behind_with_a_wrong_hash])
def test_should_brake_on_a_damaged_store(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, damage: Callable[[Path], None]
) -> None:
    store, _, repository = seeded
    damage(store)
    target = tmp_path / "export.json"
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 3
    assert payload["verify"]["ok"] is False
    assert not target.exists()


def test_should_refuse_while_another_process_holds_the_store(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, _, repository = seeded
    target = tmp_path / "export.json"
    with open_store(store):
        code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "already open" in payload["error"]
    assert not target.exists()


def test_should_keep_the_stores_own_verification_strict_about_a_trailing_head(
    seeded: tuple[Path, str, Path],
) -> None:
    store, _, _ = seeded
    with open_store(store) as opened:
        seq = opened.tip()[0] - 1
        (store / "ledger.head").write_bytes(canonical_json({"seq": seq, "hash": opened.hash_at(seq)}))
        assert not opened.verify().ok


def no_hard_links(source: object, target: object) -> None:
    raise OSError(errno.ENOTSUP, "zqxnolinks")


def test_should_copy_the_same_bytes_when_the_volume_has_no_hard_links(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    linked = tmp_path / "linked.json"
    assert run(["export", str(linked), "--store", str(store)], stub_kernel, repository)[0] == 0
    before = files_of(store)
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    copied = outputs / "copied.json"
    monkeypatch.setattr(os, "link", no_hard_links)
    code, printed = run(["export", str(copied), "--store", str(store)], stub_kernel, repository)
    assert code == 0
    assert printed["output"] == str(copied)
    assert copied.read_bytes() == linked.read_bytes()
    assert stat.S_IMODE(copied.stat().st_mode) == 0o600
    assert list(outputs.iterdir()) == [copied]
    assert {name: content for name, content in files_of(store).items() if name in before} == before


def test_should_never_overwrite_a_file_when_the_volume_has_no_hard_links(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    target.write_text("zqxkeep", encoding="utf-8")
    monkeypatch.setattr(os, "link", no_hard_links)
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "error" in payload
    assert target.read_text(encoding="utf-8") == "zqxkeep"
    assert list(outputs.iterdir()) == [target]


def test_should_leave_no_file_behind_when_the_publication_fails(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()

    def failing_rename(source: object, target: object) -> None:
        raise OSError(errno.EIO, "zqxio")

    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(export, "rename_exclusive", failing_rename)
    code, payload = run(["export", str(outputs / "export.json"), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "zqxio" in payload["error"]
    assert list(outputs.iterdir()) == []


class InterruptedWrite:
    def __init__(self, handle: io.BufferedWriter) -> None:
        self.handle = handle

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exception: object) -> None:
        self.handle.close()

    def write(self, data: bytes) -> int:
        self.handle.write(data[: len(data) // 2])
        self.handle.flush()
        raise KeyboardInterrupt


def test_should_leave_no_partial_file_at_the_target_when_the_fallback_is_killed(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    expected = tmp_path / "expected.json"
    assert run(["export", str(expected), "--store", str(store)], stub_kernel, repository)[0] == 0
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    real_fdopen = os.fdopen

    def killed_in_a_binary_write(descriptor: int, mode: str = "r", *args: object, **kwargs: object) -> object:
        handle = real_fdopen(descriptor, mode, *args, **kwargs)
        return InterruptedWrite(handle) if "b" in mode else handle

    def no_cleanup_after_a_kill(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(os, "fdopen", killed_in_a_binary_write)
    monkeypatch.setattr(os, "unlink", no_cleanup_after_a_kill)
    monkeypatch.setattr(Path, "unlink", no_cleanup_after_a_kill)
    with contextlib.suppress(KeyboardInterrupt):
        run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert not target.exists() or target.read_bytes() == expected.read_bytes()


def exclusive_rename_unsupported(source: object, target: object) -> None:
    raise OSError(errno.ENOTSUP, "zqxnoexcl")


def test_should_rename_into_place_when_the_volume_has_no_exclusive_rename(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    expected = tmp_path / "expected.json"
    assert run(["export", str(expected), "--store", str(store)], stub_kernel, repository)[0] == 0
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(export, "rename_exclusive", exclusive_rename_unsupported)
    code, _ = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 0
    assert target.read_bytes() == expected.read_bytes()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(outputs.iterdir()) == [target]


def test_should_never_overwrite_a_file_when_the_volume_has_no_exclusive_rename(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    target.write_text("zqxkeep", encoding="utf-8")
    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(export, "rename_exclusive", exclusive_rename_unsupported)
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "error" in payload
    assert target.read_text(encoding="utf-8") == "zqxkeep"
    assert list(outputs.iterdir()) == [target]


@pytest.mark.parametrize("error", [OSError(errno.EIO, "zqxlost reply"), FileExistsError(errno.EEXIST, "zqxretried")])
def test_should_succeed_when_the_link_was_made_but_reported_an_error(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    store, _, repository = seeded
    expected = tmp_path / "expected.json"
    assert run(["export", str(expected), "--store", str(store)], stub_kernel, repository)[0] == 0
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    real_link = os.link

    def linked_then_failed(source: object, destination: object) -> None:
        real_link(source, destination)
        raise error

    monkeypatch.setattr(os, "link", linked_then_failed)
    code, printed = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 0
    assert printed["output"] == str(target)
    assert target.read_bytes() == expected.read_bytes()
    assert list(outputs.iterdir()) == [target]


def test_should_refuse_a_target_that_is_a_symbolic_link_to_the_temporary_file(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"

    def symbolic_link_in_the_way(source: object, destination: object) -> None:
        os.symlink(source, destination)
        raise FileExistsError(errno.EEXIST, "zqxtaken")

    monkeypatch.setattr(os, "link", symbolic_link_in_the_way)
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "zqxtaken" in payload["error"]
    assert target.is_symlink()


def test_should_keep_refusing_an_existing_file_where_inode_numbers_are_not_unique(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    target.write_text("zqxkeep", encoding="utf-8")
    real_stat, real_lstat = os.stat, os.lstat

    def without_inode(stat_of: Callable[..., os.stat_result]) -> Callable[..., os.stat_result]:
        def stat_on_the_share(path: object, *args: object, **kwargs: object) -> os.stat_result:
            result = stat_of(path, *args, **kwargs)
            if not str(path).startswith(str(outputs)):
                return result
            fields = list(result[:10])
            fields[stat.ST_INO] = 0
            fields[stat.ST_DEV] = 0
            return os.stat_result(fields)

        return stat_on_the_share

    monkeypatch.setattr(os, "stat", without_inode(real_stat))
    monkeypatch.setattr(os, "lstat", without_inode(real_lstat))
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "error" in payload
    assert target.read_text(encoding="utf-8") == "zqxkeep"


def test_should_succeed_when_the_link_was_made_but_its_count_is_read_stale(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    expected = tmp_path / "expected.json"
    assert run(["export", str(expected), "--store", str(store)], stub_kernel, repository)[0] == 0
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    real_link, real_stat = os.link, os.stat

    def linked_then_failed(source: object, destination: object) -> None:
        real_link(source, destination)
        raise FileExistsError(errno.EEXIST, "zqxretried")

    def stale_count(path: object, *args: object, **kwargs: object) -> os.stat_result:
        result = real_stat(path, *args, **kwargs)
        if not str(path).startswith(str(outputs)):
            return result
        fields = list(result[:10])
        fields[stat.ST_NLINK] = 1
        return os.stat_result(fields)

    monkeypatch.setattr(os, "link", linked_then_failed)
    monkeypatch.setattr(os, "stat", stale_count)
    code, _ = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 0
    assert target.read_bytes() == expected.read_bytes()


def test_should_refuse_an_existing_file_that_already_holds_the_same_bytes(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel
) -> None:
    store, _, repository = seeded
    expected = tmp_path / "expected.json"
    assert run(["export", str(expected), "--store", str(store)], stub_kernel, repository)[0] == 0
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    shutil.copyfile(expected, target)
    before = os.stat(target)
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "error" in payload
    assert (os.stat(target).st_ino, os.stat(target).st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_should_never_overwrite_a_file_that_appears_while_the_export_is_published(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"

    def another_writer_wins(source: object, destination: object) -> None:
        target.write_text("zqxtheirs", encoding="utf-8")
        raise OSError(errno.ENOTSUP, "zqxnoexcl")

    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(export, "rename_exclusive", another_writer_wins)
    monkeypatch.setattr(os.path, "lexists", lambda path: False)
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "error" in payload
    assert target.read_text(encoding="utf-8") == "zqxtheirs"
    assert list(outputs.iterdir()) == [target]


def test_should_leave_at_most_an_empty_name_when_killed_before_the_rename(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"

    def killed(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    def no_cleanup_after_a_kill(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(export, "rename_exclusive", exclusive_rename_unsupported)
    monkeypatch.setattr(os, "rename", killed)
    monkeypatch.setattr(os, "unlink", no_cleanup_after_a_kill)
    monkeypatch.setattr(Path, "unlink", no_cleanup_after_a_kill)
    with contextlib.suppress(KeyboardInterrupt):
        run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert not target.exists() or target.read_bytes() == b""


def test_should_keep_the_published_export_when_interrupted_right_after_the_rename(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    expected = tmp_path / "expected.json"
    assert run(["export", str(expected), "--store", str(store)], stub_kernel, repository)[0] == 0
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"
    real_rename = os.rename

    def renamed_then_interrupted(source: object, destination: object) -> None:
        real_rename(source, destination)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(export, "rename_exclusive", exclusive_rename_unsupported)
    monkeypatch.setattr(os, "rename", renamed_then_interrupted)
    with contextlib.suppress(KeyboardInterrupt):
        run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert target.read_bytes() == expected.read_bytes()


def test_should_leave_a_file_that_replaced_the_placeholder_when_the_rename_fails(
    tmp_path: Path, seeded: tuple[Path, str, Path], stub_kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, repository = seeded
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    target = outputs / "export.json"

    def replaced_then_failed(source: object, destination: object) -> None:
        target.unlink()
        target.write_text("zqxtheirs", encoding="utf-8")
        raise OSError(errno.EIO, "zqxio")

    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(export, "rename_exclusive", exclusive_rename_unsupported)
    monkeypatch.setattr(os, "rename", replaced_then_failed)
    code, payload = run(["export", str(target), "--store", str(store)], stub_kernel, repository)
    assert code == 2
    assert "zqxio" in payload["error"]
    assert target.read_text(encoding="utf-8") == "zqxtheirs"


def test_should_say_in_its_help_that_the_file_is_not_a_backup(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["export", "--help"])
    assert raised.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "not a backup" in help_text
    assert "held, pending, rejected or retracted records" in help_text
    assert "cannot restore a store" in help_text
    assert "cp -R" in help_text
