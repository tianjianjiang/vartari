import contextlib
import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from vartari import cli
from vartari.api import open_store
from vartari.kernel.gate import Kernel

KernelOpener = Callable[[], AbstractContextManager[Kernel]]
USER_TURN = "use a turn-level compile unit; checkpoint is when to compile"
MODEL_PROPOSAL = "proposal: compile staged notes at the checkpoint"
CONFIRMATION = "yes"
CHECKPOINT_BODY = "## Completed\n- [x] checkpoint command\n\n## Next\nmeasure the compile time\n"
SECOND_BODY = "## Completed\n- [x] resume command\n"
LABEL = "ontology_memory_project_scope"


class KernelCounter:
    def __init__(self, kernel: Kernel) -> None:
        self.kernel = kernel
        self.opened = 0
        self.batches = 0

    def opener(self) -> KernelOpener:
        @contextlib.contextmanager
        def opened() -> Iterator[Kernel]:
            self.opened += 1
            original = self.kernel.propose_batch

            def counted(store, candidates):  # type: ignore[no-untyped-def]
                self.batches += 1
                return original(store, candidates)

            self.kernel.propose_batch = counted  # type: ignore[method-assign]
            try:
                yield self.kernel
            finally:
                del self.kernel.propose_batch

        return opened


def run(capsys: pytest.CaptureFixture[str], argv: list[str], opener: KernelOpener, cwd: Path) -> tuple[int, dict]:
    with contextlib.chdir(cwd):
        code = cli.main(argv, open_kernel=opener)
    return code, json.loads(capsys.readouterr().out)


def note_text(
    capsys: pytest.CaptureFixture[str],
    counter: KernelCounter,
    store: Path,
    repository: Path,
    text: str,
    channel: str,
    *extra: str,
) -> str:
    code, staged = run(
        capsys,
        ["note", "--text", text, "--channel", channel, "--session", "s-1", "--store", str(store), *extra],
        counter.opener(),
        repository,
    )
    assert code == 0, staged
    [iri] = staged["staged"]
    return iri


def chain_length(store: Path) -> int:
    with open_store(store) as opened:
        return len(opened.entries())


@pytest.fixture
def counter(kernel: Kernel) -> KernelCounter:
    return KernelCounter(kernel)


def test_note_stages_a_turn_without_the_kernel_or_the_ledger(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    note_text(capsys, counter, store, repository, USER_TURN, "user")
    assert counter.opened == 0
    assert not (store / "ledger.db").exists() or chain_length(store) == 0


@pytest.mark.parametrize(
    "observed_at",
    ["2026-11-02T17:54:32", "2026-11-02T17:54:32+09:00:30", "2026-11-02T17:54:32+14:01", "2026-11-02T17:54:32-14:01"],
    ids=["without a zone", "zone offset with seconds", "zone offset above 14 hours", "zone offset below -14 hours"],
)
def test_note_refuses_an_observation_time_whose_zone_the_ontology_cannot_hold(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str], observed_at: str
) -> None:
    store = tmp_path / "store"
    code, refused = run(
        capsys,
        [
            "note",
            "--text",
            USER_TURN,
            "--channel",
            "user",
            "--observed-at",
            observed_at,
            "--store",
            str(store),
        ],
        counter.opener(),
        repository,
    )
    assert code == 2, refused
    assert "error" in refused
    assert not (store / "journal").exists()
