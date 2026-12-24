from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.store.closure_support import (
    CLOSURE_SCHEMA,
    HAS_EARLIER_VERSION,
    OF_UNIT,
    OWL_SAME_AS,
    PREVIOUS_VERSION,
    accept_record,
    append_record,
    body,
    closed_edges,
    closure_snapshot,
    closure_terms,
    open_closure_store,
    partitions,
    statement,
    term,
)
from tests.store.support import ONTOLOGY_SHA256, USER_IRI, confirm, opaque_iri, query_index, record_check
from vartari.store.chain import ErasureReason, Verdict
from vartari.store.closure import ClosureSchema
from vartari.store.store import Store

EARLIER = f"<{HAS_EARLIER_VERSION}>"


@pytest.fixture
def closure_store(store_root: Path) -> Iterator[Store]:
    with open_closure_store(store_root) as opened:
        yield opened


def representative_of(store: Store, name: str) -> str:
    with store._tentative_closure(()) as (lookup, _):
        return lookup.representative(term(name))


def test_should_take_the_byte_order_minimum_member_as_representative_when_sets_merge(closure_store: Store) -> None:
    accept_record(closure_store, "c-b", body(statement("c", OWL_SAME_AS, "b")))
    accept_record(closure_store, "b-a", body(statement("b", OWL_SAME_AS, "a")))
    assert partitions(closure_store.root) == [(term("a"), (term("a"), term("b"), term("c")))]
    assert representative_of(closure_store, "c") == term("a")


def test_should_relabel_only_the_smaller_set_when_two_sets_merge(closure_store: Store) -> None:
    accept_record(closure_store, "big", body(statement("b", OWL_SAME_AS, "c"), statement("c", OWL_SAME_AS, "d")))
    before = dict(query_index(closure_store.root, "SELECT node, set_id FROM same_as_member"))
    accept_record(closure_store, "small", body(statement("a", OWL_SAME_AS, "e")))
    accept_record(closure_store, "join", body(statement("e", OWL_SAME_AS, "d")))
    after = dict(query_index(closure_store.root, "SELECT node, set_id FROM same_as_member"))
    assert {after[term(name)] for name in "bcd"} == {before[term("b")]}
    assert {after[term(name)] for name in "abcde"} == {before[term("b")]}
    assert partitions(closure_store.root) == [(term("a"), tuple(term(name) for name in "abcde"))]


def test_should_close_the_transitive_property_over_its_sub_property_edges(closure_store: Store) -> None:
    accept_record(closure_store, "ab", body(statement("a", PREVIOUS_VERSION, "b")))
    accept_record(closure_store, "bc", body(statement("b", HAS_EARLIER_VERSION, "c")))
    assert closed_edges(closure_store.root) == sorted(
        [(EARLIER, term("a"), term("b")), (EARLIER, term("a"), term("c")), (EARLIER, term("b"), term("c"))]
    )


def test_should_join_two_chains_when_a_same_as_merge_links_them(closure_store: Store) -> None:
    accept_record(closure_store, "chain-1", body(statement("p", HAS_EARLIER_VERSION, "q")))
    accept_record(closure_store, "chain-2", body(statement("r", HAS_EARLIER_VERSION, "s")))
    accept_record(closure_store, "link", body(statement("q", OWL_SAME_AS, "r")))
    assert closed_edges(closure_store.root) == sorted(
        [(EARLIER, term("p"), term("q")), (EARLIER, term("p"), term("s")), (EARLIER, term("q"), term("s"))]
    )


def test_should_cascade_functional_property_merges_when_a_merge_meets_another_value(closure_store: Store) -> None:
    accept_record(closure_store, "x-y1", body(statement("x", OF_UNIT, "y1"), statement("y1", OF_UNIT, "z1")))
    accept_record(closure_store, "x-y2", body(statement("x", OF_UNIT, "y2"), statement("y2", OF_UNIT, "z2")))
    assert partitions(closure_store.root) == [
        (term("y1"), (term("y1"), term("y2"))),
        (term("z1"), (term("z1"), term("z2"))),
    ]


def test_should_ignore_a_record_when_it_is_pending_or_rejected(closure_store: Store) -> None:
    append_record(closure_store, "pending", body(statement("a", OWL_SAME_AS, "b")))
    rejected = append_record(closure_store, "rejected", body(statement("c", OWL_SAME_AS, "d")))
    record_check(closure_store, opaque_iri("closure-reject"), rejected, Verdict.REJECTED, ONTOLOGY_SHA256)
    assert closure_snapshot(closure_store.root) == {"partitions": [], "closed": [], "same_as": []}


def test_should_leave_every_closure_table_unchanged_when_the_tentative_maintenance_ends(closure_store: Store) -> None:
    accept_record(closure_store, "base", body(statement("b", OWL_SAME_AS, "c"), statement("c", PREVIOUS_VERSION, "d")))
    before = closure_snapshot(closure_store.root)
    candidate = append_record(closure_store, "candidate", body(statement("a", OWL_SAME_AS, "b")))
    with closure_store._tentative_closure((candidate,)) as (lookup, change):
        assert lookup.representative(term("c")) == term("a")
        assert term("a") in change.merged
        assert (EARLIER, term("a"), term("d")) in lookup.closed_edges(term("b"))
    assert closure_snapshot(closure_store.root) == before
    assert representative_of(closure_store, "c") == term("b")


def test_should_split_the_set_and_drop_erased_iris_when_a_same_as_link_is_erased(closure_store: Store) -> None:
    accept_record(closure_store, "ab", body(statement("a", OWL_SAME_AS, "b")))
    link = accept_record(closure_store, "b-only", body(statement("b", OWL_SAME_AS, "only")))
    accept_record(closure_store, "only-c", body(statement("b", OWL_SAME_AS, "c")))
    act = confirm(closure_store)
    closure_store._erase([link], ErasureReason.PRIVACY, act, USER_IRI)
    live = closure_snapshot(closure_store.root)
    assert live["partitions"] == [(term("a"), (term("a"), term("b"), term("c")))]
    assert term("only") not in closure_terms(closure_store.root)
    closure_store.rebuild_index()
    assert closure_snapshot(closure_store.root) == live


def test_should_split_the_closure_and_drop_erased_iris_when_a_chain_link_is_erased(closure_store: Store) -> None:
    accept_record(closure_store, "ab", body(statement("a", HAS_EARLIER_VERSION, "b")))
    link = accept_record(closure_store, "bc", body(statement("b", HAS_EARLIER_VERSION, "gone")))
    accept_record(closure_store, "cd", body(statement("gone", HAS_EARLIER_VERSION, "d")))
    act = confirm(closure_store)
    closure_store._erase([link], ErasureReason.PRIVACY, act, USER_IRI)
    live = closure_snapshot(closure_store.root)
    assert live["closed"] == sorted([(EARLIER, term("a"), term("b")), (EARLIER, term("gone"), term("d"))])
    closure_store.rebuild_index()
    assert closure_snapshot(closure_store.root) == live


def test_should_remove_every_erased_only_iri_from_the_closure_tables_when_records_are_erased(
    closure_store: Store,
) -> None:
    secret = accept_record(
        closure_store,
        "secret",
        body(statement("secret-a", OWL_SAME_AS, "secret-b"), statement("secret-b", PREVIOUS_VERSION, "secret-c")),
    )
    accept_record(closure_store, "kept", body(statement("kept-a", OWL_SAME_AS, "kept-b")))
    act = confirm(closure_store)
    closure_store._erase([secret], ErasureReason.CONFIDENTIALITY, act, USER_IRI)
    assert not {iri for iri in closure_terms(closure_store.root) if "secret" in iri}
    assert closure_terms(closure_store.root) == {term("kept-a"), term("kept-b")}


def test_should_drop_a_retracted_record_from_the_closure(closure_store: Store) -> None:
    accept_record(closure_store, "ab", body(statement("a", OWL_SAME_AS, "b")))
    retracted = accept_record(closure_store, "bc", body(statement("b", OWL_SAME_AS, "c")))
    act = confirm(closure_store)
    closure_store._retract([retracted], act, USER_IRI)
    assert partitions(closure_store.root) == [(term("a"), (term("a"), term("b")))]


def test_should_equal_the_live_closure_when_the_index_is_rebuilt_from_the_ledger(closure_store: Store) -> None:
    accept_record(closure_store, "1", body(statement("m", OWL_SAME_AS, "k"), statement("k", PREVIOUS_VERSION, "j")))
    accept_record(closure_store, "2", body(statement("j", HAS_EARLIER_VERSION, "h"), statement("z", OF_UNIT, "m")))
    accept_record(closure_store, "3", body(statement("z", OF_UNIT, "a"), statement("a", PREVIOUS_VERSION, "y")))
    removed = accept_record(closure_store, "4", body(statement("y", OWL_SAME_AS, "w")))
    act = confirm(closure_store)
    closure_store._erase([removed], ErasureReason.LEGAL, act, USER_IRI)
    live = closure_snapshot(closure_store.root)
    assert live["partitions"] and live["closed"]
    closure_store.rebuild_index()
    assert closure_snapshot(closure_store.root) == live


def test_should_recompute_the_closure_when_the_index_opens_with_another_schema(store_root: Path) -> None:
    with open_closure_store(store_root, ClosureSchema()) as store:
        accept_record(store, "ab", body(statement("a", PREVIOUS_VERSION, "b")))
        assert closed_edges(store_root) == []
    with open_closure_store(store_root, CLOSURE_SCHEMA) as reopened:
        assert closed_edges(reopened.root) == [(EARLIER, term("a"), term("b"))]
