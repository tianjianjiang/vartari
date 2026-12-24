import os

import pytest

EMPTY_SHARE = pytest.StashKey[bool]()


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    index = int(os.environ.get("SHARD_INDEX", "0"))
    count = int(os.environ.get("SHARD_COUNT", "1"))
    if not 0 <= index < count:
        raise pytest.UsageError(f"shard index {index} is not below {count}")
    share = set(sorted(items, key=lambda item: item.nodeid)[index::count])
    config.stash[EMPTY_SHARE] = bool(items) and not share
    config.hook.pytest_deselected(items=[item for item in items if item not in share])
    items[:] = [item for item in items if item in share]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED and session.config.stash.get(
        EMPTY_SHARE, False
    ):
        session.exitstatus = pytest.ExitCode.OK
