from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from rdflib import URIRef

from tests.acceptance.support import (
    CHANNEL_TERM,
    DERIVATION_TERM,
    FIXTURE,
    NO_INTERPRETATION,
    OM,
    TASK_STATUSES,
    answered,
    batch,
    channel_rejections,
    interpretation_findings,
    new_iri,
    ontology_without,
    propose,
    reason_texts,
    record_reasons,
    task_status,
    typing,
)
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

MODEL_WORDS = "proposed next task: write the acceptance tests of the kernel"
OTHER_MODEL_WORDS = "proposed next task: write the bootstrap of the kernel"
CONFIRMATION_WORDS = "yes, that is the next task"
SESSION = "s-1"
USER_CHANNEL = str(OM.userChannel)
MODEL_CHANNEL = str(OM.modelChannel)
Source = Callable[[Kernel, Store, Path, str], str]


def model_derived_then_overstated(kernel: Kernel, root: Path, repository: Path) -> dict:
    with api.open_store(root, kernel) as store:
        task = new_iri()
        [model_unit] = api.propose_text(kernel, store, MODEL_WORDS, "model", repository, "s-1").records
        proposed = new_iri()
        graph = batch(typing(task, [FIXTURE.Task]), task_status(proposed, [model_unit], task, FIXTURE.potentialStatus))
        first = propose(kernel, store, graph)
        rows = api.query_answers(kernel, store, TASK_STATUSES).rows
        overstated = new_iri()
        overstatement = task_status(
            overstated, [model_unit], task, FIXTURE.potentialStatus, previous=proposed, channel=OM.userChannel
        )
        refused = propose(kernel, store, overstatement)
        refused_state = store.state(overstated).state
    return {
        "task": task,
        "model_unit": model_unit,
        "proposed": proposed,
        "first": first,
        "rows": rows,
        "overstated": overstated,
        "refused": refused,
        "refused_state": refused_state,
    }


def test_should_derive_the_model_channel_until_a_user_confirmation_makes_a_user_channel_version(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    root = tmp_path / "store"
    written = model_derived_then_overstated(kernel, root, repository)
    proposed = written["proposed"]
    assert written["first"].verdict is Verdict.ACCEPTED, written["first"].to_json()
    assert answered(written["rows"]) == {proposed: (frozenset({written["model_unit"]}), str(OM.modelChannel))}
    refused = written["refused"].to_json()
    assert refused["verdict"] == str(Verdict.REJECTED), refused
    assert written["overstated"] in refused["rejected"]
    assert channel_rejections(refused, written["overstated"]), refused
    with api.open_store(root, kernel) as store:
        [confirmation] = api.propose_text(
            kernel, store, CONFIRMATION_WORDS, "user", repository, "s-1", responds_to=written["model_unit"]
        ).records
        confirmed = new_iri()
        user_version = task_status(
            confirmed, [confirmation], written["task"], FIXTURE.potentialStatus, previous=proposed
        )
        second = propose(kernel, store, user_version)
        assert second.verdict is Verdict.ACCEPTED, second.to_json()
        rows = api.query_answers(kernel, store, TASK_STATUSES).rows
        assert interpretation_findings(store, root) == NO_INTERPRETATION
    assert answered(rows) == {confirmed: (frozenset({confirmation}), str(OM.userChannel))}


def test_should_neither_derive_nor_enforce_the_channel_once_the_ontology_states_no_channel_derivation_rule(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    full = model_derived_then_overstated(kernel, tmp_path / "full", repository)
    rule_reasons = reason_texts(channel_rejections(full["refused"].to_json(), full["overstated"]))
    ontology = ontology_without(tmp_path, [DERIVATION_TERM, CHANNEL_TERM])
    with Kernel.open(ontology) as stripped:
        written = model_derived_then_overstated(stripped, tmp_path / "stripped", repository)
    assert answered(full["rows"]) == {full["proposed"]: (frozenset({full["model_unit"]}), str(OM.modelChannel))}
    assert rule_reasons, full["refused"].to_json()
    assert written["first"].verdict is Verdict.ACCEPTED, written["first"].to_json()
    assert len(written["rows"]) == 1, written["rows"]
    [(sources, channel)] = answered(written["rows"]).values()
    assert answered(written["rows"]).keys() == {written["proposed"]}
    assert sources == frozenset({written["model_unit"]})
    assert channel is None
    assert written["refused"].verdict is Verdict.ACCEPTED, written["refused"].to_json()
    assert written["refused_state"] is RecordState.ACCEPTED
    assert rule_reasons.isdisjoint(reason_texts(record_reasons(written["refused"].to_json(), written["overstated"])))


def confirmation_act(kernel: Kernel, store: Store, repository: Path, unit: str) -> str:
    [act] = api.propose_text(kernel, store, CONFIRMATION_WORDS, "user", repository, SESSION, responds_to=unit).records
    return act


def confirmation_of_the_model_unit(kernel: Kernel, store: Store, repository: Path, model_unit: str) -> str:
    return confirmation_act(kernel, store, repository, model_unit)


def user_words_that_confirm_nothing(kernel: Kernel, store: Store, repository: Path, model_unit: str) -> str:
    [unit] = api.propose_text(kernel, store, CONFIRMATION_WORDS, "user", repository, SESSION).records
    return unit


def confirmation_of_another_model_unit(kernel: Kernel, store: Store, repository: Path, model_unit: str) -> str:
    [other] = api.propose_text(kernel, store, OTHER_MODEL_WORDS, "model", repository, SESSION).records
    return confirmation_act(kernel, store, repository, other)


def channel_outcome(kernel: Kernel, root: Path, repository: Path, source: Source, revises: bool) -> dict:
    with api.open_store(root, kernel) as store:
        task = new_iri()
        [model_unit] = api.propose_text(kernel, store, MODEL_WORDS, "model", repository, SESSION).records
        proposed = new_iri()
        graph = batch(typing(task, [FIXTURE.Task]), task_status(proposed, [model_unit], task, FIXTURE.potentialStatus))
        first = propose(kernel, store, graph)
        unit = source(kernel, store, repository, model_unit)
        derived = new_iri()
        previous = proposed if revises else None
        second = propose(kernel, store, task_status(derived, [unit], task, FIXTURE.potentialStatus, previous=previous))
        rows = api.query_answers(kernel, store, TASK_STATUSES).rows
        findings = interpretation_findings(store, root)
    return {
        "task": task,
        "model_unit": model_unit,
        "proposed": proposed,
        "unit": unit,
        "derived": derived,
        "previous": previous,
        "first": first,
        "second": second,
        "rows": rows,
        "findings": findings,
    }


def overstatement_outcome(kernel: Kernel, root: Path, outcome: dict) -> dict:
    with api.open_store(root, kernel) as store:
        overstated = new_iri()
        graph = task_status(
            overstated,
            [outcome["unit"]],
            outcome["task"],
            FIXTURE.potentialStatus,
            previous=outcome["previous"],
            channel=OM.userChannel,
        )
        refused = propose(kernel, store, graph)
        state = store.state(overstated).state
    return {"overstated": overstated, "refused": refused, "state": state}


def expected_rows(outcome: dict, derived_channel: str | None, proposed_channel: str | None) -> dict:
    rows = {outcome["derived"]: (frozenset({outcome["unit"]}), derived_channel)}
    if outcome["previous"] is None:
        rows[outcome["proposed"]] = (frozenset({outcome["model_unit"]}), proposed_channel)
    return rows


def assert_written(outcome: dict) -> None:
    assert outcome["first"].verdict is Verdict.ACCEPTED, outcome["first"].to_json()
    assert outcome["second"].verdict is Verdict.ACCEPTED, outcome["second"].to_json()
    assert outcome["findings"] == NO_INTERPRETATION


UNCONFIRMED = [
    pytest.param(user_words_that_confirm_nothing, False, id="user-words-without-a-confirmation-act"),
    pytest.param(user_words_that_confirm_nothing, True, id="version-from-user-words-that-are-no-confirmation-act"),
    pytest.param(confirmation_of_another_model_unit, True, id="version-from-a-confirmation-of-another-model-unit"),
    pytest.param(confirmation_of_the_model_unit, False, id="confirmation-of-the-model-unit-without-previous-version"),
]


@pytest.fixture(scope="module")
def underived_kernel(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Kernel]:
    ontology = ontology_without(tmp_path_factory.mktemp("underived"), [DERIVATION_TERM, CHANNEL_TERM])
    with Kernel.open(ontology) as opened:
        yield opened


@pytest.mark.parametrize(("source", "revises"), UNCONFIRMED)
def test_should_derive_the_model_channel_and_reject_a_stated_user_channel_without_a_confirmed_previous_version(
    tmp_path: Path, repository: Path, kernel: Kernel, source: Source, revises: bool
) -> None:
    root = tmp_path / "store"
    outcome = channel_outcome(kernel, root, repository, source, revises)
    assert_written(outcome)
    assert answered(outcome["rows"]) == expected_rows(outcome, MODEL_CHANNEL, MODEL_CHANNEL)
    overstatement = overstatement_outcome(kernel, root, outcome)
    refused = overstatement["refused"].to_json()
    assert refused["verdict"] == str(Verdict.REJECTED), refused
    assert overstatement["overstated"] in refused["rejected"]
    assert overstatement["state"] is RecordState.REJECTED
    assert channel_rejections(refused, overstatement["overstated"]), refused


def test_should_derive_the_user_channel_for_a_version_derived_from_a_confirmation_act_of_its_model_unit(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    outcome = channel_outcome(kernel, tmp_path / "store", repository, confirmation_of_the_model_unit, True)
    assert_written(outcome)
    assert answered(outcome["rows"]) == expected_rows(outcome, USER_CHANNEL, MODEL_CHANNEL)
    assert len(outcome["rows"]) == 1


def test_should_derive_no_channel_for_a_confirmed_version_once_the_ontology_states_no_channel_derivation_rule(
    tmp_path: Path, repository: Path, kernel: Kernel, underived_kernel: Kernel
) -> None:
    full = channel_outcome(kernel, tmp_path / "full", repository, confirmation_of_the_model_unit, True)
    control = channel_outcome(underived_kernel, tmp_path / "control", repository, confirmation_of_the_model_unit, True)
    assert_written(full)
    assert answered(full["rows"]) == expected_rows(full, USER_CHANNEL, MODEL_CHANNEL)
    assert_written(control)
    assert answered(control["rows"]) == expected_rows(control, None, None)


@pytest.mark.parametrize(("source", "revises"), UNCONFIRMED)
def test_should_accept_a_stated_user_channel_without_a_confirmed_previous_version_once_the_ontology_states_no_rule(
    tmp_path: Path, repository: Path, kernel: Kernel, underived_kernel: Kernel, source: Source, revises: bool
) -> None:
    full = channel_outcome(kernel, tmp_path / "full", repository, source, revises)
    full_statement = overstatement_outcome(kernel, tmp_path / "full", full)
    rule_reasons = reason_texts(channel_rejections(full_statement["refused"].to_json(), full_statement["overstated"]))
    control = channel_outcome(underived_kernel, tmp_path / "control", repository, source, revises)
    control_statement = overstatement_outcome(underived_kernel, tmp_path / "control", control)
    assert full_statement["refused"].verdict is Verdict.REJECTED, full_statement["refused"].to_json()
    assert rule_reasons, full_statement["refused"].to_json()
    assert_written(control)
    assert control_statement["refused"].verdict is Verdict.ACCEPTED, control_statement["refused"].to_json()
    assert control_statement["state"] is RecordState.ACCEPTED
    control_reasons = record_reasons(control_statement["refused"].to_json(), control_statement["overstated"])
    assert rule_reasons.isdisjoint(reason_texts(control_reasons))


def confirmed_revision_attempt(
    kernel: Kernel, root: Path, repository: Path, with_model_source: bool, channel: URIRef | None
) -> dict:
    with api.open_store(root, kernel) as store:
        task = new_iri()
        [model_unit] = api.propose_text(kernel, store, MODEL_WORDS, "model", repository, SESSION).records
        proposed = new_iri()
        graph = batch(typing(task, [FIXTURE.Task]), task_status(proposed, [model_unit], task, FIXTURE.potentialStatus))
        propose(kernel, store, graph)
        act = confirmation_act(kernel, store, repository, model_unit)
        revised = new_iri()
        sources = [act, model_unit] if with_model_source else [act]
        outcome = propose(
            kernel,
            store,
            task_status(revised, sources, task, FIXTURE.potentialStatus, previous=proposed, channel=channel),
        )
        rows = api.query_answers(kernel, store, TASK_STATUSES).rows
    return {"task": task, "revised": revised, "sources": frozenset(sources), "outcome": outcome.to_json(), "rows": rows}


def rejection_texts(attempt: dict) -> str:
    refused = attempt["outcome"]
    assert refused["verdict"] == str(Verdict.REJECTED), refused
    return " ".join(sorted(reason_texts(record_reasons(refused, attempt["revised"]))))


def test_should_derive_the_model_channel_when_a_confirmed_version_also_derives_from_the_model_unit(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    attempt = confirmed_revision_attempt(kernel, tmp_path / "store", repository, with_model_source=True, channel=None)
    assert attempt["outcome"]["verdict"] == str(Verdict.ACCEPTED), attempt["outcome"]
    assert answered(attempt["rows"]) == {attempt["revised"]: (attempt["sources"], MODEL_CHANNEL)}


def test_should_reject_a_user_channel_above_the_lowest_source_of_a_confirmed_version(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    attempt = confirmed_revision_attempt(
        kernel, tmp_path / "store", repository, with_model_source=True, channel=OM.userChannel
    )
    assert "ranks above the lowest source" in rejection_texts(attempt)


def test_should_reject_a_stated_channel_that_no_source_of_a_confirmed_version_has(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    attempt = confirmed_revision_attempt(
        kernel, tmp_path / "store", repository, with_model_source=False, channel=OM.trustedToolChannel
    )
    assert "matches no source" in rejection_texts(attempt)


def test_should_reject_a_revision_derived_from_a_source_below_every_source_of_its_previous_version(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        task = new_iri()
        [user_unit] = api.propose_text(kernel, store, CONFIRMATION_WORDS, "user", repository, SESSION).records
        [model_unit] = api.propose_text(kernel, store, MODEL_WORDS, "model", repository, SESSION).records
        first = new_iri()
        graph = batch(typing(task, [FIXTURE.Task]), task_status(first, [user_unit], task, FIXTURE.potentialStatus))
        accepted = propose(kernel, store, graph)
        revised = new_iri()
        outcome = propose(
            kernel, store, task_status(revised, [model_unit], task, FIXTURE.potentialStatus, previous=first)
        )
    assert accepted.verdict is Verdict.ACCEPTED, accepted.to_json()
    assert "derives from a source" in rejection_texts({"revised": revised, "outcome": outcome.to_json()})


def test_should_reject_a_revision_stating_a_lower_channel_than_its_previous_version(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    root = tmp_path / "store"
    confirmed = confirmed_revision_attempt(kernel, root, repository, with_model_source=False, channel=OM.userChannel)
    assert confirmed["outcome"]["verdict"] == str(Verdict.ACCEPTED), confirmed["outcome"]
    with api.open_store(root, kernel) as store:
        [later_words] = api.propose_text(kernel, store, CONFIRMATION_WORDS, "user", repository, SESSION).records
        revised = new_iri()
        outcome = propose(
            kernel,
            store,
            task_status(
                revised,
                [later_words],
                confirmed["task"],
                FIXTURE.potentialStatus,
                previous=confirmed["revised"],
                channel=OM.modelChannel,
            ),
        )
    assert "lower-trust channel" in rejection_texts({"revised": revised, "outcome": outcome.to_json()})
