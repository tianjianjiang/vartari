import contextlib
import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from rdflib import URIRef

from vartari import cli
from vartari.api import OM, open_store, session_of, text_candidate, text_unit_graph
from vartari.checkpoint import resume, write_checkpoint
from vartari.kernel.gate import Kernel
from vartari.reingest import reingest
from vartari.store.chain import EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

KernelOpener = Callable[[], AbstractContextManager[Kernel]]
LABEL = "reingest_label"
BODY = "## Completed\n- [x] reingest command\n"
OTHER_BODY = "## Completed\n- [x] another body\n"


def opener_of(kernel: Kernel) -> KernelOpener:
    @contextlib.contextmanager
    def opened() -> Iterator[Kernel]:
        yield kernel

    return opened


def hold(store: Store, impatient_kernel: Kernel, repository: Path, body: str = BODY, session: str = "s-held") -> str:
    written = write_checkpoint(impatient_kernel, store, LABEL, body, repository, session)
    [unit] = written.records
    assert store.state(unit).state is RecordState.HELD_FOR_REINGESTION
    return unit


def accept(store: Store, kernel: Kernel, repository: Path, body: str = BODY, session: str = "s-accepted") -> str:
    written = write_checkpoint(kernel, store, LABEL, body, repository, session)
    assert written.verdict == str(Verdict.ACCEPTED), written.to_json()
    [unit] = written.records
    return unit


def hold_without_observation_time(store: Store, kernel: Kernel, repository: Path) -> str:
    unit = kernel.mint()
    graph = text_unit_graph(
        BODY, "model", session_of(repository, "s-broken"), unit, repository, "2026-12-13T10:00:00+09:00"
    )
    graph.remove((URIRef(unit), OM.observationTime, None))
    outcome = kernel.propose_batch(store, (text_candidate(BODY, unit, graph),))
    assert outcome.verdict is Verdict.REJECTED
    assert store.state(unit).state is RecordState.HELD_FOR_REINGESTION
    return unit


def chain_length(store: Store) -> int:
    return len(store.entries())


def text_of(store: Store, unit: str) -> bytes:
    entry = store.record_entry(unit)
    assert entry is not None and entry.content_sha256 is not None
    content = store.content(entry.content_sha256)
    assert content is not None
    return content


def test_should_accept_a_held_units_bytes_as_a_new_unit_when_reingested(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        held = hold(store, impatient_kernel, repository)
        result = reingest(kernel, store, tmp_path / "store")
        [outcome] = result.outcomes
        assert outcome.held == held
        assert outcome.unit is not None and outcome.unit != held
        assert outcome.verdict == str(Verdict.ACCEPTED)
        assert store.state(outcome.unit).state is RecordState.ACCEPTED
        assert text_of(store, outcome.unit) == BODY.encode()
        assert store.state(held).state is RecordState.HELD_FOR_REINGESTION


@pytest.mark.parametrize("name", ["store#1", "store?1", "store%41"])
def test_should_reingest_a_held_unit_when_the_store_path_holds_a_character_with_a_meaning_in_a_uri(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel, name: str
) -> None:
    stores = tmp_path / "stores"
    stores.mkdir()
    with open_store(stores / name, kernel) as store:
        hold(store, impatient_kernel, repository)
        [outcome] = reingest(kernel, store, stores / name).outcomes
        assert outcome.verdict == str(Verdict.ACCEPTED)
    assert [path.name for path in stores.iterdir()] == [name]


def test_should_describe_the_new_unit_by_its_own_iri_when_reingested(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        held = hold(store, impatient_kernel, repository)
        [outcome] = reingest(kernel, store, tmp_path / "store").outcomes
        assert outcome.unit is not None
        descriptions = {
            entry.refs[0]: store.content(entry.content_sha256 or "").decode()  # type: ignore[union-attr]
            for entry in store.entries()
            if entry.kind is EventKind.UNIT_DESCRIPTION and entry.refs
        }
        assert f"<{outcome.unit}>" in descriptions[outcome.unit]
        assert held not in descriptions[outcome.unit]


def test_should_skip_a_held_unit_whose_bytes_are_accepted_in_another_unit_when_reingested(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        held = hold(store, impatient_kernel, repository)
        twin = accept(store, kernel, repository)
        before = chain_length(store)
        result = reingest(kernel, store, tmp_path / "store")
        assert result.outcomes == ()
        assert [(skipped.held, skipped.accepted_in) for skipped in result.skipped] == [(held, twin)]
        assert chain_length(store) == before


def test_should_leave_the_resume_held_list_when_the_bytes_are_accepted_in_another_unit(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        held = hold(store, impatient_kernel, repository)
        assert resume(kernel, store, tmp_path / "store", LABEL)["held"] == [held]
        accept(store, kernel, repository)
        assert resume(kernel, store, tmp_path / "store", LABEL)["held"] == []


def test_should_leave_the_resume_held_list_when_reingest_accepted_the_bytes(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        held = hold(store, impatient_kernel, repository)
        assert resume(kernel, store, tmp_path / "store", LABEL)["held"] == [held]
        reingest(kernel, store, tmp_path / "store")
        assert resume(kernel, store, tmp_path / "store", LABEL)["held"] == []


def test_should_list_held_units_by_iri_only_when_resuming(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        first = hold(store, impatient_kernel, repository)
        second = hold(store, impatient_kernel, repository, OTHER_BODY, "s-held-2")
        held = resume(kernel, store, tmp_path / "store", LABEL)["held"]
        assert held == sorted([first, second])
        assert all(isinstance(item, str) and item.startswith("urn:uuid:") for item in held)
        assert BODY not in json.dumps(held) and OTHER_BODY not in json.dumps(held)


def held_count(store: Store) -> int:
    return sum(1 for derived in store.states().values() if derived.state is RecordState.HELD_FOR_REINGESTION)


def test_should_never_reject_a_layer_1_unit_when_reingest_fails_again(
    tmp_path: Path, repository: Path, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", impatient_kernel) as store:
        held = hold(store, impatient_kernel, repository)
        tip = store.tip()
        [outcome] = reingest(impatient_kernel, store, tmp_path / "store", impatient_kernel.time_limit_s).outcomes
        assert outcome.held == held
        assert outcome.unit is None
        assert outcome.verdict == str(Verdict.TIMEOUT)
        assert outcome.state == str(RecordState.HELD_FOR_REINGESTION)
        assert store.state(held).state is RecordState.HELD_FOR_REINGESTION
        assert store.tip() == tip
        assert RecordState.REJECTED not in {state.state for state in store.states().values()}


def test_should_keep_one_held_unit_and_move_no_chain_head_when_a_timing_out_gate_runs_reingest_three_times(
    tmp_path: Path, repository: Path, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with open_store(root, impatient_kernel) as store:
        held = hold(store, impatient_kernel, repository)
        tip = store.tip()
        for _ in range(3):
            result = reingest(impatient_kernel, store, root, impatient_kernel.time_limit_s)
            assert [(item.held, item.unit, item.verdict) for item in result.still_held] == [
                (held, None, str(Verdict.TIMEOUT))
            ]
            assert result.accepted == () and result.skipped == ()
            assert result.validation is None
            assert held_count(store) == 1
            assert resume(impatient_kernel, store, root, LABEL)["held"] == [held]
            assert store.tip() == tip


def test_should_leave_the_original_held_and_write_nothing_when_the_shapes_reject_the_retry(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        held = hold_without_observation_time(store, kernel, repository)
        tip = store.tip()
        [outcome] = reingest(kernel, store, tmp_path / "store").outcomes
        assert outcome.held == held
        assert outcome.unit is None
        assert outcome.verdict == str(Verdict.REJECTED)
        assert outcome.state == str(RecordState.HELD_FOR_REINGESTION)
        assert outcome.reasons
        assert held_count(store) == 1
        assert store.tip() == tip
        assert RecordState.REJECTED not in {state.state for state in store.states().values()}


def test_should_try_each_held_unit_of_the_same_bytes_without_writing_when_the_gate_keeps_failing(
    tmp_path: Path, repository: Path, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with open_store(root, impatient_kernel) as store:
        first = hold(store, impatient_kernel, repository, BODY, "s-held-1")
        second = hold(store, impatient_kernel, repository, BODY, "s-held-2")
        tip = store.tip()
        result = reingest(impatient_kernel, store, root, impatient_kernel.time_limit_s)
        assert sorted(item.held for item in result.still_held) == sorted([first, second])
        assert held_count(store) == 2
        assert store.tip() == tip


def test_should_write_nothing_when_reingest_runs_a_second_time(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        held = hold(store, impatient_kernel, repository)
        first = reingest(kernel, store, tmp_path / "store")
        [accepted] = first.accepted
        before = chain_length(store)
        second = reingest(kernel, store, tmp_path / "store")
        assert second.outcomes == ()
        assert [(skipped.held, skipped.accepted_in) for skipped in second.skipped] == [(held, accepted.unit)]
        assert second.validation is None
        assert chain_length(store) == before


def test_should_propose_one_unit_when_two_held_units_share_their_bytes(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        first = hold(store, impatient_kernel, repository, BODY, "s-held-1")
        second = hold(store, impatient_kernel, repository, BODY, "s-held-2")
        result = reingest(kernel, store, tmp_path / "store")
        assert len(result.outcomes) == 1
        assert result.outcomes[0].held in {first, second}
        assert [skipped.held for skipped in result.skipped] == [({first, second} - {result.outcomes[0].held}).pop()]
        assert result.outcomes[0].unit is not None
        assert result.skipped[0].accepted_in == result.outcomes[0].unit


def test_should_leave_a_pending_copy_without_description_alone_when_reingested(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", kernel) as store:
        pending = "urn:uuid:0aeaa263-5ea7-50d1-a0e9-b34ace7bb575"
        store._append(EventKind.LAYER1_UNIT, pending, b"a copy without description")
        before = chain_length(store)
        result = reingest(kernel, store, tmp_path / "store")
        assert result.outcomes == () and result.skipped == ()
        assert chain_length(store) == before
        assert store.state(pending).state is RecordState.PENDING


def test_should_report_counts_and_chain_results_from_the_cli(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "store"
    with open_store(root, kernel) as store:
        held = hold(store, impatient_kernel, repository)
        twin = accept(store, kernel, repository, OTHER_BODY)
        duplicate = hold(store, impatient_kernel, repository, OTHER_BODY, "s-held-other")
    with contextlib.chdir(repository):
        code = cli.main(["reingest", "--store", str(root)], open_kernel=opener_of(kernel))
    report = json.loads(capsys.readouterr().out)
    assert code == 0, report
    assert report["counts"] == {"held_before": 2, "accepted": 1, "skipped": 1, "still_held": 0}
    assert [item["held"] for item in report["accepted"]] == [held]
    assert [(item["held"], item["accepted_in"]) for item in report["skipped"]] == [(duplicate, twin)]
    assert report["verify"]["ok"] is True
    assert report["validate"]["conforms"] is True
    assert BODY not in json.dumps(report) and OTHER_BODY not in json.dumps(report)


def test_should_exit_with_not_accepted_when_a_unit_stays_held_from_the_cli(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "store"
    with open_store(root, impatient_kernel) as store:
        hold(store, impatient_kernel, repository)
    with open_store(root, impatient_kernel) as store:
        tip = store.tip()
    with contextlib.chdir(repository):
        code = cli.main(
            ["reingest", "--store", str(root), "--time-limit", str(impatient_kernel.time_limit_s)],
            open_kernel=opener_of(impatient_kernel),
        )
    report = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_NOT_ACCEPTED, report
    assert report["counts"]["still_held"] == 1
    assert report["still_held"][0]["unit"] is None
    with open_store(root, impatient_kernel) as store:
        assert store.tip() == tip
