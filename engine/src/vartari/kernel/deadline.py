from collections.abc import Callable


class Deadline:
    def __init__(self, limit_s: float, clock: Callable[[], float]) -> None:
        self.limit_s = limit_s
        self.clock = clock
        self.started = clock()

    def elapsed_s(self) -> float:
        return self.clock() - self.started

    def remaining_s(self) -> float:
        return max(0.0, self.limit_s - self.elapsed_s())

    def expired(self) -> bool:
        return self.elapsed_s() >= self.limit_s
