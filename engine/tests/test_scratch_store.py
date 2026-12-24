import os
import pwd
from pathlib import Path

import pytest

LIVE_STORE = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/share/vartari/dogfood"


def test_should_give_every_test_a_scratch_store_under_the_temporary_base(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    store = Path(os.environ["VARTARI_STORE"])
    assert store.is_relative_to(tmp_path_factory.getbasetemp())
    assert not store.exists()
    assert store.resolve() != LIVE_STORE.resolve()


@pytest.mark.parametrize("attempt", [1, 2])
def test_should_give_each_test_its_own_scratch_store(attempt: int) -> None:
    store = Path(os.environ["VARTARI_STORE"])
    store.mkdir()
    assert sorted(path.name for path in store.parent.iterdir()) == [store.name]
