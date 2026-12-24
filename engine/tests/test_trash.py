import hashlib
import stat
import tempfile
from pathlib import Path

import pytest

from vartari import trash
from vartari.trash import FALLBACK_PREFIX, TrashError, system_trash

MOVING_COMMAND = """#!/bin/sh
mkdir -p "$FAKE_TRASH_FOLDER"
mv -n "$1" "$FAKE_TRASH_FOLDER/"
"""
FAILING_COMMAND = """#!/bin/sh
echo "no permission" >&2
exit 1
"""
IGNORING_COMMAND = """#!/bin/sh
exit 0
"""
STALLING_COMMAND = """#!/bin/sh
exec sleep 60
"""
SHORT_TIMEOUT_S = 2


def executable(path: Path, script: str) -> Path:
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def candidate(tmp_path: Path) -> Path:
    path = tmp_path / "entry.json"
    path.write_text('{"body": "words"}', encoding="utf-8")
    return path


def test_should_hand_the_file_to_the_trash_command_and_find_it_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_TRASH_FOLDER", str(tmp_path / "fake-trash"))
    path = candidate(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    system_trash(path, executable(tmp_path / "trash", MOVING_COMMAND))
    assert not path.exists()
    assert hashlib.sha256((tmp_path / "fake-trash" / "entry.json").read_bytes()).hexdigest() == before


def test_should_raise_and_keep_the_file_when_the_trash_command_fails(tmp_path: Path) -> None:
    path = candidate(tmp_path)
    with pytest.raises(TrashError, match="no permission.* is still in place"):
        system_trash(path, executable(tmp_path / "trash", FAILING_COMMAND))
    assert path.read_text(encoding="utf-8") == '{"body": "words"}'


def test_should_say_the_file_is_still_in_place_when_the_trash_command_times_out_before_moving_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trash, "TRASH_TIMEOUT_S", SHORT_TIMEOUT_S)
    path = candidate(tmp_path)
    with pytest.raises(TrashError, match="timed out.* is still in place"):
        system_trash(path, executable(tmp_path / "trash", STALLING_COMMAND))
    assert path.exists()


@pytest.mark.parametrize(
    ("ending", "reported"),
    [("exec sleep 60\n", "timed out"), ("echo 'late failure' >&2\nexit 1\n", "late failure")],
    ids=["timeout", "non-zero-exit"],
)
def test_should_say_the_file_is_gone_when_the_trash_command_moved_it_before_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str, reported: str
) -> None:
    monkeypatch.setenv("FAKE_TRASH_FOLDER", str(tmp_path / "fake-trash"))
    monkeypatch.setattr(trash, "TRASH_TIMEOUT_S", SHORT_TIMEOUT_S)
    path = candidate(tmp_path)
    with pytest.raises(TrashError, match=f"{reported}.* is no longer in place"):
        system_trash(path, executable(tmp_path / "trash", MOVING_COMMAND + ending))
    assert not path.exists()
    assert (tmp_path / "fake-trash" / "entry.json").exists()


def test_should_raise_when_the_trash_command_succeeds_without_moving_the_file(tmp_path: Path) -> None:
    path = candidate(tmp_path)
    with pytest.raises(TrashError, match="still in place"):
        system_trash(path, executable(tmp_path / "trash", IGNORING_COMMAND))
    assert path.exists()


def test_should_move_into_a_reported_scratch_folder_when_the_trash_command_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    scratch_root = tmp_path / "scratch-root"
    scratch_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_root))
    path = candidate(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    system_trash(path, tmp_path / "no-such-trash-command")
    [folder] = scratch_root.iterdir()
    assert folder.name.startswith(FALLBACK_PREFIX)
    assert not path.exists()
    assert hashlib.sha256((folder / "entry.json").read_bytes()).hexdigest() == before
    assert str(folder) in capsys.readouterr().err
