from collections.abc import Iterator

import pytest

from vartari.kernel.gate import SCOPE_NAMES, Kernel
from vartari.kernel.hermit_client import DlResult


class ConsistentDl:
    def __init__(self) -> None:
        self.bodies: list[str] = []

    def check(self, body: str, timeout_s: float) -> DlResult:
        self.bodies.append(body)
        return DlResult(consistent=True, timed_out=False, unsatisfiable=0, axioms=0)

    def close(self) -> None:
        return None


@pytest.fixture(scope="session")
def hermit_kernel() -> Iterator[Kernel]:
    kernel = Kernel.open()
    yield kernel
    kernel.close()


@pytest.fixture(scope="session")
def scope_kernels(hermit_kernel: Kernel) -> Iterator[dict[str, Kernel]]:
    kernels = {name: Kernel.open(scope=name, dl=hermit_kernel._dl) for name in SCOPE_NAMES}
    yield kernels
    for kernel in kernels.values():
        kernel.close()


@pytest.fixture(scope="session")
def stub_kernels() -> Iterator[dict[str, Kernel]]:
    kernels = {name: Kernel.open(scope=name, dl=ConsistentDl()) for name in SCOPE_NAMES}
    yield kernels
    for kernel in kernels.values():
        kernel.close()
