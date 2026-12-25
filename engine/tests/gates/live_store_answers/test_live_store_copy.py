import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from gates.live_store_answers.live_store_copy import (
    HEAD_FILE,
    LIVE_STORE_COPY_ENV,
    STORE_FILES,
    LiveStoreCopyError,
    copy_live_store,
    named_live_store_copy,
)

HEAD_SEQ = 7


def made_store(root: Path) -> Path:
    root.mkdir(parents=True)
    for name in STORE_FILES:
        with sqlite3.connect(root / name) as database:
            database.execute("CREATE TABLE chain (kind TEXT)")
    (root / HEAD_FILE).write_text(json.dumps({"seq": HEAD_SEQ}), encoding="utf-8")
    return root


def digests(root: Path) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in root.iterdir()}


def test_should_fail_naming_the_variable_when_no_copy_of_the_live_store_is_named(tmp_path: Path) -> None:
    made_store(tmp_path / ".local/share/vartari/dogfood")
    with pytest.raises(LiveStoreCopyError, match=LIVE_STORE_COPY_ENV):
        named_live_store_copy({"HOME": str(tmp_path), "VARTARI_STORE": str(tmp_path / "other")})


def test_should_fail_naming_the_missing_files_when_the_named_store_is_absent(tmp_path: Path) -> None:
    with pytest.raises(LiveStoreCopyError, match=f"{LIVE_STORE_COPY_ENV}.*{HEAD_FILE}"):
        named_live_store_copy({LIVE_STORE_COPY_ENV: str(tmp_path / "absent")})


def test_should_give_the_named_store(tmp_path: Path) -> None:
    store = made_store(tmp_path / "store")
    assert named_live_store_copy({LIVE_STORE_COPY_ENV: str(store)}) == store


def test_should_leave_the_named_store_unchanged_when_it_is_copied(tmp_path: Path) -> None:
    store = made_store(tmp_path / "store")
    before = digests(store)
    assert copy_live_store(store, tmp_path / "copy") == HEAD_SEQ
    assert digests(store) == before


@pytest.mark.parametrize("name", ["store?mode=rwc", "store#part", "store%3Fx", "store with space"])
def test_should_copy_a_named_store_whose_path_holds_uri_characters(tmp_path: Path, name: str) -> None:
    parent = tmp_path / "named"
    store = made_store(parent / name)
    before = digests(store)
    assert copy_live_store(store, tmp_path / "copy") == HEAD_SEQ
    assert digests(store) == before
    assert [path.name for path in parent.iterdir()] == [name]
    for database in STORE_FILES:
        with sqlite3.connect(tmp_path / "copy" / database) as copied:
            assert copied.execute("SELECT name FROM sqlite_master").fetchall() == [("chain",)]


def test_should_fail_when_the_named_store_is_the_live_store(tmp_path: Path) -> None:
    live = made_store(tmp_path / "live")
    link = tmp_path / "link"
    link.symlink_to(live)
    with pytest.raises(LiveStoreCopyError, match="live store"):
        named_live_store_copy({LIVE_STORE_COPY_ENV: str(link)}, live_store=live)


def test_should_fail_when_the_named_store_holds_the_files_of_the_live_store_under_another_path(tmp_path: Path) -> None:
    live = made_store(tmp_path / "live")
    alias = tmp_path / "alias"
    alias.mkdir()
    for name in (*STORE_FILES, HEAD_FILE):
        (alias / name).hardlink_to(live / name)
    with pytest.raises(LiveStoreCopyError, match="live store"):
        named_live_store_copy({LIVE_STORE_COPY_ENV: str(alias)}, live_store=live)
