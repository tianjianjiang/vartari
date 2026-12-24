import pytest
import rdflib
from rdflib import OWL, RDF, Literal

from tests.kernel.support import EX, turtle_graph
from vartari.kernel.classifier import sub_class_expression, super_class_expression

RESTRICTION = "a owl:Restriction ; owl:onProperty om:ofUnit"
UNION_WITH_THING = "[ a owl:Class ; owl:unionOf ( ex:A owl:Thing ) ]"
SUB_CLASS_EXPRESSIONS = [
    ("[ a owl:Class ; owl:intersectionOf ( ex:A ex:B ) ]", True),
    ("[ a owl:Class ; owl:intersectionOf ( ex:A owl:Thing ) ]", False),
    ("[ a owl:Class ; owl:unionOf ( ex:A ex:B ) ]", True),
    (UNION_WITH_THING, False),
    ("[ a owl:Class ; owl:intersectionOf ( ex:A ) ; owl:unionOf ( owl:Thing ) ]", True),
    ("[ a owl:Class ; owl:unionOf ( owl:Thing ) ; owl:oneOf ( ex:a ) ]", False),
    ("[ a owl:Class ; owl:oneOf ( ex:a ex:b ) ]", True),
    (f"[ {RESTRICTION} ; owl:hasValue ex:u ]", True),
    (f"[ {RESTRICTION} ; owl:oneOf ( ex:a ) ; owl:someValuesFrom {UNION_WITH_THING} ]", True),
    (f"[ {RESTRICTION} ; owl:someValuesFrom owl:Thing ]", True),
    (f"[ {RESTRICTION} ; owl:someValuesFrom ex:A ]", True),
    (f"[ {RESTRICTION} ; owl:someValuesFrom {UNION_WITH_THING} ]", False),
    (f"[ {RESTRICTION} ; owl:someValuesFrom [ {RESTRICTION} ; owl:hasValue ex:u ] ]", True),
    (f"[ {RESTRICTION} ; owl:allValuesFrom ex:A ]", False),
    ("[ a owl:Class ]", False),
]
SUPER_CLASS_EXPRESSIONS = [
    ("[ a owl:Class ; owl:intersectionOf ( ex:A ex:B ) ]", True),
    ("[ a owl:Class ; owl:intersectionOf ( ex:A [ a owl:Class ; owl:unionOf ( ex:A ex:B ) ] ) ]", False),
    ("[ a owl:Class ; owl:intersectionOf ( ex:A ) ; owl:complementOf owl:Thing ]", True),
    ("[ a owl:Class ; owl:complementOf ex:A ]", True),
    ("[ a owl:Class ; owl:complementOf owl:Thing ]", False),
    ("[ a owl:Class ; owl:complementOf [ a owl:Class ; owl:unionOf ( ex:A ex:B ) ] ]", True),
    ("[ a owl:Class ; owl:complementOf ex:A ; owl:unionOf ( ex:A ex:B ) ]", True),
    ("[ a owl:Class ; owl:unionOf ( ex:A ex:B ) ]", False),
    ("[ a owl:Class ; owl:oneOf ( ex:a ex:b ) ]", False),
    (f"[ {RESTRICTION} ; owl:unionOf ( ex:A ) ; owl:hasValue ex:u ]", False),
    (f"[ {RESTRICTION} ; owl:someValuesFrom ex:A ]", False),
    (f"[ {RESTRICTION} ; owl:minCardinality 1 ]", False),
    (f"[ {RESTRICTION} ; owl:minQualifiedCardinality 1 ]", False),
    (f"[ {RESTRICTION} ; owl:cardinality 1 ]", False),
    (f"[ {RESTRICTION} ; owl:qualifiedCardinality 1 ]", False),
    (f"[ {RESTRICTION} ; owl:hasSelf true ]", False),
    (f"[ {RESTRICTION} ; owl:someValuesFrom ex:A ; owl:allValuesFrom ex:A ]", False),
    (f"[ {RESTRICTION} ; owl:allValuesFrom ex:A ]", True),
    (f"[ {RESTRICTION} ; owl:allValuesFrom owl:Thing ]", True),
    (f"[ {RESTRICTION} ; owl:allValuesFrom [ a owl:Class ; owl:complementOf ex:A ] ]", True),
    (f"[ {RESTRICTION} ; owl:allValuesFrom [ a owl:Class ; owl:unionOf ( ex:A ex:B ) ] ]", False),
    (f"[ {RESTRICTION} ; owl:allValuesFrom [ a owl:Class ; owl:unionOf ( ex:A ) ] ; owl:hasValue ex:u ]", False),
    (f"[ {RESTRICTION} ; owl:hasValue ex:u ]", True),
    (f"[ {RESTRICTION} ; owl:hasValue ex:u ; owl:maxCardinality 2 ]", True),
    (f"[ {RESTRICTION} ; owl:maxCardinality 0 ]", True),
    (f"[ {RESTRICTION} ; owl:maxCardinality 1 ]", True),
    (f"[ {RESTRICTION} ; owl:maxCardinality 2 ]", False),
    (f"[ {RESTRICTION} ; owl:maxQualifiedCardinality 1 ; owl:onClass ex:A ]", True),
    (f"[ {RESTRICTION} ; owl:maxQualifiedCardinality 3 ; owl:onClass ex:A ]", False),
    (f"[ {RESTRICTION} ]", False),
]


def typed_expression(text: str) -> tuple[rdflib.Graph, rdflib.term.Node]:
    graph = turtle_graph(f"ex:x a {text} .")
    return graph, graph.value(EX.x, RDF.type)


@pytest.mark.parametrize(
    "check", [sub_class_expression, super_class_expression], ids=["sub_class_expression", "super_class_expression"]
)
def test_should_accept_a_named_class_except_owl_thing_and_refuse_a_literal(check) -> None:
    graph = rdflib.Graph()
    assert check(graph, EX.A) is True
    assert check(graph, OWL.Thing) is False
    assert check(graph, Literal("A")) is False


@pytest.mark.parametrize(("text", "expected"), SUB_CLASS_EXPRESSIONS)
def test_should_decide_an_rl_sub_class_expression_when_the_expression_is_given(text: str, expected: bool) -> None:
    graph, node = typed_expression(text)
    assert sub_class_expression(graph, node) is expected


@pytest.mark.parametrize(("text", "expected"), SUPER_CLASS_EXPRESSIONS)
def test_should_decide_an_rl_super_class_expression_when_the_expression_is_given(text: str, expected: bool) -> None:
    graph, node = typed_expression(text)
    assert super_class_expression(graph, node) is expected
