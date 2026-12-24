from pathlib import Path

import pytest

from tests.acceptance.support import FIXTURE, batch, new_iri, propose, task_status, typing
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.states import RecordState, derive_states
from vartari.store.store import Store

SESSION = "batch-dependency-order"


def stored_refs(store: Store, record_iri: str) -> set[str]:
    entry = store.record_entry(record_iri)
    assert entry is not None, record_iri
    return set(entry.refs)


def model_unit(kernel: Kernel, store: Store, words: str, repository: Path) -> str:
    result = api.propose_text(kernel, store, words, "model", repository, SESSION)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return result.records[0]


def typed_task(kernel: Kernel, store: Store, repository: Path) -> str:
    task = new_iri()
    source = model_unit(kernel, store, "the task is open", repository)
    typed = propose(
        kernel,
        store,
        batch(typing(task, [FIXTURE.Task]), task_status(new_iri(), [source], task, FIXTURE.potentialStatus)),
    )
    assert typed.verdict is Verdict.ACCEPTED, typed.to_json()
    return task


def retracted_by_the_user(kernel: Kernel, store: Store, repository: Path, record_iri: str) -> None:
    [act] = api.propose_text(kernel, store, "retract the first version", "user", repository, SESSION).records
    kernel.retract(store, [record_iri], act, api.STORE_USER_IRI)


def versions_by_iri_order(later_version_sorts_first: bool) -> tuple[str, str]:
    lower, higher = sorted([new_iri(), new_iri()])
    return (higher, lower) if later_version_sorts_first else (lower, higher)


@pytest.mark.parametrize(
    "later_version_sorts_first",
    [
        pytest.param(False, id="earlier-version-iri-sorts-first"),
        pytest.param(True, id="later-version-iri-sorts-first"),
    ],
)
def test_should_record_and_cascade_a_dependency_on_a_record_of_the_same_batch_whatever_the_iri_order(
    tmp_path: Path, repository: Path, kernel: Kernel, later_version_sorts_first: bool
) -> None:
    first, second = versions_by_iri_order(later_version_sorts_first)
    with api.open_store(tmp_path / "store", kernel) as store:
        task = typed_task(kernel, store, repository)
        proposed = model_unit(kernel, store, "the task may be done", repository)
        confirmed = model_unit(kernel, store, "the task may be done, checked again", repository)
        written = propose(
            kernel,
            store,
            batch(
                task_status(first, [proposed], task, FIXTURE.potentialStatus),
                task_status(second, [confirmed], task, FIXTURE.potentialStatus, previous=first),
            ),
        )
        assert written.verdict is Verdict.ACCEPTED, written.to_json()
        assert stored_refs(store, second) == {first, confirmed}
        retracted_by_the_user(kernel, store, repository, first)
        assert store.state(first).state is RecordState.RETRACTED
        assert store.state(second).state is RecordState.PENDING_REVERIFICATION
        assert derive_states(store.entries(), store.content)[second].state is RecordState.PENDING_REVERIFICATION


def test_should_record_no_dependency_on_an_iri_that_is_neither_stored_nor_in_the_batch(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    absent = new_iri()
    second, first = sorted([new_iri(), new_iri()])
    with api.open_store(tmp_path / "store", kernel) as store:
        task = typed_task(kernel, store, repository)
        proposed = model_unit(kernel, store, "the task may be done", repository)
        propose(
            kernel,
            store,
            batch(
                task_status(first, [proposed], task, FIXTURE.potentialStatus, previous=absent),
                task_status(second, [proposed], task, FIXTURE.potentialStatus, previous=first),
            ),
        )
        assert store.record_entry(absent) is None
        assert stored_refs(store, first) == {proposed}
        assert stored_refs(store, second) == {first, proposed}


def test_should_record_both_dependencies_of_a_reference_cycle_inside_one_batch(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    first, second = sorted([new_iri(), new_iri()])
    with api.open_store(tmp_path / "store", kernel) as store:
        task = typed_task(kernel, store, repository)
        proposed = model_unit(kernel, store, "the task may be done", repository)
        written = propose(
            kernel,
            store,
            batch(
                task_status(first, [proposed], task, FIXTURE.potentialStatus, previous=second),
                task_status(second, [proposed], task, FIXTURE.potentialStatus, previous=first),
            ),
        )
        assert stored_refs(store, first) == {second, proposed}
        assert stored_refs(store, second) == {first, proposed}
        assert written.verdict is Verdict.REJECTED, written.to_json()
