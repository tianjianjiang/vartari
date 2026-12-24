"""The copy of the live store that the live-store answers gate reads, named explicitly.

The gate asks whether the real memory still answers. It never falls back to any store and refuses the live one:
name a copy in VARTARI_LIVE_STORE_COPY. A missing name or a missing store is a failure, never a skip. The named
copy is opened read-only (SQLite may add empty -wal and -shm files beside it); every write goes to a further copy.
"""

import json
import os
import pwd
import shutil
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from tests.acceptance.read_only_sqlite import read_only_connection

LIVE_STORE_COPY_ENV = "VARTARI_LIVE_STORE_COPY"
STORE_FILES = ("ledger.db", "index.db")
HEAD_FILE = "ledger.head"
LIVE_STORE = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/share/vartari/dogfood"


class LiveStoreCopyError(ValueError):
    pass


def named_live_store_copy(environ: Mapping[str, str], live_store: Path = LIVE_STORE) -> Path:
    named = environ.get(LIVE_STORE_COPY_ENV)
    if not named:
        raise LiveStoreCopyError(f"no copy of the live store named: set {LIVE_STORE_COPY_ENV} to a copy of it")
    store = Path(named).expanduser()
    missing = [name for name in (*STORE_FILES, HEAD_FILE) if not (store / name).is_file()]
    if missing:
        raise LiveStoreCopyError(f"{LIVE_STORE_COPY_ENV}={named} lacks {', '.join(missing)}")
    if any((live_store / name).exists() and (store / name).samefile(live_store / name) for name in STORE_FILES):
        raise LiveStoreCopyError(f"{LIVE_STORE_COPY_ENV}={named} is the live store; name a copy of it")
    return store


def copy_database(source: Path, target: Path) -> None:
    with (
        read_only_connection(source) as read,
        sqlite3.connect(target) as write,
    ):
        read.backup(write)


def copy_live_store(source: Path, target: Path) -> int:
    target.mkdir(parents=True)
    for name in STORE_FILES:
        copy_database(source / name, target / name)
    shutil.copyfile(source / HEAD_FILE, target / HEAD_FILE)
    return json.loads((target / HEAD_FILE).read_text(encoding="utf-8"))["seq"]
