from pathlib import Path

import pytest
import rdflib
from rdflib import RDF, URIRef

from tests.acceptance.support import answered, batch, new_iri, propose, situation, typing
from tests.acceptance.test_affirmative_reply import (
    AFFIRMATIVE_TEXT,
    CONFIRMATION_WORDS,
    PROPOSAL_TEXT,
    USER_CHANNEL,
    annotation,
    ingested_units,
    transcript,
)
from tests.acceptance.test_goal_vocabulary import DEV, GOALS_QUERY, OBO
from tests.acceptance.test_mechanical_ingestion import SESSION_ID
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

DECISION_48 = "decision 48"


def one_block_goal(proposal: str, reply: str, goal: str, first: str, second: str) -> rdflib.Graph:
    reading = rdflib.Graph().parse(data=annotation(reply, proposal, "AcceptSuggestion"), format="turtle")
    return batch(
        typing(goal, [OBO.IAO_0000005]),
        reading,
        situation(first, [proposal], DEV.hasGoal, api.STORE_USER_IRI, URIRef(goal)),
        situation(second, [reply], DEV.hasGoal, api.STORE_USER_IRI, URIRef(goal), previous=first),
    )


def stored_body(store: Store, record: str) -> rdflib.Graph:
    [address] = [
        entry.content_sha256 for entry in store.entries() if entry.record_iri == record and entry.content_sha256
    ]
    content = store.content(address)
    assert content is not None, record
    return rdflib.Graph().parse(data=content.decode("utf-8"), format="nt")


def decision_48_violations(kernel: Kernel, store: Store) -> list[str]:
    return [violation.detail for violation in api.validate(kernel, store).violations if DECISION_48 in violation.detail]


def versions_in_order(later_version_sorts_first: bool) -> dict[str, str]:
    earlier, later = sorted([new_iri(), new_iri()])
    if later_version_sorts_first:
        return {"first": later, "second": earlier}
    return {"first": earlier, "second": later}


def written_goal(
    capsys: pytest.CaptureFixture[str], kernel: Kernel, root: Path, repository: Path, later_version_sorts_first: bool
) -> tuple[Path, dict[str, str], api.ProposeResult]:
    store_dir = root / "store"
    units = ingested_units(capsys, kernel, store_dir, repository, transcript(root / "transcripts", AFFIRMATIVE_TEXT))
    iris = {
        "proposal": units[PROPOSAL_TEXT]["unit"],
        "reply": units[AFFIRMATIVE_TEXT]["unit"],
        "goal": new_iri(),
        **versions_in_order(later_version_sorts_first),
    }
    block = one_block_goal(iris["proposal"], iris["reply"], iris["goal"], iris["first"], iris["second"])
    with api.open_store(store_dir, kernel) as store:
        result = propose(kernel, store, block)
    return store_dir, iris, result


@pytest.mark.parametrize(
    "later_version_sorts_first",
    [
        pytest.param(True, id="later-version-iri-sorts-first-as-in-the-refused-draft"),
        pytest.param(False, id="earlier-version-iri-sorts-first"),
    ],
)
def test_should_accept_both_versions_of_a_goal_written_in_one_block_with_the_goal_typed_once(
    tmp_path: Path,
    repository: Path,
    kernel: Kernel,
    capsys: pytest.CaptureFixture[str],
    later_version_sorts_first: bool,
) -> None:
    store_dir, iris, result = written_goal(capsys, kernel, tmp_path, repository, later_version_sorts_first)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    type_triple = (URIRef(iris["goal"]), RDF.type, OBO.IAO_0000005)
    with api.open_store(store_dir, kernel) as store:
        for version in ("first", "second"):
            assert store.state(iris[version]).state is RecordState.ACCEPTED
            assert type_triple in stored_body(store, iris[version]), version
        rows = api.query_answers(kernel, store, GOALS_QUERY).rows
        assert decision_48_violations(kernel, store) == []
    assert answered(rows) == {iris["second"]: (frozenset({iris["reply"]}), USER_CHANNEL)}


@pytest.mark.parametrize(
    "later_version_sorts_first",
    [
        pytest.param(True, id="later-version-iri-sorts-first-as-in-the-refused-draft"),
        pytest.param(False, id="earlier-version-iri-sorts-first"),
    ],
)
def test_should_hold_the_later_version_for_reverification_with_its_carried_type_after_the_first_version_is_retracted(
    tmp_path: Path,
    repository: Path,
    kernel: Kernel,
    capsys: pytest.CaptureFixture[str],
    later_version_sorts_first: bool,
) -> None:
    store_dir, iris, result = written_goal(capsys, kernel, tmp_path, repository, later_version_sorts_first)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    type_triple = (URIRef(iris["goal"]), RDF.type, OBO.IAO_0000005)
    with api.open_store(store_dir, kernel) as store:
        [act] = api.propose_text(
            kernel, store, CONFIRMATION_WORDS, "user", repository, SESSION_ID, responds_to=iris["proposal"]
        ).records
        kernel.retract(store, [iris["first"]], act, api.STORE_USER_IRI)
        assert store.state(iris["first"]).state is RecordState.RETRACTED
        assert store.state(iris["second"]).state is RecordState.PENDING_REVERIFICATION
        assert type_triple in stored_body(store, iris["second"])
        rows = api.query_answers(kernel, store, GOALS_QUERY).rows
    assert answered(rows) == {}
