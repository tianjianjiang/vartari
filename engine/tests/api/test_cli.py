import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from tests.acceptance.support import FROM_A_CLOSED_PORT, SERVICE_TO_A_CLOSED_PORT
from tests.api.conftest import git_repository
from tests.api.test_query import ANNOTATIONS, CONFIRMATIONS, NO_ANSWER_VARIABLE, OM, STATUSES, TASK, status
from tests.kernel.support import open_kernel_store, split_example
from tests.kernel.test_gate import EXAMPLE_ORDER, extraction_graph, seed_units
from vartari import __version__, cli
from vartari.api import open_store, unit_text
from vartari.kernel.gate import Kernel
from vartari.store.states import RecordState

SESSION_WITH_TIMESTAMP = re.compile(
    r"urn:vartari:session:[0-9a-f]{16}:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}"
)
KernelOpener = Callable[[], AbstractContextManager[Kernel]]
ACCEPTED = frozenset({RecordState.ACCEPTED})
MALFORMED_IRI_RECORD = "urn:uuid:6c1d2e3f-4a5b-5c6d-8e7f-001122334455"


def borrowed(kernel: Kernel) -> KernelOpener:
    return lambda: contextlib.nullcontext(kernel)


def run(
    capsys: pytest.CaptureFixture[str], argv: list[str], kernel: Kernel, cwd: Path | None = None
) -> tuple[int, dict]:
    with contextlib.chdir(cwd or Path.cwd()):
        code = cli.main(argv, open_kernel=borrowed(kernel))
    return code, json.loads(capsys.readouterr().out)


def test_should_write_find_and_audit_a_text_unit(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = git_repository(tmp_path / "repo")
    store = str(tmp_path / "store")
    code, proposed = run(
        capsys,
        [
            "propose_records",
            "--text",
            "zqxcli checkpoint body",
            "--channel",
            "model",
            "--session",
            "s-1",
            "--store",
            store,
        ],
        stub_kernel,
        repository,
    )
    assert code == 0
    assert proposed["verdict"] == "accepted"
    [unit_iri] = proposed["records"]
    assert proposed["reasons"] == []
    assert proposed["session"].endswith(":s-1")
    code, found = run(capsys, ["search", "zqxcli", "--store", store], stub_kernel)
    assert code == 0
    assert [hit["iri"] for hit in found["hits"]] == [unit_iri]
    code, audited = run(capsys, ["audit", unit_iri, "--store", store], stub_kernel)
    assert code == 0
    assert audited["states"][unit_iri]["state"] == "accepted"


@pytest.mark.parametrize(
    ("text", "expected", "replaced"),
    [
        ("cut \ud83d", "cut \ufffd", 1),
        ("\ude00 rest", "\ufffd rest", 1),
        ("a \ud83d b \ude00 c", "a \ufffd b \ufffd c", 2),
        ("whole \U0001f600 pair", "whole \U0001f600 pair", 0),
    ],
)
def test_should_replace_each_unpaired_surrogate_of_a_proposed_text_and_report_it(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str], text: str, expected: str, replaced: int
) -> None:
    repository = git_repository(tmp_path / "repo")
    store = tmp_path / "store"
    arguments = ["propose_records", "--text", text, "--channel", "model", "--session", "s-1", "--store", str(store)]
    code, proposed = run(capsys, arguments, stub_kernel, repository)
    assert code == 0, proposed
    [unit_iri] = proposed["records"]
    with open_store(store) as opened:
        assert unit_text(opened, unit_iri) == expected
    assert proposed.get("replaced", []) == ([{"record": unit_iri, "code_points": replaced}] if replaced else [])


def test_should_filter_search_by_repository_path(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    first = git_repository(tmp_path / "first")
    second = git_repository(tmp_path / "second")
    store = str(tmp_path / "store")
    _, one = run(
        capsys, ["propose_records", "--text", "zqxfilter a", "--channel", "user", "--store", store], stub_kernel, first
    )
    run(
        capsys, ["propose_records", "--text", "zqxfilter b", "--channel", "tool", "--store", store], stub_kernel, second
    )
    _, everything = run(capsys, ["search", "zqxfilter", "--store", store], stub_kernel)
    _, filtered = run(capsys, ["search", "zqxfilter", "--repo", str(first / "."), "--store", store], stub_kernel)
    _, limited = run(capsys, ["search", "zqxfilter", "--limit", "1", "--store", store], stub_kernel)
    assert len(everything["hits"]) == 2
    assert [hit["iri"] for hit in filtered["hits"]] == one["records"]
    assert len(limited["hits"]) == 1


def test_should_default_the_session_id_to_a_local_timestamp(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = str(tmp_path / "store")
    _, proposed = run(
        capsys, ["propose_records", "--text", "a note", "--channel", "model", "--store", store], stub_kernel
    )
    assert SESSION_WITH_TIMESTAMP.fullmatch(proposed["session"])


def test_should_use_the_environment_store_without_an_option(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "env-store"
    monkeypatch.setenv("VARTARI_STORE", str(store))
    code, _ = run(capsys, ["propose_records", "--text", "zqxenv note", "--channel", "model"], stub_kernel)
    assert code == 0
    assert (store / "ledger.db").is_file()


def refusing_kernel() -> AbstractContextManager[Kernel]:
    raise AssertionError("a command without a named store opened the kernel")


@pytest.mark.parametrize(
    "argv",
    [
        ["propose_records", "--text", "zqxnostore note", "--channel", "model"],
        ["search", "zqxnostore"],
        ["query", "SELECT ?unit WHERE { ?unit ?p ?o }"],
        ["audit"],
        ["export", "zqxnostore-export.json"],
        ["validate"],
        ["note", "--text", "zqxnostore note", "--channel", "model"],
        ["checkpoint", "--label", "zqxnostore"],
        ["resume", "--label", "zqxnostore"],
        ["reingest"],
        pytest.param(["note", "--unstage", "urn:uuid:00000000-0000-4000-8000-000000000000"], id="note-unstage"),
    ],
    ids=lambda argv: argv[0],
)
def test_should_refuse_every_command_when_neither_the_option_nor_the_environment_names_a_store(
    argv: list[str],
    tmp_path: Path,
    scratch_home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VARTARI_STORE", raising=False)
    with contextlib.chdir(tmp_path):
        code = cli.main(argv, open_kernel=refusing_kernel)
    refused = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_REFUSED
    assert "--store" in refused["error"]
    assert "VARTARI_STORE" in refused["error"]
    assert not (scratch_home / ".local" / "share" / "vartari").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["home"]


def test_should_leave_the_former_default_store_absent_when_the_console_script_runs_without_a_store(
    tmp_path: Path,
) -> None:
    script = shutil.which("vartari", path=str(Path(sys.executable).parent))
    assert script is not None
    home = tmp_path / "fixture-free-home"
    home.mkdir()
    environment = {key: value for key, value in os.environ.items() if key != "VARTARI_STORE"}
    environment["HOME"] = str(home)
    completed = subprocess.run(
        [script, "search", "zqxnostore"], capture_output=True, text=True, cwd=tmp_path, env=environment, check=False
    )
    assert completed.returncode == cli.EXIT_REFUSED, completed.stdout + completed.stderr
    assert "--store" in json.loads(completed.stdout)["error"]
    assert not (home / ".local" / "share" / "vartari" / "dogfood").exists()
    assert [path.name for path in home.iterdir()] == []


def test_should_propose_turtle_from_a_file_as_one_batch(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    split = split_example(stub_kernel.tbox, EXAMPLE_ORDER)
    with open_kernel_store(tmp_path / "store", stub_kernel) as store:
        seed_units(store, split)
    record_iri = stub_kernel.mint()
    source = tmp_path / "annotation.ttl"
    source.write_text(extraction_graph(split, record_iri).serialize(format="turtle"), encoding="utf-8")
    code, proposed = run(capsys, ["propose_records", str(source), "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 0
    assert proposed["verdict"] == "accepted"
    assert proposed["records"] == [record_iri]


def test_should_propose_turtle_from_standard_input(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    split = split_example(stub_kernel.tbox, EXAMPLE_ORDER)
    with open_kernel_store(tmp_path / "store", stub_kernel) as store:
        seed_units(store, split)
    record_iri = stub_kernel.mint()
    extra = f"<{record_iri}> owl:sameAs <urn:uuid:00000000-0000-4000-8000-0000000000ff> ."
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(extraction_graph(split, record_iri, extra).serialize(format="turtle"))
    )
    code, proposed = run(capsys, ["propose_records", "-", "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 1
    assert proposed["verdict"] == "rejected"
    assert proposed["rejected"] == [record_iri]


def test_should_print_a_json_error_for_input_that_is_not_turtle(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "broken.ttl"
    source.write_text("this is not turtle", encoding="utf-8")
    code, payload = run(capsys, ["propose_records", str(source), "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 2
    assert "not Turtle" in payload["error"]


def test_should_refuse_a_channel_without_text(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = run(
        capsys, ["propose_records", "--channel", "model", "--store", str(tmp_path / "store")], stub_kernel
    )
    assert code == 2
    assert "--channel" in payload["error"]


def test_should_refuse_text_without_a_channel(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = run(capsys, ["propose_records", "--text", "x", "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 2
    assert "--channel" in payload["error"]


def test_should_audit_the_whole_chain_as_json(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = str(tmp_path / "store")
    run(capsys, ["propose_records", "--text", "one", "--channel", "model", "--store", store], stub_kernel)
    code, audited = run(capsys, ["audit", "--store", store], stub_kernel)
    assert code == 0
    assert len(audited["entries"]) == 3
    assert audited["verify"]["ok"] is True


def test_should_print_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as ended:
        cli.main(["--version"])
    assert ended.value.code == 0
    assert capsys.readouterr().out == f"vartari {__version__}\n"


def test_should_run_the_console_script_end_to_end_with_real_hermit(tmp_path: Path) -> None:
    script = shutil.which("vartari", path=str(Path(sys.executable).parent))
    assert script is not None
    repository = git_repository(tmp_path / "repo")
    store = str(tmp_path / "store")
    proposed = subprocess.run(
        [script, "propose_records", "--text", "zqxscript note", "--channel", "model", "--store", store],
        capture_output=True,
        text=True,
        cwd=repository,
        check=False,
    )
    assert proposed.returncode == 0, proposed.stdout + proposed.stderr
    [unit_iri] = json.loads(proposed.stdout)["records"]
    found = subprocess.run(
        [script, "search", "zqxscript", "--repo", str(repository), "--store", store],
        capture_output=True,
        text=True,
        check=True,
    )
    assert [hit["iri"] for hit in json.loads(found.stdout)["hits"]] == [unit_iri]


def test_should_answer_a_typed_query_with_the_assertion_its_sources_and_its_channel(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = git_repository(tmp_path / "repo")
    store = str(tmp_path / "store")
    text = ["propose_records", "--text", "the kernel task is open", "--channel", "user", "--session", "s-1"]
    _, proposed = run(capsys, [*text, "--store", store], stub_kernel, repository)
    [unit] = proposed["records"]
    assertion = stub_kernel.mint()
    source = tmp_path / "status.ttl"
    source.write_text(status(assertion, [unit]), encoding="utf-8")
    code, _ = run(capsys, ["propose_records", str(source), "--store", store], stub_kernel)
    assert code == 0
    code, answered = run(capsys, ["query", STATUSES, "--store", store], stub_kernel)
    assert code == 0
    assert answered == {"assertions": [{"assertion": assertion, "sources": [unit], "channel": str(OM.modelChannel)}]}


def test_should_write_a_user_confirmation_act_that_responds_to_the_unit_it_confirms(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = git_repository(tmp_path / "repo")
    store = str(tmp_path / "store")
    draft = ["propose_records", "--text", "proposed goal", "--channel", "model", "--session", "s-1"]
    _, drafted = run(capsys, [*draft, "--store", store], stub_kernel, repository)
    [model_unit] = drafted["records"]
    confirmation = ["propose_records", "--text", "ok", "--channel", "user", "--responds-to", model_unit]
    code, confirmed = run(capsys, [*confirmation, "--store", store], stub_kernel, repository)
    assert code == 0, confirmed
    [act] = confirmed["records"]
    with open_store(Path(store), stub_kernel) as opened:
        forms = opened.match(f"<{act}>", f"<{OM.form}>", None, ACCEPTED)
        responses = opened.match(f"<{act}>", f"<{OM.respondsTo}>", None, ACCEPTED)
    assert [obj for _, _, obj in forms] == [f"<{OM.confirmationActForm}>"]
    assert [obj for _, _, obj in responses] == [f"<{model_unit}>"]


def test_should_refuse_responds_to_without_text(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["propose_records", "--responds-to", "urn:x:unit", "--store", str(tmp_path / "store")]
    code, payload = run(capsys, argv, stub_kernel)
    assert code == 2
    assert "--responds-to" in payload["error"]


def test_should_print_a_json_error_for_a_query_without_an_answer_variable(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = run(capsys, ["query", NO_ANSWER_VARIABLE, "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 2
    assert "?assertion" in payload["error"]


def test_should_print_a_json_error_for_a_query_with_a_service_pattern(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = run(capsys, ["query", SERVICE_TO_A_CLOSED_PORT, "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 2
    assert "SERVICE" in payload["error"]


def test_should_print_a_json_error_for_a_query_with_a_dataset_clause(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = run(capsys, ["query", FROM_A_CLOSED_PORT, "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 2
    assert "FROM" in payload["error"]


@pytest.mark.parametrize(("sparql", "key"), [(ANNOTATIONS, "annotations"), (CONFIRMATIONS, "units")])
def test_should_print_the_rows_under_the_record_kind_the_query_selects(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str], sparql: str, key: str
) -> None:
    code, answered = run(capsys, ["query", sparql, "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 0, answered
    assert answered == {key: []}


@pytest.mark.parametrize(
    "turtle",
    [
        f"<urn:x:bad iri> a <{OM}Assertion> .",
        f"<{MALFORMED_IRI_RECORD}> <urn:x:bad predicate> <urn:x:o> .",
        f"<{MALFORMED_IRI_RECORD}> a <{OM}Assertion> ; <{OM}hasAssumption> <urn:x:bad iri> .",
        f"<{MALFORMED_IRI_RECORD}> a <{OM}Assertion> ; <{OM}hasAssumption> <urn:x:{{bad}}> .",
        f'<{MALFORMED_IRI_RECORD}> a <{OM}Assertion> ; <{OM}hasAssumption> "x"^^<urn:x:bad datatype> .',
        f"<{MALFORMED_IRI_RECORD}> a <{OM}Assertion> ; <{OM}hasAssumption> <urn:x:bad\\u000Airi> .",
        f"<{MALFORMED_IRI_RECORD}> a <{OM}Assertion> ; <{OM}hasAssumption> <urn:x:bad\\u0009iri> .",
        "<urn:x:bad iri> <urn:x:p> <urn:x:o> .",
    ],
    ids=[
        "record-subject",
        "predicate",
        "object-space",
        "object-brace",
        "literal-datatype",
        "object-newline-escape",
        "object-tab-escape",
        "loose-triple",
    ],
)
def test_should_print_a_json_error_for_a_malformed_iri(
    turtle: str, tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "malformed.ttl"
    source.write_text(turtle, encoding="utf-8")
    code, payload = run(capsys, ["propose_records", str(source), "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 2
    assert "not Turtle" in payload["error"]
    assert "bad" in payload["error"]


@pytest.mark.parametrize(
    "character",
    ["|", "^", "`", '"', "<", "\\"],
    ids=["pipe", "caret", "backtick", "double-quote", "less-than", "backslash"],
)
def test_should_print_a_json_error_for_an_iri_holding_a_character_iriref_forbids(
    character: str, tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "forbidden.ttl"
    source.write_text(
        f"<{MALFORMED_IRI_RECORD}> a <{OM}Assertion> ; <{OM}hasAssumption> <urn:x:bad{character}iri> .",
        encoding="utf-8",
    )
    code, payload = run(capsys, ["propose_records", str(source), "--store", str(tmp_path / "store")], stub_kernel)
    assert code == 2
    assert "not Turtle: malformed IRIs" in payload["error"]


def test_should_accept_turtle_with_a_participant_iri_holding_unusual_well_formed_characters(
    tmp_path: Path, stub_kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    participant = "urn:x:ok~!$&'()*+,;=-._:@%7C/é"
    store = str(tmp_path / "store")
    _, unit = run(capsys, ["propose_records", "--text", "a note", "--channel", "user", "--store", store], stub_kernel)
    assertion = stub_kernel.mint()
    source = tmp_path / "odd.ttl"
    source.write_text(status(assertion, unit["records"]).replace(f"<{TASK}>", f"<{participant}>"), encoding="utf-8")
    assert participant in source.read_text(encoding="utf-8")
    code, proposed = run(capsys, ["propose_records", str(source), "--store", store], stub_kernel)
    assert code == 0, proposed
    assert proposed["verdict"] == "accepted"
    assert proposed["records"] == [assertion]
