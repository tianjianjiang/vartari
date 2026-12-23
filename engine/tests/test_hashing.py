import hashlib
from pathlib import Path

import pytest

from vartari import hashing
from vartari.hashing import canonical_json, file_sha256, sha256_hex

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
