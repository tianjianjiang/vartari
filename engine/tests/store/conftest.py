from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.store.support import PopulatedStore, open_ledger_only_store, open_store, populate
from vartari.store.store import Store


@pytest.fixture
def store_root(tmp_path: Path) -> Path:
    return tmp_path / "store"


@pytest.fixture
def store(store_root: Path) -> Iterator[Store]:
    with open_store(store_root) as opened:
        yield opened


@pytest.fixture
def ledger_only_store(store_root: Path) -> Iterator[Store]:
    with open_ledger_only_store(store_root) as opened:
        yield opened


@pytest.fixture
def populated(store_root: Path) -> PopulatedStore:
    with open_store(store_root) as opened:
        entries = populate(opened)
    return PopulatedStore(root=store_root, entries=entries)
