import shutil
import subprocess
from pathlib import Path

import pytest

from tests.acceptance.support import REPOSITORY_DIR, UNCOPIED_ONTOLOGY_DIRS
from vartari.ontology import TBOX_NAMES

ONTOLOGY_DIR = REPOSITORY_DIR / "ontology"
VALIDATE_TIMEOUT_SECONDS = 600
UNPARSABLE_TURTLE = '\ndev:planted rdfs:label "unterminated .\n'
INCONSISTENT_INDIVIDUAL = "\n<urn:test:planted> a om:Retraction , om:Erasure .\n"


def planted_validation(tmp_path: Path, tbox_name: str, defect: str) -> subprocess.CompletedProcess[str]:
    copy = tmp_path / "ontology"
    shutil.copytree(ONTOLOGY_DIR, copy, ignore=shutil.ignore_patterns(*UNCOPIED_ONTOLOGY_DIRS, "*.bak-*"))
    with (copy / tbox_name).open("a", encoding="utf-8") as tbox:
        tbox.write(defect)
    return subprocess.run(
        ["bash", str(copy / "validate.sh")],
        capture_output=True,
        text=True,
        timeout=VALIDATE_TIMEOUT_SECONDS,
        check=False,
    )


@pytest.mark.parametrize("tbox_name", TBOX_NAMES)
@pytest.mark.parametrize("defect", [UNPARSABLE_TURTLE, INCONSISTENT_INDIVIDUAL], ids=["unparsable", "inconsistent"])
def test_should_fail_validation_for_a_defect_in_any_file_of_the_engine_tbox(
    tmp_path: Path, tbox_name: str, defect: str
) -> None:
    result = planted_validation(tmp_path, tbox_name, defect)
    assert result.returncode != 0
    assert "UNEXPECTED" in result.stdout
