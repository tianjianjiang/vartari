from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF
from rdflib.term import Node

from tests.kernel.injections import OM, Injection, injections
from tests.kernel.support import append_pending, open_kernel_store, seed_accepted
from vartari.kernel.gate import SCOPE_NAMES, Kernel
from vartari.kernel.index_view import TermCodec, delta_graph
from vartari.kernel.scopes import CheckScope, ClosureIndexScope, KhopScope, ReadPathScope

INJECTIONS = injections()


def linked(graph: rdflib.Graph, start: Node, goal: Node) -> bool:
    seen = {start}
    frontier = [start]
    while frontier:
        node = frontier.pop()
        if node == goal:
            return True
        for other in [*graph.objects(node, OWL.sameAs), *graph.subjects(OWL.sameAs, node)]:
            if other not in seen:
                seen.add(other)
                frontier.append(other)
    return False


def extracted(kernel: Kernel, root: Path, case: Injection) -> tuple[rdflib.Graph, rdflib.Graph]:
    with open_kernel_store(root, kernel) as store:
        seed_accepted(store, f"{case.name}-chain", case.store)
        pending = append_pending(store, f"{case.name}-delta", case.delta)
        entry = store.record_entry(pending)
        assert entry is not None and entry.content_sha256 is not None
        codec = TermCodec()
        delta = delta_graph(store.content(entry.content_sha256) or b"", codec)
        result = kernel.extract(store, delta, (pending,), codec)
        return delta, result.scope.dl_graph()


def test_should_implement_the_check_scope_protocol_for_every_candidate(stub_kernels: dict[str, Kernel]) -> None:
    scopes: list[CheckScope] = [kernel._scope for kernel in stub_kernels.values()]
    assert [scope.name for scope in scopes] == list(SCOPE_NAMES)
    assert isinstance(stub_kernels["khop1"]._scope, KhopScope)
    assert isinstance(stub_kernels["read_path"]._scope, ReadPathScope)
    assert isinstance(stub_kernels["closure_index"]._scope, ClosureIndexScope)


@pytest.mark.parametrize("case", INJECTIONS, ids=[case.name for case in INJECTIONS])
def test_should_carry_the_clash_facts_into_the_closure_scope_for_every_family_and_hop_count(
    stub_kernels: dict[str, Kernel], tmp_path: Path, case: Injection
) -> None:
    delta, scope = extracted(stub_kernels["closure_index"], tmp_path / "store", case)
    for triple in delta:
        assert triple in scope
    if case.family in ("disjoint", "control"):
        assert (case.far_node, RDF.type, OM.Erasure if case.inconsistent else OM.Retraction) in scope
        assert linked(scope, case.delta_node, case.far_node)
    elif case.family == "functional":
        assert any(scope.triples((case.far_node, OM.startOffset, None)))
        assert linked(scope, case.delta_node, case.far_node)
    else:
        assert (case.far_node, RDF.type, OM.Erasure) in scope
        assert (case.delta_node, OM.hasEarlierVersion, case.far_node) in scope


@pytest.mark.parametrize("case", [case for case in INJECTIONS if case.hops > 1], ids=lambda case: case.name)
def test_should_miss_the_far_clash_fact_in_the_one_hop_scope_when_the_chain_is_longer(
    stub_kernels: dict[str, Kernel], tmp_path: Path, case: Injection
) -> None:
    _, scope = extracted(stub_kernels["khop1"], tmp_path / "store", case)
    assert not any(scope.triples((case.far_node, None, None)))


def test_should_union_the_read_path_scope_into_the_khop_scope(stub_kernels: dict[str, Kernel], tmp_path: Path) -> None:
    case = INJECTIONS[0]
    _, khop = extracted(stub_kernels["khop1"], tmp_path / "khop", case)
    _, read_path = extracted(stub_kernels["read_path"], tmp_path / "read", case)
    assert set(read_path) <= set(khop)


def test_should_carry_the_one_hop_clash_fact_that_only_the_khop_walk_reaches(
    stub_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    case = next(case for case in INJECTIONS if case.name == "functional_1")
    _, khop = extracted(stub_kernels["khop1"], tmp_path / "khop", case)
    _, read_path = extracted(stub_kernels["read_path"], tmp_path / "read", case)
    assert any(khop.triples((case.far_node, OM.startOffset, None)))
    assert not any(read_path.triples((case.far_node, OM.startOffset, None)))
