import hashlib
from pathlib import Path

import pytest
from rdflib import RDF
from rdflib.namespace import PROV, SKOS

from tests.api.conftest import git_repository
from tests.kernel.support import open_kernel_store, split_example
from tests.kernel.test_gate import EXAMPLE_ORDER, extraction_graph, seed_units
from tests.store.support import record_check
from vartari.api import (
    STORE_ENV,
    STORE_USER_IRI,
    StoreNotNamedError,
    audit,
    open_store,
    propose_text,
    propose_turtle,
    repository_root,
    resolve_store,
    search,
    session_of,
    session_prefix,
)
from vartari.kernel.batch import BatchShapeError
from vartari.kernel.gate import Kernel
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.states import RecordState

OM_INGESTION = "https://w3id.org/vartari/ontology#Ingestion"


def test_should_prefer_the_store_option_over_the_environment() -> None:
    assert resolve_store("/tmp/chosen", {STORE_ENV: "/tmp/env"}) == Path("/tmp/chosen")


def test_should_use_the_environment_store_when_no_option_is_given() -> None:
    assert resolve_store(None, {STORE_ENV: "/tmp/env"}) == Path("/tmp/env")


def test_should_refuse_to_resolve_a_store_that_neither_the_option_nor_the_environment_names() -> None:
    with pytest.raises(StoreNotNamedError, match="VARTARI_STORE"):
        resolve_store(None, {})
    with pytest.raises(StoreNotNamedError, match="--store"):
        resolve_store("", {STORE_ENV: ""})


def test_should_resolve_the_git_top_level_from_a_subdirectory(tmp_path: Path) -> None:
    repository = git_repository(tmp_path / "repo")
    nested = repository / "a" / "b"
    nested.mkdir(parents=True)
    assert repository_root(nested) == repository


def test_should_use_the_absolute_directory_outside_a_git_repository(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert repository_root(plain) == plain.resolve()


def test_should_name_the_session_by_repository_digest_and_session_id(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    session = session_of(root, "s-1")
    assert session_prefix(root) == f"urn:vartari:session:{digest}:"
    assert session.iri == f"urn:vartari:session:{digest}:s-1"
    assert session.label == f"{root} s-1"


def test_should_keep_the_session_iri_valid_when_the_session_id_has_spaces(tmp_path: Path) -> None:
    session = session_of(tmp_path.resolve(), "my session")
    assert " " not in session.iri
    assert session.label.endswith(" my session")


@pytest.mark.parametrize("channel", ["model", "tool", "user"])
def test_should_accept_a_text_unit_for_each_channel(tmp_path: Path, stub_kernel: Kernel, channel: str) -> None:
    root = git_repository(tmp_path / "repo")
    with open_store(tmp_path / "store", stub_kernel) as store:
        result = propose_text(stub_kernel, store, f"note from the {channel} channel", channel, root, "s-1")
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
        [unit_iri] = result.records
        assert store.state(unit_iri).state is RecordState.ACCEPTED
        assert store.record_entry(unit_iri).kind is EventKind.LAYER1_UNIT


def test_should_link_the_ingestion_to_the_session_activity(tmp_path: Path, stub_kernel: Kernel) -> None:
    root = git_repository(tmp_path / "repo")
    session = session_of(root, "s-1")
    with open_store(tmp_path / "store", stub_kernel) as store:
        result = propose_text(stub_kernel, store, "a decision worth keeping", "model", root, "s-1")
        [unit_iri] = result.records
        accepted = frozenset({RecordState.ACCEPTED})
        [(_, _, ingestion)] = store.match(f"<{unit_iri}>", f"<{PROV.wasGeneratedBy}>", None, accepted)
        assert (ingestion, f"<{RDF.type}>", f"<{OM_INGESTION}>") in store.match(ingestion, None, None, accepted)
        assert (ingestion, f"<{PROV.wasInformedBy}>", f"<{session.iri}>") in store.match(
            ingestion, None, None, accepted
        )
        labels = store.match(f"<{session.iri}>", f"<{SKOS.prefLabel}>", None, accepted)
        assert [label for _, _, label in labels] == [f'"{session.label}"']
        assert (f"<{session.iri}>", f"<{RDF.type}>", f"<{PROV.Activity}>") in store.match(
            f"<{session.iri}>", None, None, accepted
        )


def test_should_accept_a_text_unit_with_real_hermit(tmp_path: Path, hermit_kernel: Kernel) -> None:
    root = git_repository(tmp_path / "repo")
    with open_store(tmp_path / "store", hermit_kernel) as store:
        first = propose_text(hermit_kernel, store, "the user prefers short answers", "user", root, "s-1")
        second = propose_text(hermit_kernel, store, "a second note in the same session", "model", root, "s-1")
    assert first.verdict is Verdict.ACCEPTED, first.to_json()
    assert second.verdict is Verdict.ACCEPTED, second.to_json()


def test_should_find_an_accepted_text_unit_by_a_word(tmp_path: Path, stub_kernel: Kernel) -> None:
    root = git_repository(tmp_path / "repo")
    with open_store(tmp_path / "store", stub_kernel) as store:
        [unit_iri] = propose_text(stub_kernel, store, "the zqxcheckpoint label", "model", root, "s-1").records
        hits = search(store, "zqxcheckpoint")
    assert [hit["iri"] for hit in hits] == [unit_iri]
    assert hits[0]["text"] == "the zqxcheckpoint label"
    assert hits[0]["state"] == "accepted"


def test_should_return_at_most_the_limit(tmp_path: Path, stub_kernel: Kernel) -> None:
    root = git_repository(tmp_path / "repo")
    with open_store(tmp_path / "store", stub_kernel) as store:
        for position in range(3):
            propose_text(stub_kernel, store, f"zqxlimit note {position}", "model", root, "s-1")
        assert len(search(store, "zqxlimit")) == 3
        assert len(search(store, "zqxlimit", limit=2)) == 2


def test_should_keep_only_the_records_of_one_repository_when_filtered(tmp_path: Path, stub_kernel: Kernel) -> None:
    first = git_repository(tmp_path / "first")
    second = git_repository(tmp_path / "second")
    with open_store(tmp_path / "store", stub_kernel) as store:
        [first_iri] = propose_text(stub_kernel, store, "zqxrepo from first", "model", first, "s-1").records
        [second_iri] = propose_text(stub_kernel, store, "zqxrepo from second", "model", second, "s-1").records
        assert sorted(hit["iri"] for hit in search(store, "zqxrepo")) == sorted([first_iri, second_iri])
        assert [hit["iri"] for hit in search(store, "zqxrepo", repository=first)] == [first_iri]
        assert [hit["iri"] for hit in search(store, "zqxrepo", repository=second)] == [second_iri]
        assert search(store, "zqxrepo", repository=tmp_path.resolve() / "elsewhere") == []


def test_should_apply_the_repository_filter_before_the_limit(tmp_path: Path, stub_kernel: Kernel) -> None:
    first = git_repository(tmp_path / "first")
    second = git_repository(tmp_path / "second")
    with open_store(tmp_path / "store", stub_kernel) as store:
        for position in range(3):
            propose_text(stub_kernel, store, f"zqxorder second {position}", "model", second, "s-1")
        [first_iri] = propose_text(stub_kernel, store, "zqxorder first", "model", first, "s-1").records
        assert [hit["iri"] for hit in search(store, "zqxorder", limit=1, repository=first)] == [first_iri]


def test_should_exclude_retracted_and_erased_records(tmp_path: Path, stub_kernel: Kernel) -> None:
    root = git_repository(tmp_path / "repo")
    with open_store(tmp_path / "store", stub_kernel) as store:
        [act] = propose_text(stub_kernel, store, "confirmation act", "user", root, "s-1").records
        [kept] = propose_text(stub_kernel, store, "zqxstate kept", "model", root, "s-1").records
        [retracted] = propose_text(stub_kernel, store, "zqxstate retracted", "model", root, "s-1").records
        [erased] = propose_text(stub_kernel, store, "zqxstate erased", "model", root, "s-1").records
        stub_kernel.retract(store, [retracted], act, STORE_USER_IRI)
        stub_kernel.erase(store, [erased], ErasureReason.PRIVACY, act, STORE_USER_IRI)
        assert [hit["iri"] for hit in search(store, "zqxstate")] == [kept]


def test_should_hold_a_dependent_record_for_reverification_when_its_dependency_is_erased(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    with open_store(tmp_path / "store", stub_kernel) as store:
        act = "urn:uuid:00000000-0000-4000-8000-000000000001"
        target = "urn:uuid:00000000-0000-4000-8000-000000000002"
        holder = "urn:uuid:00000000-0000-4000-8000-000000000003"
        store._append(EventKind.LAYER1_UNIT, act, b"confirmation act")
        store._append(EventKind.LAYER1_UNIT, target, b"zqxedge target")
        store._append(EventKind.LAYER1_UNIT, holder, b"zqxedge holder", (target,))
        for position, record in enumerate((act, target, holder)):
            record_check(
                store,
                f"urn:uuid:00000000-0000-4000-8000-00000000010{position}",
                record,
                Verdict.ACCEPTED,
                stub_kernel.ontology_sha256,
            )
        [before] = search(store, "holder")
        assert target in before["neighbours"]
        stub_kernel.erase(store, [target], ErasureReason.PRIVACY, act, STORE_USER_IRI)
        assert search(store, "holder") == []
        assert store.state(holder).state is RecordState.PENDING_REVERIFICATION
        assert store.state(act).state is RecordState.ACCEPTED


def test_should_audit_one_record_with_its_entries_and_state(tmp_path: Path, stub_kernel: Kernel) -> None:
    root = git_repository(tmp_path / "repo")
    with open_store(tmp_path / "store", stub_kernel) as store:
        [unit_iri] = propose_text(stub_kernel, store, "an audited note", "model", root, "s-1").records
        propose_text(stub_kernel, store, "another note", "model", root, "s-1")
        report = audit(store, unit_iri)
    kinds = [entry["kind"] for entry in report["entries"]]
    assert kinds == ["layer1_unit", "unit_description", "check_result"]
    assert report["states"] == {unit_iri: {"state": "accepted", "accepted_at": report["entries"][-1]["at"]}}
    assert report["verify"] == {"ok": True, "first_bad_seq": None, "reason": None}


def test_should_audit_the_whole_chain_without_an_iri(tmp_path: Path, stub_kernel: Kernel) -> None:
    root = git_repository(tmp_path / "repo")
    with open_store(tmp_path / "store", stub_kernel) as store:
        first = propose_text(stub_kernel, store, "first", "model", root, "s-1").records[0]
        second = propose_text(stub_kernel, store, "second", "model", root, "s-1").records[0]
        report = audit(store)
    assert [entry["seq"] for entry in report["entries"]] == list(range(6))
    assert set(report["states"]) == {first, second}


def test_should_accept_a_turtle_annotation_as_one_batch(tmp_path: Path, stub_kernel: Kernel) -> None:
    split = split_example(stub_kernel.tbox, EXAMPLE_ORDER)
    with open_kernel_store(tmp_path / "store", stub_kernel) as store:
        seed_units(store, split)
    record_iri = stub_kernel.mint()
    turtle = extraction_graph(split, record_iri).serialize(format="turtle")
    with open_store(tmp_path / "store", stub_kernel) as store:
        result = propose_turtle(stub_kernel, store, turtle)
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
        assert result.records == (record_iri,)
        assert store.state(record_iri).state is RecordState.ACCEPTED


def test_should_reject_the_whole_turtle_batch_and_name_the_candidate(tmp_path: Path, stub_kernel: Kernel) -> None:
    split = split_example(stub_kernel.tbox, EXAMPLE_ORDER)
    with open_kernel_store(tmp_path / "store", stub_kernel) as store:
        seed_units(store, split)
    record_iri = stub_kernel.mint()
    graph = extraction_graph(
        split, record_iri, f"<{record_iri}> owl:sameAs <urn:uuid:00000000-0000-4000-8000-0000000000ff> ."
    )
    with open_store(tmp_path / "store", stub_kernel) as store:
        result = propose_turtle(stub_kernel, store, graph.serialize(format="turtle"))
        assert result.verdict is Verdict.REJECTED
        payload = result.to_json()
        assert payload["rejected"] == [record_iri]
        assert any(reason["record"] == record_iri for reason in payload["reasons"])
        assert store.state(record_iri).state is RecordState.REJECTED


def test_should_refuse_turtle_with_a_loose_triple(tmp_path: Path, stub_kernel: Kernel) -> None:
    with open_store(tmp_path / "store", stub_kernel) as store, pytest.raises(BatchShapeError):
        propose_turtle(stub_kernel, store, "<urn:x:a> <urn:x:b> <urn:x:c> .")
