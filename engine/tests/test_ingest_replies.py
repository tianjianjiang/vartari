from pathlib import Path

import pytest

from tests.acceptance.test_mechanical_ingestion import (
    CONTINUED,
    SECOND_MODEL,
    SECOND_USER,
    SOURCE,
    THIRD_USER,
    write_transcript,
)
from vartari.adapters import claude_code


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    return write_transcript(tmp_path / "source", SOURCE)


def test_should_bind_a_typed_user_unit_to_the_model_unit_its_parent_record_holds(transcript: Path) -> None:
    source = claude_code.read(transcript)
    replies = {unit.position: unit.replies_to for unit in source.units if unit.replies_to is not None}
    assert replies == {SECOND_USER.uuid: CONTINUED.uuid, THIRD_USER.uuid: SECOND_MODEL.uuid}
