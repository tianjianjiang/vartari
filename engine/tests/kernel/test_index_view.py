from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF, BNode, Literal, URIRef

from tests.kernel.support import (
    EXAMPLE_PATH,
    OM,
    append_pending,
    nt_bytes,
    open_kernel_store,
    seed_accepted,
    turtle_graph,
)
from tests.store.support import ONTOLOGY_SHA256, opaque_iri, open_store, record_check
from vartari.kernel.gate import Kernel
from vartari.kernel.index_view import IndexView, TermCodec, delta_graph, skolem_blank, view_graph
from vartari.kernel.scopes import ScopeRequest
from vartari.store.chain import EventKind, Verdict
from vartari.store.ntriples import SKOLEM_PATH

NODE_A = URIRef("urn:vartari-test:node-a")
NODE_B = URIRef("urn:vartari-test:node-b")
NODE_C = URIRef("urn:vartari-test:node-c")


def view_of(store, delta: rdflib.Graph | None = None, tbox: rdflib.Graph | None = None) -> rdflib.Graph:
    return rdflib.Graph(store=IndexView(store, delta or rdflib.Graph(), TermCodec(), tbox or rdflib.Graph()))


def test_should_return_only_accepted_records_triples_when_the_view_is_queried(tmp_path: Path) -> None:
    with open_store(tmp_path / "store") as store:
        seed_accepted(store, "a-b", turtle_graph("<urn:vartari-test:node-a> owl:sameAs <urn:vartari-test:node-b> ."))
        append_pending(store, "a-c", turtle_graph("<urn:vartari-test:node-a> owl:sameAs <urn:vartari-test:node-c> ."))
        graph = view_of(store)
        assert set(graph.objects(NODE_A, OWL.sameAs)) == {NODE_B}
        assert set(graph.subjects(OWL.sameAs, NODE_B)) == {NODE_A}


def test_should_exclude_check_result_bodies_from_the_scope_source(tmp_path: Path) -> None:
    with open_store(tmp_path / "store") as store:
        target = seed_accepted(store, "target", turtle_graph("<urn:vartari-test:node-a> a om:Quote ."))
        report = nt_bytes(turtle_graph("<urn:vartari-test:node-c> owl:sameAs <urn:vartari-test:node-a> ."))
        record_check(store, opaque_iri("view-check"), target, Verdict.ACCEPTED, ONTOLOGY_SHA256, body=report)
        assert list(view_of(store).subjects(None, NODE_A)) == []


def test_should_add_the_delta_and_the_tbox_to_the_store_triples_when_the_view_is_queried(tmp_path: Path) -> None:
    delta = rdflib.Graph()
    delta.add((NODE_A, OWL.sameAs, NODE_C))
    tbox = rdflib.Graph()
    tbox.add((OM.Quote, RDF.type, OWL.Class))
    with open_store(tmp_path / "store") as store:
        seed_accepted(store, "a-b", turtle_graph("<urn:vartari-test:node-a> owl:sameAs <urn:vartari-test:node-b> ."))
        graph = view_of(store, delta, tbox)
        assert set(graph.objects(NODE_A, OWL.sameAs)) == {NODE_B, NODE_C}
        assert set(graph.objects(OM.Quote, RDF.type)) == {OWL.Class}


def test_should_refuse_a_pattern_without_subject_or_object(tmp_path: Path) -> None:
    with open_store(tmp_path / "store") as store, pytest.raises(ValueError, match="subject or an object"):
        list(view_of(store).triples((None, OWL.sameAs, None)))


def test_should_refuse_writes_when_the_view_is_changed(tmp_path: Path) -> None:
    with open_store(tmp_path / "store") as store, pytest.raises(TypeError, match="read-only"):
        view_of(store).add((NODE_A, OWL.sameAs, NODE_B))


def test_should_restore_blank_nodes_when_skolem_iris_are_read_into_a_scope(tmp_path: Path) -> None:
    record_iri = opaque_iri("skolem-record")
    body = b"<urn:vartari-test:node-a> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> _:r .\n"
    body += b'_:r <http://www.w3.org/2000/01/rdf-schema#label> "restriction" .\n'
    with open_store(tmp_path / "store") as store:
        entry = store._append(EventKind.ONTOLOGY_ASSERTION, record_iri, body)
        record_check(store, opaque_iri("skolem-check"), record_iri, Verdict.ACCEPTED, ONTOLOGY_SHA256)
        stored = store.content(entry.content_sha256 or "")
        assert stored is not None and SKOLEM_PATH.encode() in stored
        codec = TermCodec()
        restriction = codec.node(f"<{record_iri}{SKOLEM_PATH}r>")
        assert restriction == skolem_blank(f"{record_iri}{SKOLEM_PATH}r")
        assert isinstance(restriction, BNode)
        graph = rdflib.Graph(store=IndexView(store, rdflib.Graph(), codec, rdflib.Graph()))
        assert set(graph.objects(NODE_A, RDF.type)) == {restriction}
        assert set(graph.objects(restriction, None)) == {Literal("restriction")}
        delta = delta_graph(stored, TermCodec())
        assert set(delta.objects(NODE_A, RDF.type)) == {restriction}


def test_should_give_the_same_term_back_when_a_term_round_trips_through_the_codec() -> None:
    codec = TermCodec()
    terms = [
        "<urn:vartari-test:node-a>",
        '"plain"',
        '"tagged"@en',
        '"5"^^<http://www.w3.org/2001/XMLSchema#integer>',
        '"line\\nbreak \\"quoted\\""',
        "<urn:uuid:00000000-0000-4000-8000-000000000000/.well-known/genid/b0>",
    ]
    assert [codec.term(codec.node(term)) for term in terms] == terms


@pytest.mark.parametrize("scope", ["khop1", "read_path"])
def test_should_give_the_same_scope_as_an_in_memory_graph_when_the_store_holds_the_example(
    stub_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = stub_kernels[scope]
    example = rdflib.Graph().parse(EXAMPLE_PATH, format="turtle")
    annotation = URIRef("https://w3id.org/vartari/example#extraction_lives")
    copy = URIRef(opaque_iri("view-equivalence-copy"))
    delta_source = rdflib.Graph()
    for subject, predicate, obj in example.triples((annotation, None, None)):
        delta_source.add((copy, predicate, obj))
    with open_kernel_store(tmp_path / "store", kernel) as store:
        seeded = seed_accepted(store, "example", example)
        pending = append_pending(store, "copy", delta_source)
        codec = TermCodec()
        stored = store.content(store.record_entry(seeded).content_sha256)
        delta = delta_graph(store.content(store.record_entry(pending).content_sha256), codec)
        through_view = kernel.extract(store, delta, (pending,), codec)
    memory = rdflib.Graph()
    memory += kernel.tbox
    memory += delta_graph(stored, TermCodec())
    memory += delta
    affected = frozenset(kernel._gate.affected_nodes(delta, memory))
    in_memory = kernel._scope.extract(ScopeRequest(memory, delta, affected))
    assert through_view.affected == affected
    assert set(through_view.scope.graph) == set(in_memory.graph)
    assert len(through_view.scope.graph) > len(delta)


def test_should_catch_up_once_per_view_instead_of_once_per_index_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_store(tmp_path / "store") as store:
        seed_accepted(store, "a-b", turtle_graph("<urn:vartari-test:node-a> owl:sameAs <urn:vartari-test:node-b> ."))
        calls = []
        original = store.catch_up
        monkeypatch.setattr(store, "catch_up", lambda: calls.append(1) or original())
        graph = view_graph(store, rdflib.Graph(), TermCodec(), rdflib.Graph())
        for node in (NODE_A, NODE_B, NODE_C):
            list(graph.objects(node, OWL.sameAs))
            list(graph.subjects(OWL.sameAs, node))
        assert set(graph.objects(NODE_A, OWL.sameAs)) == {NODE_B}
        assert len(calls) == 1
