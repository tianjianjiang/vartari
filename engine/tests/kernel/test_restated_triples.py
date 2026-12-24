from pathlib import Path

import pytest
import rdflib
from rdflib import RDF, RDFS, XSD, BNode, Literal, Namespace, URIRef

from tests.kernel.support import OM, append_pending, seed_accepted
from vartari import api
from vartari.kernel.gate import SCOPE_NAMES, Kernel
from vartari.kernel.index_view import TermCodec, novel_triples, view_graph
from vartari.kernel.shacl_warm import flagged_focus_nodes
from vartari.store.chain import Verdict
from vartari.store.store import Store, local_now

ROOT = Path("/restated/repository")
SESSION = "restated"
AGENT = URIRef(api.STORE_USER_IRI)
EARLIER_USER_UNITS = 4
EX = Namespace("https://w3id.org/vartari/example#")


def user_unit_delta(kernel: Kernel, text: str) -> rdflib.Graph:
    session = api.session_of(ROOT, SESSION)
    return api.text_unit_graph(text, "user", session, kernel.mint(), ROOT, local_now())


def without_subjects(graph: rdflib.Graph, *subjects: URIRef) -> rdflib.Graph:
    kept = rdflib.Graph()
    for triple in graph:
        if triple[0] not in subjects:
            kept.add(triple)
    return kept


def agent_defect() -> rdflib.Graph:
    defect = rdflib.Graph()
    defect.add((AGENT, RDF.type, OM.Assertion))
    return defect


def earlier_user_units(kernel: Kernel, store: Store) -> list[str]:
    units = []
    for number in range(EARLIER_USER_UNITS):
        result = api.propose_text(kernel, store, f"earlier turn {number}", "user", ROOT, SESSION)
        assert result.verdict is Verdict.ACCEPTED
        units.append(result.outcome.outcomes[0].record_iri)
    return units


def test_should_check_a_user_unit_by_its_new_triples_and_its_subjects_when_earlier_units_share_the_agent(
    stub_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    kernel = stub_kernels["khop1"]
    with api.open_store(tmp_path / "store", kernel) as store:
        earlier = earlier_user_units(kernel, store)
        delta = user_unit_delta(kernel, "the next turn")
        session = URIRef(api.session_of(ROOT, SESSION).iri)
        alone = without_subjects(delta, AGENT, session)
        whole = kernel.extract(store, delta)
        new_only = kernel.extract(store, alone)
    assert whole.affected == new_only.affected | {AGENT, session}
    assert whole.scope.nodes == new_only.scope.nodes
    assert not {URIRef(unit) for unit in earlier} & whole.affected


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_flag_a_new_type_on_the_agent_when_it_hides_among_restated_agent_triples(
    stub_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = stub_kernels[scope]
    with api.open_store(tmp_path / "store", kernel) as store:
        earlier_user_units(kernel, store)
        delta = user_unit_delta(kernel, "the next turn")
        delta.add((AGENT, RDF.type, OM.Assertion))
        extracted = kernel.extract(store, delta)
        result = kernel.validate_shapes(extracted)
    assert AGENT in extracted.affected
    assert not result.conforms
    assert AGENT in flagged_focus_nodes(result.report)


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_flag_a_second_agent_label_that_differs_from_the_stored_one_only_by_its_language_tag(
    stub_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = stub_kernels[scope]
    with api.open_store(tmp_path / "store", kernel) as store:
        earlier_user_units(kernel, store)
        delta = user_unit_delta(kernel, "the next turn")
        delta.add((AGENT, RDFS.label, Literal(api.USER_LABEL, lang="en")))
        extracted = kernel.extract(store, delta)
        result = kernel.validate_shapes(extracted)
    assert not result.conforms
    assert AGENT in flagged_focus_nodes(result.report)


def test_should_treat_triples_of_a_record_that_is_not_accepted_as_new(
    stub_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    kernel = stub_kernels["khop1"]
    pending_agent = rdflib.Graph()
    pending_agent.add((AGENT, RDF.type, OM.Agent))
    pending_agent.add((AGENT, RDFS.label, Literal(api.USER_LABEL)))
    pending_agent.add((AGENT, OM.agentKind, OM.humanUser))
    with api.open_store(tmp_path / "store", kernel) as store:
        append_pending(store, "agent", pending_agent)
        codec = TermCodec()
        source = view_graph(store, pending_agent, codec, kernel.tbox)
        novel = novel_triples(pending_agent, source)
    assert set(novel) == set(pending_agent)


def test_should_treat_a_triple_with_a_blank_node_as_new_when_an_accepted_record_holds_the_same_triple(
    stub_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    kernel = stub_kernels["khop1"]
    stored = rdflib.Graph()
    blank = BNode()
    stored.add((EX.holder, EX.part, blank))
    stored.add((blank, RDFS.label, Literal("part")))
    with api.open_store(tmp_path / "store", kernel) as store:
        seed_accepted(store, "blank", stored)
        codec = TermCodec()
        source = view_graph(store, rdflib.Graph(), codec, kernel.tbox)
        stored_blank = next(source.objects(EX.holder, EX.part))
        delta = rdflib.Graph()
        delta.add((EX.holder, EX.part, stored_blank))
        delta.add((EX.holder, RDFS.label, Literal("holder")))
        novel = novel_triples(delta, view_graph(store, delta, codec, kernel.tbox))
    assert isinstance(stored_blank, BNode)
    assert set(novel) == set(delta)


def test_should_leave_out_only_the_ground_triples_an_accepted_record_already_holds(
    stub_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    kernel = stub_kernels["khop1"]
    stored = rdflib.Graph()
    stored.add((EX.holder, RDFS.label, Literal("holder")))
    with api.open_store(tmp_path / "store", kernel) as store:
        seed_accepted(store, "ground", stored)
        delta = rdflib.Graph()
        delta.add((EX.holder, RDFS.label, Literal("holder")))
        delta.add((EX.holder, RDFS.label, Literal("holder", lang="en")))
        delta.add((EX.holder, RDFS.comment, Literal("holder")))
        delta.add((EX.holder, RDFS.label, Literal("holder", datatype=XSD.string)))
        novel = novel_triples(delta, view_graph(store, delta, TermCodec(), kernel.tbox))
    assert set(novel) == {
        (EX.holder, RDFS.label, Literal("holder", lang="en")),
        (EX.holder, RDFS.comment, Literal("holder")),
        (EX.holder, RDFS.label, Literal("holder", datatype=XSD.string)),
    }


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_count_the_candidate_triples_as_new_when_the_scope_accepts_them_tentatively(
    stub_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = stub_kernels[scope]
    candidate = rdflib.Graph()
    candidate.add((EX.fresh, RDF.type, OM.Agent))
    candidate.add((EX.fresh, RDFS.label, Literal("fresh")))
    with api.open_store(tmp_path / "store", kernel) as store:
        pending = append_pending(store, "candidate", candidate)
        extracted = kernel.extract(store, candidate, (pending,))
    assert EX.fresh in extracted.affected
    assert extracted.scope.nodes >= 1
    assert set(candidate) <= set(extracted.scope.graph)


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_flag_a_stored_defect_on_the_agent_when_a_user_unit_restates_the_agent_triples(
    stub_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = stub_kernels[scope]
    with api.open_store(tmp_path / "store", kernel) as store:
        earlier_user_units(kernel, store)
        seed_accepted(store, "agent-defect", agent_defect())
        extracted = kernel.extract(store, user_unit_delta(kernel, "the next turn"))
        result = kernel.validate_shapes(extracted)
    assert AGENT in extracted.affected
    assert AGENT in flagged_focus_nodes(result.report)


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_flag_a_stored_defect_on_a_subject_when_every_delta_triple_is_already_accepted(
    stub_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = stub_kernels[scope]
    with api.open_store(tmp_path / "store", kernel) as store:
        earlier_user_units(kernel, store)
        seed_accepted(store, "agent-defect", agent_defect())
        restated = rdflib.Graph()
        restated.add((AGENT, RDF.type, OM.Agent))
        extracted = kernel.extract(store, restated)
        result = kernel.validate_shapes(extracted)
    assert AGENT in extracted.affected
    assert AGENT in flagged_focus_nodes(result.report)
