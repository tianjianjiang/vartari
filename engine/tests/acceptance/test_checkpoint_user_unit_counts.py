from pathlib import Path

import pytest

from tests.acceptance.support import (
    FIXTURE,
    OM,
    batch,
    dialogue_act,
    new_iri,
    propose,
    task_status,
    typing,
)
from tests.acceptance.test_checkpoint import KernelCounter, run
from tests.acceptance.test_going_forward_ingestion import FIXTURE as TRANSCRIPT
from tests.acceptance.test_going_forward_ingestion import PROMPTS, the_unit
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict

LABEL = "checkpoint_user_unit_counts"
SESSION = "7a1e5c90-0000-4000-8000-0000000000f1"
PROMPT_COUNT = len(PROMPTS)


def checkpoint(capsys: pytest.CaptureFixture[str], kernel: Kernel, store: Path, repository: Path, *extra: str) -> dict:
    argv = ["checkpoint", "--label", LABEL, "--store", str(store), *extra]
    code, compiled = run(capsys, argv, KernelCounter(kernel).opener(), repository)
    assert code == 0, compiled
    return compiled


def counts(total: int, no_annotation: int, no_derived_assertion: int) -> dict[str, int]:
    return {"total": total, "no_annotation": no_annotation, "no_derived_assertion": no_derived_assertion}


def annotate_and_derive(kernel: Kernel, store_dir: Path) -> None:
    with api.open_store(store_dir, kernel) as store:
        view = api.accepted_view(store)
        annotated = str(the_unit(view, PROMPTS[0].position))
        derived = str(the_unit(view, PROMPTS[1].position))
        task = new_iri()
        annotation = dialogue_act(new_iri(), annotated, OM.Instruct)
        assertion = batch(
            typing(task, [FIXTURE.Task]), task_status(new_iri(), [derived], task, FIXTURE.potentialStatus)
        )
        for graph in (annotation, assertion):
            assert propose(kernel, store, graph).verdict is Verdict.ACCEPTED


def test_should_report_user_units_per_session_of_the_source_with_no_annotation_and_no_derived_assertion(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    first = checkpoint(capsys, kernel, store, repository, "--source", str(TRANSCRIPT))
    assert first["user_units"] == {
        **counts(PROMPT_COUNT, PROMPT_COUNT, PROMPT_COUNT),
        "sessions": [{"container_identifier": SESSION, **counts(PROMPT_COUNT, PROMPT_COUNT, PROMPT_COUNT)}],
    }
    annotate_and_derive(kernel, store)
    second = checkpoint(capsys, kernel, store, repository, "--source", str(TRANSCRIPT))
    assert second["user_units"] == {
        **counts(PROMPT_COUNT, PROMPT_COUNT - 1, PROMPT_COUNT - 1),
        "sessions": [{"container_identifier": SESSION, **counts(PROMPT_COUNT, PROMPT_COUNT - 1, PROMPT_COUNT - 1)}],
    }


def test_should_count_ingested_and_noted_units_of_a_session_and_none_of_a_session_whose_identifier_contains_it(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    for session in (SESSION, f"{SESSION}2", f"{SESSION}2", f"1{SESSION}"):
        argv = ["note", "--text", "yes", "--channel", "user", "--session", session, "--store", str(store)]
        assert run(capsys, argv, KernelCounter(kernel).opener(), repository)[0] == 0
    compiled = checkpoint(capsys, kernel, store, repository, "--source", str(TRANSCRIPT))
    total, of_session = PROMPT_COUNT + 4, PROMPT_COUNT + 1
    assert compiled["user_units"] == {
        **counts(total, total, total),
        "sessions": [{"container_identifier": SESSION, **counts(of_session, of_session, of_session)}],
    }


def test_should_report_totals_only_when_the_checkpoint_has_no_source(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint(capsys, kernel, store, repository, "--source", str(TRANSCRIPT))
    annotate_and_derive(kernel, store)
    without_source = checkpoint(capsys, kernel, store, repository)
    assert without_source["user_units"] == counts(PROMPT_COUNT, PROMPT_COUNT - 1, PROMPT_COUNT - 1)


def test_should_leave_the_exit_code_at_zero_when_user_units_have_no_annotation(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    compiled = checkpoint(capsys, kernel, store, repository, "--source", str(TRANSCRIPT))
    assert compiled["user_units"]["no_annotation"] == PROMPT_COUNT
    assert compiled["brake"] is False
