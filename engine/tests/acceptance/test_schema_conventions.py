from collections.abc import Iterator
from pathlib import Path

import pytest
import rdflib
from rdflib import URIRef

from tests.acceptance.support import (
    DUL,
    FIXTURE,
    ONTOLOGY_FILES,
    SCHEMA,
    batch,
    new_iri,
    ontology_with,
    propose,
    shacl_reasons,
    situation,
    typing,
)
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.ontology import ONTOLOGY_DIR
from vartari.store.chain import Verdict
from vartari.store.states import RecordState

USER_WORDS = "the review task produces the report"
WITHDRAWN_TERMS = frozenset(
    {
        SCHEMA.ChooseAction,
        SCHEMA.actionStatus,
        SCHEMA.object,
        DUL.hasComponent,
        DUL.Plan,
        DUL.Goal,
    }
)
PRODUCES_RELATION = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix schema: <https://schema.org/> .
@prefix fixture: <https://example.org/fixture#> .
fixture:ReviewTask a owl:Class .
fixture:DraftTask a owl:Class .
fixture:Chore a owl:Class .
fixture:Report a owl:Class .
fixture:Note a owl:Class .
fixture:produces a owl:ObjectProperty , om:RelationshipType ;
    schema:domainIncludes fixture:ReviewTask , fixture:DraftTask ;
    schema:rangeIncludes fixture:Report , fixture:Note .
"""


def test_should_state_none_of_the_withdrawn_schema_org_and_dul_modelling_of_decisions_goals_and_tasks() -> None:
    files = sorted(ONTOLOGY_DIR.glob(ONTOLOGY_FILES))
    stated = sorted(
        f"{path.name}: {subject.n3()} {predicate.n3()} {obj.n3()}"
        for path in files
        for subject, predicate, obj in rdflib.Graph().parse(path, format="turtle")
        if {subject, predicate, obj} & WITHDRAWN_TERMS
    )
    assert files
    assert stated == []


@pytest.fixture(scope="module")
def produces_kernel(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Kernel]:
    ontology = ontology_with(tmp_path_factory.mktemp("produces"), PRODUCES_RELATION)
    with Kernel.open(ontology) as opened:
        yield opened


def produces_outcome(kernel: Kernel, root: Path, repository: Path, subject_kind: URIRef, object_kind: URIRef) -> dict:
    with api.open_store(root, kernel) as store:
        [unit] = api.propose_text(kernel, store, USER_WORDS, "user", repository, "s-1").records
        assertion = new_iri()
        subject = new_iri()
        obj = new_iri()
        graph = batch(
            typing(subject, [subject_kind]),
            typing(obj, [object_kind]),
            situation(assertion, [unit], FIXTURE.produces, subject, URIRef(obj)),
        )
        result = propose(kernel, store, graph)
        state = store.state(assertion).state
    return {"assertion": assertion, "subject": subject, "object": obj, "result": result, "state": state}


@pytest.mark.parametrize(
    ("subject_kind", "object_kind"),
    [
        pytest.param(FIXTURE.ReviewTask, FIXTURE.Report, id="first-listed-classes"),
        pytest.param(FIXTURE.DraftTask, FIXTURE.Note, id="second-listed-classes"),
    ],
)
def test_should_accept_participants_in_any_class_that_domain_includes_and_range_includes_list(
    tmp_path: Path, repository: Path, produces_kernel: Kernel, subject_kind: URIRef, object_kind: URIRef
) -> None:
    outcome = produces_outcome(produces_kernel, tmp_path / "store", repository, subject_kind, object_kind)
    assert outcome["result"].verdict is Verdict.ACCEPTED, outcome["result"].to_json()
    assert outcome["assertion"] in outcome["result"].records
    assert outcome["state"] is RecordState.ACCEPTED


@pytest.mark.parametrize(
    ("subject_kind", "object_kind", "outside"),
    [
        pytest.param(FIXTURE.Chore, FIXTURE.Report, "subject", id="subject-in-no-domain-includes-class"),
        pytest.param(FIXTURE.ReviewTask, FIXTURE.Chore, "object", id="object-in-no-range-includes-class"),
    ],
)
def test_should_reject_by_shacl_a_participant_in_no_class_that_domain_includes_or_range_includes_lists(
    tmp_path: Path, repository: Path, produces_kernel: Kernel, subject_kind: URIRef, object_kind: URIRef, outside: str
) -> None:
    outcome = produces_outcome(produces_kernel, tmp_path / "store", repository, subject_kind, object_kind)
    payload = outcome["result"].to_json()
    assert payload["verdict"] == str(Verdict.REJECTED), payload
    assert outcome["assertion"] in payload["rejected"]
    assert outcome["state"] is RecordState.REJECTED
    reasons = shacl_reasons(payload, outcome["assertion"])
    assert [reason for reason in reasons if outcome[outside] in reason["detail"]], payload
