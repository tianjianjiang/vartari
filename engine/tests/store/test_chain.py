import hashlib

from vartari.store.chain import (
    GENESIS_HASH,
    link_digest,
    link_hash,
)


def test_should_link_a_body_by_the_digest_of_its_bytes() -> None:
    assert link_hash(GENESIS_HASH, b"body") == link_digest(GENESIS_HASH, hashlib.sha256(b"body").hexdigest())
