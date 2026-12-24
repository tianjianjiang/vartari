import os
import subprocess
import sys

import pytest
import rdflib
from rdflib import RDF, BNode, Literal, Variable
from rdflib.namespace import SH
from rdflib.paths import AlternativePath, InvPath, MulPath, NegatedPath, SequencePath

from tests.kernel.support import EX
from vartari.kernel.read_paths import (
    ANY_OUTGOING_STEP,
    SUBCLASS_CLOSURE_STEP,
    TYPE_STEP,
    ReadPathIndex,
    Step,
    closure_back,
    shacl_path_alternatives,
    shape_read_paths,
    sparql_path_alternatives,
    sparql_read_paths,
)

SHAPES_PREFIXES = (
    "@prefix sh: <http://www.w3.org/ns/shacl#> .\n"
    "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
    "@prefix ex: <https://w3id.org/vartari/example#> .\n"
)
P, Q, R = Step(EX.p), Step(EX.q), Step(EX.r)
PRINT_THE_PATHS_OF_THE_SHAPES = """
import rdflib
from vartari.kernel.read_paths import derive_read_paths
from vartari.ontology import ONTOLOGY_DIR
for path in sorted(map(repr, derive_read_paths(rdflib.Graph().parse(ONTOLOGY_DIR / "shapes.ttl", format="turtle")))):
    print(path)
"""
SHACL_PATHS = [
    ("ex:p", [(P,)]),
    ("[ sh:inversePath ex:p ]", [(P.inverted(),)]),
    ("[ sh:inversePath ( ex:p ex:q ) ]", [(Q.inverted(), P.inverted())]),
    ("[ sh:inversePath ex:p ; sh:zeroOrMorePath ex:q ]", [(P.inverted(),)]),
    ("[ sh:zeroOrMorePath ex:p ]", [(Step(EX.p, closure=True),)]),
    ("[ sh:oneOrMorePath [ sh:inversePath ex:p ] ]", [(Step(EX.p, inverse=True, closure=True),)]),
    (
        "[ sh:zeroOrOnePath [ sh:alternativePath ( ex:p ex:q ) ] ]",
        [(Step(EX.p, closure=True),), (Step(EX.q, closure=True),)],
    ),
    ("[ sh:zeroOrMorePath ex:p ; sh:alternativePath ( ex:q ) ]", [(Step(EX.p, closure=True),)]),
    ("[ sh:alternativePath ( ex:p ex:q ) ]", [(P,), (Q,)]),
    ("[ sh:alternativePath ( ex:p ( ex:q ex:r ) ) ]", [(P,), (Q, R)]),
    ("( ex:p ex:q )", [(P, Q)]),
    ("( [ sh:alternativePath ( ex:p ex:q ) ] ex:r )", [(P, R), (Q, R)]),
]


def shapes_graph(text: str) -> rdflib.Graph:
    return rdflib.Graph().parse(data=SHAPES_PREFIXES + text, format="turtle")


def path_node(text: str) -> tuple[rdflib.Graph, rdflib.term.Node]:
    shapes = shapes_graph(f"ex:S sh:path {text} .")
    return shapes, shapes.value(EX.S, SH.path)


@pytest.mark.parametrize(("text", "expected"), SHACL_PATHS)
def test_should_expand_a_shacl_path_into_its_read_path_alternatives(text: str, expected: list) -> None:
    shapes, node = path_node(text)
    assert sorted(shacl_path_alternatives(shapes, node), key=repr) == sorted(expected, key=repr)


@pytest.mark.parametrize("text", ["[ sh:zeroOrMorePath ( ex:p ex:q ) ]", "[ sh:hasValue ex:p ]"])
def test_should_refuse_a_shacl_path_the_read_path_analysis_does_not_support(text: str) -> None:
    shapes, node = path_node(text)
    with pytest.raises(ValueError):
        shacl_path_alternatives(shapes, node)


@pytest.mark.parametrize(
    ("predicate", "expected"),
    [
        (EX.p, [(P,)]),
        (Variable("p"), [(ANY_OUTGOING_STEP,)]),
        (NegatedPath(EX.p), [(ANY_OUTGOING_STEP,)]),
        (InvPath(SequencePath(EX.p, EX.q)), [(Q.inverted(), P.inverted())]),
        (SequencePath(EX.p, AlternativePath(EX.q, EX.r)), [(P, Q), (P, R)]),
        (AlternativePath(EX.p, InvPath(EX.q)), [(P,), (Q.inverted(),)]),
        (MulPath(EX.p, "*"), [(Step(EX.p, closure=True),)]),
        (MulPath(AlternativePath(EX.p, EX.q), "+"), [(Step(EX.p, closure=True),), (Step(EX.q, closure=True),)]),
    ],
)
def test_should_expand_a_sparql_predicate_into_its_read_path_alternatives(predicate: object, expected: list) -> None:
    assert sparql_path_alternatives(predicate) == expected


@pytest.mark.parametrize("predicate", [Literal("p"), MulPath(SequencePath(EX.p, EX.q), "*")])
def test_should_refuse_a_sparql_predicate_the_read_path_analysis_does_not_support(predicate: object) -> None:
    with pytest.raises(ValueError):
        sparql_path_alternatives(predicate)


@pytest.mark.parametrize(
    "select",
    [
        "SELECT $this WHERE { <urn:x:a> <urn:x:p> <urn:x:b> }",
        "SELECT $this WHERE { ?a <urn:x:p> ?b }",
    ],
)
def test_should_refuse_a_sparql_select_whose_patterns_do_not_reach_this(select: str) -> None:
    with pytest.raises(ValueError):
        sparql_read_paths(select, "")


def test_should_follow_every_route_to_a_variable_when_the_branches_of_a_union_bind_it_differently() -> None:
    select = "SELECT $this WHERE { { $this ex:p ?x } UNION { ?x ex:q $this . ?x ex:r ?z } }"
    found = sparql_read_paths(select, f"PREFIX ex: <{EX}>\n")
    assert found == {(P,), (Q.inverted(),), (Q.inverted(), R)}


def test_should_extend_every_route_to_a_variable_when_two_patterns_bind_it() -> None:
    select = "SELECT $this WHERE { $this ex:p ?x . $this ex:q ?y . ?y ex:r ?x . ?x ex:s ?z }"
    found = sparql_read_paths(select, f"PREFIX ex: <{EX}>\n")
    s = Step(EX.s)
    assert found == {(P,), (P, s), (Q,), (Q, R), (Q, R, s)}


def test_should_derive_the_same_read_paths_from_the_shapes_when_the_hash_seed_differs() -> None:
    printed = {
        subprocess.run(
            [sys.executable, "-c", PRINT_THE_PATHS_OF_THE_SHAPES],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("0", "1", "2", "3")
    }
    assert len(printed) == 1
    assert printed != {""}


def test_should_collect_every_read_path_of_a_shape_with_its_nested_shapes() -> None:
    shapes = shapes_graph(
        "ex:S a sh:NodeShape ; sh:targetClass ex:C ; sh:disjoint ex:d ;\n"
        '  sh:sparql [ sh:select "SELECT $this WHERE { $this <https://w3id.org/vartari/example#s> ?v }" ] ;\n'
        "  sh:property [ sh:path ( ex:p ex:q ) ; sh:class ex:K ; sh:closed true ; sh:node [ sh:path ex:r ] ] ."
    )
    pq = (P, Q)
    assert shape_read_paths(shapes, EX.S, (), "") == {
        (Step(EX.d),),
        (Step(EX.s),),
        (P,),
        pq,
        pq + (TYPE_STEP,),
        pq + (TYPE_STEP, SUBCLASS_CLOSURE_STEP),
        pq + (ANY_OUTGOING_STEP,),
        pq + (R,),
    }


def test_should_read_the_class_of_every_value_prefix_and_ignore_a_closed_flag_that_is_not_boolean_true() -> None:
    shapes = shapes_graph(
        'ex:S sh:path [ sh:alternativePath ( ex:p ex:q ) ] ; sh:class ex:K ; sh:closed "true" ; sh:lessThan ex:r .'
        "\nex:T sh:class ex:K ; sh:closed false ."
    )
    assert shape_read_paths(shapes, EX.S, (R,), "") == {
        (R, P),
        (R, Q),
        (R, R),
        (R, P, TYPE_STEP),
        (R, P, TYPE_STEP, SUBCLASS_CLOSURE_STEP),
        (R, Q, TYPE_STEP),
        (R, Q, TYPE_STEP, SUBCLASS_CLOSURE_STEP),
    }
    assert shape_read_paths(shapes, EX.T, (), "") == {(TYPE_STEP,), (TYPE_STEP, SUBCLASS_CLOSURE_STEP)}


def test_should_refuse_a_shape_nested_deeper_than_the_depth_bound() -> None:
    shapes = shapes_graph("ex:S sh:node ex:S .")
    with pytest.raises(ValueError, match="deeper than"):
        shape_read_paths(shapes, EX.S, (), "")


def chain_graph() -> rdflib.Graph:
    graph = rdflib.Graph()
    graph.add((EX.x, EX.p, EX.a))
    graph.add((EX.a, EX.p, EX.b))
    graph.add((EX.b, EX.p, EX.x))
    graph.add((EX.y, EX.p, EX.z))
    return graph


def test_should_walk_a_closure_step_back_to_every_node_that_reaches_the_start() -> None:
    graph = chain_graph()
    closure = Step(EX.p, closure=True)
    assert closure_back(graph, {EX.a}, closure) == {EX.a, EX.b, EX.x}
    assert closure_back(graph, {EX.z}, closure) == {EX.z, EX.y}
    assert closure_back(graph, {EX.y}, closure.inverted()) == {EX.y, EX.z}
    assert closure_back(graph, {EX.y}, closure) == {EX.y}
    assert closure_back(graph, set(), closure) == set()


def test_should_find_the_affected_nodes_through_closure_steps_and_skip_literal_ends() -> None:
    graph = chain_graph()
    graph.add((EX.y, EX.q, EX.v))
    blank = BNode()
    index = ReadPathIndex(
        [(Step(EX.p, closure=True),), (Step(EX.p, closure=True), Step(EX.q)), (Step(EX.r, inverse=True),)]
    )
    assert index.affected_nodes([(EX.z, EX.p, EX.w)], graph) == {EX.z, EX.y}
    assert index.affected_nodes([(EX.a, EX.q, EX.v)], graph) == {EX.a, EX.b, EX.x}
    assert index.affected_nodes([(EX.a, EX.r, Literal("v"))], graph) == {EX.a}
    assert index.affected_nodes([(blank, EX.r, Literal("v"))], graph) == {blank}
    assert index.affected_nodes([(Literal("s"), RDF.type, EX.C)], graph) == set()
