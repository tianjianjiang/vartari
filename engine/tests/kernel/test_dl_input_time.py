import uuid
from pathlib import Path

import pytest
from rdflib import XSD, Literal

from vartari.api import open_store, propose_text, propose_turtle, session_of, text_candidate, text_unit_graph
from vartari.kernel.gate import Kernel, millisecond_time
from vartari.store.chain import Verdict
from vartari.store.store import local_now

MILLISECOND_OBSERVATION = "2026-11-05T10:00:01.250+09:00"


@pytest.mark.parametrize(
    ("source", "sent"),
    [
        ("2026-11-05T10:00:01.250Z", "2026-11-05T10:00:01.250+00:00"),
        ("2026-11-05T10:00:01Z", "2026-11-05T10:00:01.000+00:00"),
    ],
)
def test_should_send_a_time_to_the_reasoner_at_millisecond_precision_when_it_has_no_finer_digits(
    source: str, sent: str
) -> None:
    assert str(millisecond_time(Literal(source, datatype=XSD.dateTime))) == sent


def test_should_truncate_a_time_with_sub_millisecond_digits_to_milliseconds_for_the_reasoner() -> None:
    sent = millisecond_time(Literal("2026-11-05T10:00:01.250123Z", datatype=XSD.dateTime))
    assert str(sent) == "2026-11-05T10:00:01.250+00:00"


def test_should_leave_a_value_that_is_not_a_time_unchanged() -> None:
    value = Literal("2026-11-05T10:00:01.250Z")
    assert millisecond_time(value) is value


def test_should_accept_a_note_whose_observation_time_has_milliseconds(tmp_path: Path, hermit_kernel: Kernel) -> None:
    root = tmp_path / "repo"
    unit = hermit_kernel.mint()
    text = "noted at a millisecond"
    graph = text_unit_graph(
        text, "user", session_of(root, "session"), unit, root, local_now(), observed=MILLISECOND_OBSERVATION
    )
    with open_store(tmp_path / "store", hermit_kernel) as store:
        outcome = hermit_kernel.propose_batch(store, (text_candidate(text, unit, graph),))
    assert outcome.verdict is Verdict.ACCEPTED


def test_should_accept_an_annotation_whose_ingestion_time_has_milliseconds(
    tmp_path: Path, hermit_kernel: Kernel
) -> None:
    root = tmp_path / "repo"
    record = f"urn:uuid:{uuid.uuid4()}"
    with open_store(tmp_path / "store", hermit_kernel) as store:
        unit = propose_text(hermit_kernel, store, "annotated at a millisecond", "user", root, "session")
        assert unit.verdict is Verdict.ACCEPTED, unit.to_json()
        turtle = f"""
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
<{record}> a om:DiscourseAnnotation ;
    om:annotates <{unit.records[0]}> ;
    om:dialogueAct [ a om:Inform ] ;
    om:dimension om:taskDimension ;
    om:channel om:modelChannel ;
    om:contentAddress "sha256:{"0" * 64}" ;
    om:ingestionTime "{MILLISECOND_OBSERVATION}"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "fixture" ; om:promptVersion "fixture" ] .
"""
        outcome = propose_turtle(hermit_kernel, store, turtle)
    assert outcome.verdict is Verdict.ACCEPTED, outcome.to_json()
