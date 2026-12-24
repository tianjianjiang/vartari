from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import rdflib

from tests.kernel.support import dl_controls
from vartari.kernel.hermit_client import (
    OUTCOME_CONSISTENT,
    OUTCOME_INCONSISTENT,
    HermitClient,
    write_abox_nt,
    write_tbox_nt,
)
from vartari.ontology import ONTOLOGY_DIR, TBOX_PATH

SERVER_TIMEOUT_S = 60.0
EXAMPLE = (ONTOLOGY_DIR / "fixtures" / "example.ttl").read_text(encoding="utf-8")
INCONSISTENT_CONTROL = next(
    control.turtle for control in dl_controls() if control.name == "dl-C01-subclass-Record-Entity.ttl"
)
LABELLED_IRI = "urn:uuid:5f0c8d0e-2a5b-4c3e-9d1f-0a1b2c3d4e5f"
NON_ASCII_LABEL = "café \U00020bb7"


@pytest.fixture(scope="module")
def hermit(tmp_path_factory: pytest.TempPathFactory) -> Iterator[HermitClient]:
    tbox_nt = write_tbox_nt(TBOX_PATH, tmp_path_factory.mktemp("tbox") / "tbox.nt")
    with HermitClient(tbox_nt, SERVER_TIMEOUT_S) as client:
        yield client


def body_of(turtle: str, path: Path) -> str:
    write_abox_nt(rdflib.Graph().parse(data=turtle, format="turtle"), path)
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("turtle", "outcome"),
    [(EXAMPLE, OUTCOME_CONSISTENT), (INCONSISTENT_CONTROL, OUTCOME_INCONSISTENT)],
    ids=["example", "inconsistent-control"],
)
def test_should_give_the_file_form_outcome_when_the_scope_is_passed_inline(
    hermit: HermitClient, tmp_path: Path, turtle: str, outcome: str
) -> None:
    path = tmp_path / "scope.nt"
    body = body_of(turtle, path)
    inline = hermit.check_body(body, "whole")
    from_file = hermit.check(path, "whole")
    assert inline.outcome == from_file.outcome == outcome
    assert inline.axioms == from_file.axioms


def test_should_pass_the_scope_inline_when_the_server_checks_a_body(
    hermit: HermitClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = body_of(EXAMPLE, tmp_path / "example.nt")
    sent: list[dict[str, Any]] = []
    forward = hermit.request

    def recording(payload: dict[str, Any], timeout_s: float) -> dict[str, Any] | None:
        sent.append(payload)
        return forward(payload, timeout_s)

    monkeypatch.setattr(hermit, "request", recording)
    hermit.check_body(body, "whole")
    assert [payload["body"] for payload in sent] == [body]
    assert all("nt" not in payload for payload in sent)


def test_should_decode_non_ascii_literals_when_the_scope_is_passed_inline(hermit: HermitClient) -> None:
    body = f'<{LABELLED_IRI}> <http://www.w3.org/2000/01/rdf-schema#label> "{NON_ASCII_LABEL}" .\n'
    assert hermit.check_body(body, "whole").outcome == OUTCOME_CONSISTENT
