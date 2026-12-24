from vartari.store.states import SEARCHABLE_STATES, RecordState


def test_should_exclude_default_states_from_the_default_set() -> None:
    excluded = {
        RecordState.REJECTED,
        RecordState.PENDING,
        RecordState.HELD_FOR_REINGESTION,
        RecordState.RETRACTED,
        RecordState.ERASED,
    }
    assert SEARCHABLE_STATES == frozenset({RecordState.ACCEPTED})
    assert not excluded & SEARCHABLE_STATES
