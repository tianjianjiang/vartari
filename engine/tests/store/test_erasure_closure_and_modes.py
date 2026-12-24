import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.store.support import ANNOTATION_IRI, USER_IRI, confirm, opaque_iri, open_store
from vartari import journal
from vartari.journal import Staged
from vartari.store.chain import ErasureReason, EventKind
from vartari.store.states import RecordState
from vartari.store.store import Store

PASSAGE = "the phrase to erase is zqxneedle9931 indeed"
SOURCE_IRI = opaque_iri("closure-source")
DESCRIPTION_IRI = opaque_iri("closure-description")
DESCRIPTION_TEXT = "zqxdescription4410"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "store") as opened:
        yield opened


def test_should_erase_the_bytes_of_every_record_the_receipt_lists_when_a_description_follows_a_quoting_record(
    store: Store,
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, f"The user wrote: {PASSAGE}.".encode())
    store._append(
        EventKind.ANNOTATION,
        ANNOTATION_IRI,
        f'<{ANNOTATION_IRI}> <urn:vartari-test:quotes> "{PASSAGE}" .\n'.encode(),
        refs=(SOURCE_IRI,),
    )
    description = store._append(
        EventKind.UNIT_DESCRIPTION,
        DESCRIPTION_IRI,
        f'<{DESCRIPTION_IRI}> <urn:vartari-test:label> "{DESCRIPTION_TEXT}" .\n'.encode(),
        (ANNOTATION_IRI,),
    )
    receipt = store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert DESCRIPTION_IRI in receipt.erased_records
    assert store.state(ANNOTATION_IRI).state is RecordState.ERASED
    assert description.content_sha256 in receipt.entry.erased
    assert store.content(description.content_sha256) is None


def test_should_create_the_store_folder_for_its_owner_only_when_the_store_is_new(tmp_path: Path) -> None:
    root = tmp_path / "new-store"
    with open_store(root):
        pass
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_should_create_a_private_store_folder_when_an_entry_is_staged_before_the_store_opens(tmp_path: Path) -> None:
    root = tmp_path / "unopened-store"
    entry = Staged(
        iri=opaque_iri("staged-before-open"),
        kind=journal.TEXT,
        observed_at="2026-12-23T10:00:00+09:00",
        body="a note staged before the store first opens",
    )
    previous_umask = os.umask(0o022)
    try:
        staged = journal.stage(root, entry)
        journal.discard(root, staged)
    finally:
        os.umask(previous_umask)
    folders = (root, journal.journal_dir(root), journal.discarded_dir(root))
    assert {folder.name: stat.S_IMODE(folder.stat().st_mode) for folder in folders} == {
        "unopened-store": 0o700,
        "journal": 0o700,
        "discarded": 0o700,
    }
