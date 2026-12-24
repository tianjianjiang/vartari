import hashlib
import sqlite3
from pathlib import Path

import pytest

from tests.acceptance.read_only_sqlite import read_only_connection
from tests.acceptance.support import index_graph

URI_CHARACTERS = ["store?mode=rwc", "store#part", "store%3Fx", "store with space"]
TRIPLE = ("urn:x:record", "<urn:x:s>", "<urn:x:p>", "<urn:x:o>")


def made_index(root: Path) -> Path:
    root.mkdir(parents=True)
    with sqlite3.connect(root / "index.db") as database:
        database.execute("CREATE TABLE triples (record_iri TEXT, s TEXT, p TEXT, o TEXT)")
        database.execute("INSERT INTO triples VALUES (?, ?, ?, ?)", TRIPLE)
    return root


def digests(root: Path) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in root.iterdir()}


@pytest.mark.parametrize("name", URI_CHARACTERS)
def test_should_read_the_named_file_read_only_whatever_its_path_holds(tmp_path: Path, name: str) -> None:
    parent = tmp_path / "named"
    root = made_index(parent / name)
    before = digests(root)
    with read_only_connection(root / "index.db") as connection:
        assert connection.execute("SELECT count(*) FROM triples").fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM triples")
    assert digests(root) == before
    assert [path.name for path in parent.iterdir()] == [name]


@pytest.mark.parametrize("name", URI_CHARACTERS)
def test_should_read_the_index_graph_of_a_store_whose_path_holds_uri_characters(tmp_path: Path, name: str) -> None:
    parent = tmp_path / "named"
    root = made_index(parent / name)
    assert len(index_graph(root)) == 1
    assert [path.name for path in parent.iterdir()] == [name]
