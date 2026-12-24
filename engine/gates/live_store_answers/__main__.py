import json
import os
import sys
from collections import Counter
from pathlib import Path

import pytest

from gates.live_store_answers.expected_answers import ExpectedAnswersError, named_questions
from gates.live_store_answers.live_store_copy import LiveStoreCopyError, named_live_store_copy

GATE_DIR = Path(__file__).resolve().parent
GATE_NAME = "live-store answers"
EXIT_PASSED = 0
EXIT_FAILED = 1
EXPECTED_FAILURE = "xfailed"


class OutcomeCount:
    def __init__(self) -> None:
        self.outcomes: Counter[str] = Counter()
        self.collected = 0
        self.expected_failures: list[str] = []

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.collected = len(session.items)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when != "call" and report.passed:
            return
        outcome = outcome_of(report)
        self.outcomes[outcome] += 1
        if outcome == EXPECTED_FAILURE:
            self.expected_failures.append(report.nodeid)


def outcome_of(report: pytest.TestReport) -> str:
    if hasattr(report, "wasxfail"):
        return EXPECTED_FAILURE if report.skipped else "xpassed"
    return report.outcome


def gate_failures(code: int, count: OutcomeCount) -> list[str]:
    failures = []
    if code != EXIT_PASSED:
        failures.append(f"pytest exited {code}")
    if count.collected == 0:
        failures.append("no check collected")
    if count.outcomes["skipped"]:
        failures.append(f"{count.outcomes['skipped']} checks skipped; a skip is a failure in this gate")
    return failures


def refused(failure: str) -> int:
    print(json.dumps({"gate": GATE_NAME, "passed": False, "failures": [failure]}, indent=2))
    return EXIT_FAILED


def main(argv: list[str]) -> int:
    try:
        store = named_live_store_copy(os.environ)
        named_questions(os.environ)
    except (LiveStoreCopyError, ExpectedAnswersError) as error:
        return refused(str(error))
    count = OutcomeCount()
    code = int(pytest.main([str(GATE_DIR), "-p", "no:cacheprovider", "-rfEsxX", *argv], plugins=[count]))
    failures = gate_failures(code, count)
    print(
        json.dumps(
            {
                "gate": GATE_NAME,
                "store": str(store),
                "passed": not failures,
                "collected": count.collected,
                "outcomes": dict(sorted(count.outcomes.items())),
                "expected_failures": sorted(count.expected_failures),
                "failures": failures,
            },
            indent=2,
        )
    )
    return EXIT_FAILED if failures else EXIT_PASSED


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
