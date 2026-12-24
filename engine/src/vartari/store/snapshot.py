import shutil
import sqlite3
from collections.abc import Iterable
from pathlib import Path

SQLITE_FILE = ".db"
SQLITE_SIDE_FILES = ("-wal", "-shm")
READ_CACHE_PREFIX = "read-cache"


def copy_sqlite(source: Path, target: Path) -> None:
    origin = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    copy = sqlite3.connect(target)
    try:
        origin.backup(copy)
    finally:
        copy.close()
        origin.close()


def copy_store_files(files: Iterable[Path], target: Path) -> None:
    for path in files:
        if path.name.startswith(READ_CACHE_PREFIX) or path.name.endswith(SQLITE_SIDE_FILES):
            continue
        if path.suffix == SQLITE_FILE:
            copy_sqlite(path, target / path.name)
        else:
            shutil.copy2(path, target / path.name)
