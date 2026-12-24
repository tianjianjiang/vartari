import pytest
import rdflib

from tests.kernel.support import EXPECTED_DL_CONTROLS, DlControl, dl_controls, turtle_graph
from vartari.kernel.classifier import (
    EQUALITY_GUARD,
    OUTSIDE_RL,
    PUNNING_BY_DELTA,
    RL_NOT_LOCAL,
    SCHEMA_CHANGE,
    WORK_BOUND,
    classify_delta,
    work_bound_reasons,
)
from vartari.kernel.tbox import TboxFacts, UnsupportedTboxError, load_tbox_facts, tbox_facts
from vartari.ontology import ONTOLOGY_DIR
from vartari.store.closure import ClosureChange

POSITIVE = {
    SCHEMA_CHANGE: [
        "ex:a rdfs:subClassOf ex:b .",
        "ex:p a owl:ObjectProperty .",
        "ex:p a owl:TransitiveProperty .",
        "ex:p rdfs:domain ex:b .",
        "<urn:x:o> a owl:Ontology .",
        "om:Quote owl:complementOf om:Assumption .",
        "om:Retraction owl:unionOf ( om:Quote om:Assumption ) .",
        "ex:C owl:intersectionOf ( om:Quote om:Assumption ) .",
        "ex:C owl:oneOf ( ex:a ex:b ) .",
        "om:Quote owl:onProperty om:ofUnit .",
        "ex:D owl:datatypeComplementOf xsd:string .",
        "ex:D owl:onDatatype xsd:integer .",
        "ex:D owl:withRestrictions ( [ xsd:minInclusive 1 ] ) .",
    ],
    OUTSIDE_RL: [
        "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:someValuesFrom om:DiscourseUnit ] .",
        "ex:x a [ a owl:Class ; owl:unionOf ( om:Quote om:Assumption ) ] .",
        "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:minCardinality 1 ] .",
        "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:maxCardinality 2 ] .",
        "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:cardinality 1 ] .",
        "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:hasSelf true ] .",
        "ex:x a [ a owl:Class ; owl:oneOf ( ex:a ex:b ) ] .",
    ],
    RL_NOT_LOCAL: [
        "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:hasValue ex:u ] .",
        "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:maxCardinality 1 ] .",
        (
            "ex:x a [ a owl:Restriction ; owl:onProperty om:hasEarlierVersion ; owl:allValuesFrom "
            "[ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:allValuesFrom om:DiscourseUnit ] ] ."
        ),
    ],
    EQUALITY_GUARD: [
        'ex:x owl:sameAs "literal" .',
        "ex:x owl:sameAs [ om:quoteRole om:contentQuote ] .",
        "ex:x owl:sameAs om:Quote .",
        "ex:x owl:differentFrom om:ofUnit .",
        (
            "[] a owl:NegativePropertyAssertion ; owl:sourceIndividual [ om:quoteRole om:contentQuote ] ; "
            "owl:assertionProperty om:ofUnit ; owl:targetIndividual ex:y ."
        ),
        "[] a owl:AllDifferent ; owl:distinctMembers ( ex:x om:Quote ) .",
    ],
    PUNNING_BY_DELTA: [
        "om:Quote om:quoteRole om:contentQuote .",
        "ex:x om:ofUnit om:DiscourseUnit .",
        "ex:situation a om:RelationshipSituation ; om:relationshipType om:ofUnit .",
    ],
}
NEGATIVE = {
    SCHEMA_CHANGE: "ex:x a om:Quote , [ a owl:Class ; owl:complementOf om:Assumption ] .",
    OUTSIDE_RL: "ex:x a [ a owl:Restriction ; owl:onProperty om:hasEarlierVersion ; owl:allValuesFrom om:Retraction ] .",
    RL_NOT_LOCAL: "ex:x a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:maxCardinality 0 ] .",
    EQUALITY_GUARD: "ex:x owl:sameAs ex:y . ex:x owl:differentFrom ex:z .",
    PUNNING_BY_DELTA: "ex:x a om:Quote ; om:ofUnit ex:u . ex:r a owl:Restriction ; owl:onProperty om:ofUnit .",
}


@pytest.fixture(scope="module")
def facts() -> TboxFacts:
    return load_tbox_facts(ONTOLOGY_DIR / "memory.ttl")


@pytest.mark.parametrize(("reason", "text"), [(reason, text) for reason, texts in POSITIVE.items() for text in texts])
def test_should_route_a_delta_to_pending_with_the_reason_when_it_fires(
    facts: TboxFacts, reason: str, text: str
) -> None:
    assert reason in classify_delta(turtle_graph(text), facts)


@pytest.mark.parametrize(("reason", "text"), list(NEGATIVE.items()))
def test_should_not_fire_a_reason_when_its_negative_control_is_classified(
    facts: TboxFacts, reason: str, text: str
) -> None:
    assert reason not in classify_delta(turtle_graph(text), facts)


def test_should_accept_the_relationship_type_pattern_of_decision_48_when_the_type_is_known(facts: TboxFacts) -> None:
    delta = turtle_graph("ex:situation a om:RelationshipSituation ; om:relationshipType om:ofUnit .")
    source = rdflib.Graph()
    source += delta
    source += turtle_graph("om:ofUnit a om:RelationshipType .")
    assert PUNNING_BY_DELTA not in classify_delta(delta, facts, source)


def test_should_leave_a_function_class_stated_as_a_dialogue_act_to_shacl_instead_of_deferring_it(
    facts: TboxFacts,
) -> None:
    assert PUNNING_BY_DELTA not in classify_delta(turtle_graph("ex:a om:dialogueAct om:Instruct ."), facts)
    typed = turtle_graph("ex:a om:dialogueAct om:Instruct . om:Instruct a om:Inform .")
    assert PUNNING_BY_DELTA in classify_delta(typed, facts)


def test_should_list_every_dl_control_when_the_fixture_script_runs() -> None:
    assert len(dl_controls()) == EXPECTED_DL_CONTROLS


@pytest.mark.parametrize("control", dl_controls(), ids=lambda control: control.name)
def test_should_classify_every_dl_control_as_checked(facts: TboxFacts, control: DlControl) -> None:
    graph = rdflib.Graph().parse(data=control.turtle, format="turtle")
    assert classify_delta(graph, facts) == ()


def test_should_route_to_pending_when_the_tentative_maintenance_exceeds_the_work_bound() -> None:
    assert work_bound_reasons(ClosureChange(rows_touched=11), 10) == (WORK_BOUND,)
    assert work_bound_reasons(ClosureChange(rows_touched=10), 10) == ()
    assert work_bound_reasons(ClosureChange(rows_touched=10**9), None) == ()


@pytest.mark.parametrize(
    "axiom",
    [
        "om:hasEarlierVersion a owl:FunctionalProperty .",
        "om:ofUnit a owl:InverseFunctionalProperty .",
        "om:Quote owl:hasKey ( om:ofUnit ) .",
        "om:ofUnit owl:propertyChainAxiom ( om:quoteRole om:ofUnit ) .",
    ],
)
def test_should_refuse_to_start_when_the_tbox_holds_a_construct_the_closure_index_cannot_maintain(axiom: str) -> None:
    graph = rdflib.Graph().parse(ONTOLOGY_DIR / "memory.ttl", format="turtle")
    graph += turtle_graph(axiom)
    with pytest.raises(UnsupportedTboxError):
        tbox_facts(graph)


def test_should_read_the_closure_schema_from_the_tbox(facts: TboxFacts) -> None:
    om = "https://w3id.org/vartari/ontology#"
    assert facts.closure_schema.transitive == (
        (f"<{om}hasEarlierVersion>", frozenset({f"<{om}hasEarlierVersion>", f"<{om}previousVersion>"})),
    )
    assert len(facts.closure_schema.functional) == 11
    assert f"<{om}ofUnit>" in facts.closure_schema.functional
