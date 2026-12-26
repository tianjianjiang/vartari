import logging

import pytest


@pytest.fixture(autouse=True)
def scratch_store(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> str:
    store = str(tmp_path_factory.mktemp("scratch-store") / "store")
    monkeypatch.setenv("VARTARI_STORE", store)
    monkeypatch.delenv("VARTARI_INPUT_LOG", raising=False)
    return store


@pytest.fixture(autouse=True)
def dbos_log_handler_bound_to_the_stderr_of_this_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logging.getLogger("dbos"), "handlers", [])
