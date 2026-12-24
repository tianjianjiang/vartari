from collections.abc import Callable
from pathlib import Path

import pytest
import rdflib
from rdflib import BNode, Literal, URIRef
from rdflib.namespace import PROV, RDF, RDFS, XSD

from tests.acceptance.support import (
    DERIVATION_TERM,
    DISAGREEMENT,
    FIXTURE,
    INFORM,
    INSTRUCT,
    MODEL_NAME,
    OM,
    PREFIXES,
    PROMPT_VERSION,
    Term,
    annotation_answers,
    batch,
    channel_rejections,
    derivation_rejections,
    dialogue_act,
    function_class,
    function_query,
    naming_rejections,
    new_iri,
    ontology_with_shapes,
    ontology_without,
    ontology_without_axiom,
    propose,
    query_rows,
    reason_texts,
    record_reasons,
    task_status,
    typing,
    written_graph,
)
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store, local_now

SESSION = "s-1"
WORDS = {
    INSTRUCT: "fix the plan, then check it again",
    INFORM: "the objective is to use the ontology all the time",
    DISAGREEMENT: "no, that reading is wrong",
}
MODEL_WORDS = "proposed reading: link the assertion to a quote of the unit"
MODEL_CHANNEL = str(OM.modelChannel)
ANNOTATES_TERM: Term = (OM.annotates, "annotates")
DISAGREEMENT_AXIOM = (OM.Disagreement, RDFS.subClassOf, OM.Inform)
ANNOTATED_UNITS = f"{PREFIXES}SELECT ?annotation WHERE {{ ?annotation om:annotates ?unit . }}"
QUOTE_OR_FIDELITY = (
    f"{PREFIXES}ASK {{ {{ ?quote a om:Quote }} UNION {{ ?record om:hasQuote ?quote }} "
    "UNION { ?assumption om:assumptionKind om:interpretationFidelity } UNION { ?extraction om:expresses ?assertion } }"
)
QUOTE_REQUIRED_SHAPE = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix fixture: <https://example.org/fixture#> .
fixture:QuoteRequiredShape a sh:NodeShape ;
    sh:targetClass om:DiscourseAnnotation ;
    sh:property [ sh:path om:hasQuote ; sh:minCount 1 ] .
"""
ANNOTATION_KIND_VALUE = "annotation"
Builder = Callable[..., rdflib.Graph]


def user_unit(kernel: Kernel, store: Store, repository: Path, words: str) -> str:
    [unit] = api.propose_text(kernel, store, words, "user", repository, SESSION).records
    return unit


def model_unit(kernel: Kernel, store: Store, repository: Path) -> str:
    [unit] = api.propose_text(kernel, store, MODEL_WORDS, "model", repository, SESSION).records
    return unit


def class_valued_dialogue_act(annotation: str, unit: str, function: URIRef, channel: URIRef) -> rdflib.Graph:
    graph = dialogue_act(annotation, unit, function, channel=channel)
    node = URIRef(annotation)
    for act in list(graph.objects(node, OM.dialogueAct)):
        graph.remove((node, OM.dialogueAct, act))
        graph.remove((act, None, None))
    graph.add((node, OM.dialogueAct, function))
    return graph


def typed_act_dialogue_act(annotation: str, unit: str, function: URIRef, channel: URIRef) -> rdflib.Graph:
    return dialogue_act(annotation, unit, function, channel=channel)


def annotation_outcome(
    kernel: Kernel,
    root: Path,
    repository: Path,
    from_model: bool = False,
    function: URIRef | None = None,
    channel: URIRef = OM.modelChannel,
    build: Builder = typed_act_dialogue_act,
) -> dict:
    with api.open_store(root, kernel) as store:
        if from_model:
            unit = model_unit(kernel, store, repository)
        else:
            unit = user_unit(kernel, store, repository, WORDS[INSTRUCT])
        act = function if function is not None else function_class(kernel.tbox, INSTRUCT)
        annotation = new_iri()
        result = propose(kernel, store, build(annotation, unit, act, channel))
        state = store.state(annotation).state
        rows = query_rows(kernel, store, ANNOTATED_UNITS)
        written = written_graph(store)
        kinds = [entry.kind for entry in store.entries() if entry.record_iri == annotation]
    return {
        "unit": unit,
        "function": act,
        "annotation": annotation,
        "result": result,
        "payload": result.to_json(),
        "state": state,
        "rows": rows,
        "written": written,
        "kinds": kinds,
    }


def assert_accepted(outcome: dict) -> None:
    assert outcome["result"].verdict is Verdict.ACCEPTED, outcome["payload"]
    assert outcome["annotation"] in outcome["result"].records
    assert outcome["state"] is RecordState.ACCEPTED


def assert_rejected(outcome: dict) -> None:
    assert outcome["payload"]["verdict"] == str(Verdict.REJECTED), outcome["payload"]
    assert outcome["annotation"] in outcome["payload"]["rejected"]
    assert outcome["state"] is RecordState.REJECTED


def test_should_accept_a_model_generated_dialogue_act_of_a_user_unit_without_quote_or_fidelity_assumption(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    outcome = annotation_outcome(kernel, tmp_path / "store", repository)
    assert_accepted(outcome)
    written = outcome["written"]
    assert (URIRef(outcome["annotation"]), OM.annotates, URIRef(outcome["unit"])) in written
    assert not written.query(QUOTE_OR_FIDELITY).askAnswer
    rows = outcome["rows"]
    assert isinstance(rows, list), rows
    assert annotation_answers(rows) == {
        outcome["annotation"]: (outcome["unit"], str(outcome["function"]), MODEL_CHANNEL)
    }
    assert len(rows) == 1


def test_should_reject_a_dialogue_act_annotation_stating_the_user_channel(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    outcome = annotation_outcome(kernel, tmp_path / "store", repository, channel=OM.userChannel)
    assert_rejected(outcome)
    assert channel_rejections(outcome["payload"], outcome["annotation"]), outcome["payload"]


def test_should_record_an_accepted_dialogue_act_annotation_in_a_chain_entry_of_the_annotation_kind(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    outcome = annotation_outcome(kernel, tmp_path / "store", repository)
    assert_accepted(outcome)
    assert getattr(EventKind, "ANNOTATION", None) is not None, sorted(kind.name for kind in EventKind)
    assert EventKind.ANNOTATION.value == ANNOTATION_KIND_VALUE
    assert EventKind.ANNOTATION in outcome["kinds"], outcome["kinds"]


@pytest.mark.parametrize(
    ("build", "function"),
    [
        pytest.param(typed_act_dialogue_act, FIXTURE.Approval, id="act-typed-by-a-class-outside-the-function-classes"),
        pytest.param(class_valued_dialogue_act, OM.Instruct, id="function-class-itself-instead-of-an-act-it-types"),
    ],
)
def test_should_reject_by_shacl_a_dialogue_act_that_no_iso_24617_2_communicative_function_class_types(
    tmp_path: Path, repository: Path, kernel: Kernel, build: Builder, function: URIRef
) -> None:
    typed = annotation_outcome(kernel, tmp_path / "typed", repository)
    outcome = annotation_outcome(kernel, tmp_path / "store", repository, function=function, build=build)
    assert_accepted(typed)
    assert_rejected(outcome)
    assert naming_rejections(outcome["payload"], outcome["annotation"], "dialogueAct"), outcome["payload"]


def quote_free_annotation(annotation: str) -> rdflib.Graph:
    graph = rdflib.Graph()
    node = URIRef(annotation)
    call = BNode()
    graph.add((node, RDF.type, OM.Annotation))
    graph.add((node, OM.channel, OM.modelChannel))
    graph.add((node, OM.contentAddress, api.sha256_address(MODEL_WORDS)))
    graph.add((node, OM.ingestionTime, Literal(local_now(), datatype=XSD.dateTime)))
    graph.add((node, PROV.wasGeneratedBy, call))
    graph.add((call, RDF.type, OM.ModelCall))
    graph.add((call, OM.modelName, Literal(MODEL_NAME)))
    graph.add((call, OM.promptVersion, Literal(PROMPT_VERSION)))
    return graph


def quote_free_annotation_outcome(kernel: Kernel, root: Path) -> dict:
    with api.open_store(root, kernel) as store:
        annotation = new_iri()
        result = propose(kernel, store, quote_free_annotation(annotation))
        state = store.state(annotation).state
    return {"annotation": annotation, "result": result, "payload": result.to_json(), "state": state}


def test_should_reject_a_quote_free_record_typed_only_annotation_but_accept_a_quote_free_discourse_annotation(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    discourse = annotation_outcome(kernel, tmp_path / "discourse", repository)
    general = quote_free_annotation_outcome(kernel, tmp_path / "general")
    assert_accepted(discourse)
    assert not discourse["written"].query(QUOTE_OR_FIDELITY).askAnswer
    assert_rejected(general)
    assert naming_rejections(general["payload"], general["annotation"], "hasQuote"), general["payload"]


def test_should_reject_by_shacl_a_dialogue_act_annotation_of_a_model_output_unit(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    outcome = annotation_outcome(kernel, tmp_path / "store", repository, from_model=True)
    assert_rejected(outcome)
    assert naming_rejections(outcome["payload"], outcome["annotation"], "annotates"), outcome["payload"]


def derived_from_annotation_outcome(kernel: Kernel, root: Path, repository: Path) -> dict:
    with api.open_store(root, kernel) as store:
        unit = user_unit(kernel, store, repository, WORDS[INSTRUCT])
        annotation = new_iri()
        function = function_class(kernel.tbox, INSTRUCT)
        annotated = propose(kernel, store, dialogue_act(annotation, unit, function))
        task = new_iri()
        assertion = new_iri()
        graph = batch(typing(task, [FIXTURE.Task]), task_status(assertion, [annotation], task, FIXTURE.potentialStatus))
        result = propose(kernel, store, graph)
        state = store.state(assertion).state
    return {"annotated": annotated, "assertion": assertion, "payload": result.to_json(), "state": state}


def test_should_reject_by_shacl_an_assertion_derived_from_an_annotation_instead_of_a_unit(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    outcome = derived_from_annotation_outcome(kernel, tmp_path / "store", repository)
    assert outcome["annotated"].verdict is Verdict.ACCEPTED, outcome["annotated"].to_json()
    payload = outcome["payload"]
    assert payload["verdict"] == str(Verdict.REJECTED), payload
    assert outcome["assertion"] in payload["rejected"]
    assert outcome["state"] is RecordState.REJECTED
    assert derivation_rejections(payload, outcome["assertion"]), payload


def test_should_reject_a_quote_free_annotation_once_the_shapes_require_a_quote_again(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    full = annotation_outcome(kernel, tmp_path / "full", repository)
    with Kernel.open(ontology_with_shapes(tmp_path, QUOTE_REQUIRED_SHAPE)) as quoting:
        control = annotation_outcome(quoting, tmp_path / "control", repository)
    assert_accepted(full)
    assert_rejected(control)
    assert naming_rejections(control["payload"], control["annotation"], "hasQuote"), control["payload"]


def test_should_accept_an_annotation_of_a_model_output_unit_once_the_ontology_states_no_annotates_rule(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    full = annotation_outcome(kernel, tmp_path / "full", repository, from_model=True)
    rule_reasons = reason_texts(naming_rejections(full["payload"], full["annotation"], "annotates"))
    with Kernel.open(ontology_without(tmp_path, [ANNOTATES_TERM])) as stripped:
        control = annotation_outcome(stripped, tmp_path / "control", repository, from_model=True)
    assert_rejected(full)
    assert rule_reasons, full["payload"]
    assert_accepted(control)
    assert rule_reasons.isdisjoint(reason_texts(record_reasons(control["payload"], control["annotation"])))


def test_should_accept_an_assertion_derived_from_an_annotation_once_the_ontology_states_no_derivation_rule(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    full = derived_from_annotation_outcome(kernel, tmp_path / "full", repository)
    rule_reasons = reason_texts(derivation_rejections(full["payload"], full["assertion"]))
    with Kernel.open(ontology_without(tmp_path, [DERIVATION_TERM])) as stripped:
        control = derived_from_annotation_outcome(stripped, tmp_path / "control", repository)
    assert full["annotated"].verdict is Verdict.ACCEPTED, full["annotated"].to_json()
    assert full["payload"]["verdict"] == str(Verdict.REJECTED), full["payload"]
    assert rule_reasons, full["payload"]
    assert control["annotated"].verdict is Verdict.ACCEPTED, control["annotated"].to_json()
    assert control["payload"]["verdict"] == str(Verdict.ACCEPTED), control["payload"]
    assert control["state"] is RecordState.ACCEPTED
    assert rule_reasons.isdisjoint(reason_texts(record_reasons(control["payload"], control["assertion"])))


def annotated_dialogue(kernel: Kernel, root: Path, repository: Path) -> dict:
    with api.open_store(root, kernel) as store:
        written = {}
        for name, words in WORDS.items():
            unit = user_unit(kernel, store, repository, words)
            annotation = new_iri()
            function = function_class(kernel.tbox, name)
            result = propose(kernel, store, dialogue_act(annotation, unit, function))
            written[name] = {"unit": unit, "annotation": annotation, "function": str(function), "result": result}
        rejected = new_iri()
        refused = propose(
            kernel,
            store,
            dialogue_act(rejected, model_unit(kernel, store, repository), function_class(kernel.tbox, INSTRUCT)),
        )
        answers = {
            "instruct": query_rows(kernel, store, function_query(INSTRUCT)),
            "inform": query_rows(kernel, store, function_query(INFORM)),
            "disagreement": query_rows(kernel, store, function_query(DISAGREEMENT)),
        }
    return {"written": written, "rejected": rejected, "refused": refused, "answers": answers}


def expected_answers(dialogue: dict, *names: str) -> dict:
    written = dialogue["written"]
    return {
        written[name]["annotation"]: (written[name]["unit"], written[name]["function"], MODEL_CHANNEL) for name in names
    }


def answers_of(dialogue: dict, key: str) -> dict:
    rows = dialogue["answers"][key]
    assert isinstance(rows, list), rows
    answered = annotation_answers(rows)
    assert len(rows) == len(answered), rows
    return answered


def assert_dialogue_written(dialogue: dict) -> None:
    for name, entry in dialogue["written"].items():
        assert entry["result"].verdict is Verdict.ACCEPTED, (name, entry["result"].to_json())
    assert dialogue["refused"].verdict is Verdict.REJECTED, dialogue["refused"].to_json()


def test_should_answer_a_typed_query_for_a_communicative_function_class_with_annotation_unit_function_and_channel(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    dialogue = annotated_dialogue(kernel, tmp_path / "store", repository)
    assert_dialogue_written(dialogue)
    assert answers_of(dialogue, "instruct") == expected_answers(dialogue, INSTRUCT)
    assert answers_of(dialogue, "inform") == expected_answers(dialogue, INFORM, DISAGREEMENT)
    assert answers_of(dialogue, "disagreement") == expected_answers(dialogue, DISAGREEMENT)


def test_should_answer_a_disagreement_act_to_a_query_for_inform_only_through_the_subclass_axiom(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    inform_query = function_query(INFORM)
    full = annotated_dialogue(kernel, tmp_path / "full", repository)
    with Kernel.open(ontology_without_axiom(tmp_path / "unranked", DISAGREEMENT_AXIOM)) as unranked:
        control = annotated_dialogue(unranked, tmp_path / "control", repository)
    assert "subClassOf" not in inform_query and DISAGREEMENT not in inform_query
    assert_dialogue_written(full)
    assert answers_of(full, "inform") == expected_answers(full, INFORM, DISAGREEMENT)
    assert_dialogue_written(control)
    assert answers_of(control, "inform") == expected_answers(control, INFORM)
    assert answers_of(control, "disagreement") == expected_answers(control, DISAGREEMENT)
