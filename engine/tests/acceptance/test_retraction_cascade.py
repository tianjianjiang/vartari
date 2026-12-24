import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.acceptance.test_accepted_view_integrity import (
    PATIENT_TIME_LIMIT_S,
    SESSION,
    USER,
    annotation,
    annotation_turtle,
    confirmation,
    ntriples_body,
    user_unit,
    violations_of,
)
from tests.store.support import record_check
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

RETRACTED_WORDS = "the deadline is Friday"
KEPT_WORDS = "the venue is Room 4"


@pytest.fixture(scope="module")
def patient_kernel(fixture_ontology: Path) -> Iterator[Kernel]:
    opened = Kernel.open(fixture_ontology, time_limit_s=PATIENT_TIME_LIMIT_S)
    yield opened
    opened.close()


def annotation_without_refs(kernel: Kernel, store: Store, unit: str) -> str:
    record = f"urn:uuid:{uuid.uuid4()}"
    entry = store._append(EventKind.ANNOTATION, record, ntriples_body(annotation_turtle(unit, record)), ())
    assert entry.refs == ()
    record_check(store, f"urn:uuid:{uuid.uuid4()}", record, Verdict.ACCEPTED, kernel.ontology_sha256)
    assert store.state(record).state is RecordState.ACCEPTED
    return record


def test_should_leave_no_accepted_annotation_on_a_retracted_unit_when_its_entry_has_no_refs(
    tmp_path: Path, repository: Path, patient_kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        unit = user_unit(patient_kernel, store, RETRACTED_WORDS, repository)
        reading = annotation_without_refs(patient_kernel, store, unit)
        act = confirmation(patient_kernel, store, repository, "Retract that unit?")
        patient_kernel.retract(store, [unit], act, USER)
        assert store.state(reading).state is not RecordState.ACCEPTED
        assert violations_of(store, patient_kernel) == []


def test_should_leave_no_accepted_annotation_on_a_retracted_unit_when_its_entry_has_refs(
    tmp_path: Path, repository: Path, patient_kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        unit = user_unit(patient_kernel, store, RETRACTED_WORDS, repository)
        reading = annotation(patient_kernel, store, unit)
        act = confirmation(patient_kernel, store, repository, "Retract that unit?")
        patient_kernel.retract(store, [unit], act, USER)
        assert store.state(reading).state is not RecordState.ACCEPTED
        assert violations_of(store, patient_kernel) == []


def test_should_keep_an_annotation_without_refs_accepted_when_another_unit_is_retracted(
    tmp_path: Path, repository: Path, patient_kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        retracted = user_unit(patient_kernel, store, RETRACTED_WORDS, repository)
        kept = user_unit(patient_kernel, store, KEPT_WORDS, repository)
        reading = annotation_without_refs(patient_kernel, store, kept)
        act = confirmation(patient_kernel, store, repository, "Retract the deadline unit?")
        patient_kernel.retract(store, [retracted], act, USER)
        assert store.state(reading).state is RecordState.ACCEPTED
        assert violations_of(store, patient_kernel) == []


def test_should_accept_a_later_user_unit_when_the_unit_a_confirmation_act_answers_is_retracted(
    tmp_path: Path, repository: Path, patient_kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        answered = user_unit(patient_kernel, store, RETRACTED_WORDS, repository)
        act = user_unit(patient_kernel, store, "retract that", repository, responds_to=answered)
        patient_kernel.retract(store, [answered], act, USER)
        assert store.state(act).state is RecordState.PENDING_REVERIFICATION
        assert violations_of(store, patient_kernel) == []
        later = api.propose_text(patient_kernel, store, "next question", "user", repository, SESSION)
        assert later.verdict is Verdict.ACCEPTED, later.to_json()
