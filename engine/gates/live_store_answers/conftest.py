import os
from pathlib import Path

import pytest

from gates.live_store_answers.live_store_copy import LiveStoreCopyError, named_live_store_copy
from tests.acceptance.conftest import scratch_home
from tests.conftest import scratch_store

__all__ = ["live_store_copy_source", "pytest_collection_modifyitems", "scratch_home", "scratch_store"]
MEASURED_MISS_TEST = (
    "test_self_contained_resume.py::test_should_answer_the_resume_question_by_a_typed_query_through_the_cli"
)


@pytest.fixture(scope="session")
def live_store_copy_source() -> Path:
    try:
        return named_live_store_copy(os.environ)
    except LiveStoreCopyError as error:
        pytest.fail(str(error), pytrace=False)


def open_measured_miss(question: dict) -> str:
    if not question["typed_query"]:
        return f"no typed query: {question['miss_reason']}"
    return "; ".join(f"{miss['part']}: {miss['reason']}" for miss in question["write_side_misses"])


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if MEASURED_MISS_TEST not in item.nodeid:
            continue
        miss = open_measured_miss(item.callspec.params["question"])
        if miss:
            item.add_marker(pytest.mark.xfail(strict=True, reason=f"measured miss: {miss}"))
