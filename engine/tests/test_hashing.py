import hashlib
from pathlib import Path

import pytest

from vartari import hashing
from vartari.hashing import canonical_json, file_sha256, sha256_hex
from vartari.ontology import (
    DEVELOPMENT_PATH,
    ONTOLOGY_DIR,
    RULES_PATH,
    SHAPES_PATH,
    TBOX_PATH,
    ontology_hash,
    tbox_graph,
)

LARGER_THAN_ONE_CHUNK = b"x" * (hashing.HASH_CHUNK_BYTES * 2 + 3)


def test_should_hash_file_bytes_when_file_spans_several_chunks(tmp_path: Path) -> None:
    path = tmp_path / "blob.bin"
    path.write_bytes(LARGER_THAN_ONE_CHUNK)
    assert file_sha256(path) == hashlib.sha256(LARGER_THAN_ONE_CHUNK).hexdigest()


def test_should_emit_identical_bytes_when_key_order_differs() -> None:
    first = {"b": [1, 2], "a": "é", "c": None}
    second = {"c": None, "a": "é", "b": [1, 2]}
    assert canonical_json(first) == canonical_json(second)
    assert canonical_json(first) == '{"a":"é","b":[1,2],"c":null}'.encode()


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_should_refuse_a_number_that_json_cannot_hold(number: float) -> None:
    with pytest.raises(ValueError):
        canonical_json({"a": number})


def test_should_return_hex_digest_when_bytes_are_hashed() -> None:
    assert sha256_hex(b"abc") == hashlib.sha256(b"abc").hexdigest()


def test_should_locate_ontology_files_when_resolved_from_the_package() -> None:
    assert ONTOLOGY_DIR == Path(__file__).resolve().parents[2] / "ontology"
    assert TBOX_PATH == ONTOLOGY_DIR / "memory.ttl"
    assert DEVELOPMENT_PATH == ONTOLOGY_DIR / "development.ttl"
    assert SHAPES_PATH == ONTOLOGY_DIR / "shapes.ttl"
    assert RULES_PATH == ONTOLOGY_DIR / "rules.ttl"
    assert TBOX_PATH.is_file()
    assert DEVELOPMENT_PATH.is_file()
    assert SHAPES_PATH.is_file()
    assert RULES_PATH.is_file()


def test_should_hash_memory_development_shapes_and_rules_in_that_order_when_ontology_dir_is_given(
    tmp_path: Path,
) -> None:
    (tmp_path / "memory.ttl").write_bytes(b"memory")
    (tmp_path / "development.ttl").write_bytes(b"development")
    (tmp_path / "draft-development.ttl").write_bytes(b"draft")
    (tmp_path / "shapes.ttl").write_bytes(b"shapes")
    (tmp_path / "rules.ttl").write_bytes(b"rules")
    assert ontology_hash(tmp_path) == hashlib.sha256(b"memorydevelopmentshapesrules").hexdigest()


def test_should_read_the_tbox_from_memory_and_development_only(tmp_path: Path) -> None:
    (tmp_path / "memory.ttl").write_text("<urn:x:a> <urn:x:p> <urn:x:b> .", encoding="utf-8")
    (tmp_path / "development.ttl").write_text("<urn:x:c> <urn:x:p> <urn:x:d> .", encoding="utf-8")
    (tmp_path / "draft-development.ttl").write_text("<urn:x:g> <urn:x:p> <urn:x:h> .", encoding="utf-8")
    (tmp_path / "shapes.ttl").write_text("<urn:x:e> <urn:x:p> <urn:x:f> .", encoding="utf-8")
    assert {str(subject) for subject in tbox_graph(tmp_path).subjects()} == {"urn:x:a", "urn:x:c"}
