import json
import sqlite3
from pathlib import Path

import pytest

from gates.live_store_answers.__main__ import EXIT_FAILED, OutcomeCount, gate_failures, main
from gates.live_store_answers.expected_answers import EXPECTED_ANSWERS_ENV
from gates.live_store_answers.live_store_copy import HEAD_FILE, LIVE_STORE_COPY_ENV, STORE_FILES

pytest_plugins = ("pytester",)
CHECKS_WITH_SKIPS_AND_A_MEASURED_MISS = """
import pytest


@pytest.fixture
def unavailable_store():
    pytest.skip("no store")


def test_passes():
    pass


def test_is_skipped():
    pytest.skip("not today")


def test_is_skipped_in_its_setup(unavailable_store):
    pass


@pytest.mark.xfail(strict=True, reason="measured miss")
def test_is_a_measured_miss():
    pytest.fail("miss")
"""


def counted(collected: int, **outcomes: int) -> OutcomeCount:
    count = OutcomeCount()
    count.collected = collected
    count.outcomes.update(outcomes)
    return count


def made_store(root: Path) -> Path:
    root.mkdir(parents=True)
    for name in STORE_FILES:
        with sqlite3.connect(root / name) as database:
            database.execute("CREATE TABLE chain (kind TEXT)")
    (root / HEAD_FILE).write_text(json.dumps({"seq": 1}), encoding="utf-8")
    return root


def test_should_pass_a_run_whose_every_check_passed_or_failed_as_a_measured_miss() -> None:
    assert gate_failures(0, counted(32, passed=27, xfailed=5)) == []


def test_should_fail_a_run_with_a_skipped_check() -> None:
    assert gate_failures(0, counted(32, passed=31, skipped=1)) == ["1 checks skipped; a skip is a failure in this gate"]


def test_should_count_a_skip_in_a_check_or_in_its_setup_and_fail_the_run(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(CHECKS_WITH_SKIPS_AND_A_MEASURED_MISS)
    count = OutcomeCount()
    run = pytester.inline_run("-p", "no:cacheprovider", plugins=[count])
    assert count.collected == 4
    assert dict(count.outcomes) == {"passed": 1, "skipped": 2, "xfailed": 1}
    assert [failure.rsplit("::", 1)[-1] for failure in count.expected_failures] == ["test_is_a_measured_miss"]
    assert gate_failures(int(run.ret), count) == ["2 checks skipped; a skip is a failure in this gate"]


def test_should_fail_a_run_that_collected_no_check() -> None:
    assert gate_failures(5, counted(0)) == ["pytest exited 5", "no check collected"]


def test_should_fail_without_running_any_check_when_no_copy_is_named(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(LIVE_STORE_COPY_ENV, raising=False)
    assert main([]) == EXIT_FAILED
    reported = json.loads(capsys.readouterr().out)
    assert reported["passed"] is False
    assert LIVE_STORE_COPY_ENV in reported["failures"][0]
    assert "collected" not in reported


def test_should_fail_without_running_any_check_when_the_named_copy_lacks_its_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LIVE_STORE_COPY_ENV, str(tmp_path / "absent"))
    assert main([]) == EXIT_FAILED
    reported = json.loads(capsys.readouterr().out)
    assert "ledger.db" in reported["failures"][0]
    assert "collected" not in reported


def test_should_fail_without_running_any_check_when_no_expected_answers_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LIVE_STORE_COPY_ENV, str(made_store(tmp_path / "copy")))
    monkeypatch.delenv(EXPECTED_ANSWERS_ENV, raising=False)
    assert main([]) == EXIT_FAILED
    reported = json.loads(capsys.readouterr().out)
    assert reported["passed"] is False
    assert EXPECTED_ANSWERS_ENV in reported["failures"][0]
    assert "collected" not in reported


def test_should_fail_without_running_any_check_when_the_expected_answers_hold_no_questions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps({"questions": []}), encoding="utf-8")
    monkeypatch.setenv(LIVE_STORE_COPY_ENV, str(made_store(tmp_path / "copy")))
    monkeypatch.setenv(EXPECTED_ANSWERS_ENV, str(expected))
    assert main([]) == EXIT_FAILED
    reported = json.loads(capsys.readouterr().out)
    assert "holds no list of questions" in reported["failures"][0]
    assert "collected" not in reported
