import json
from pathlib import Path

import pytest
from rdflib import RDF, Graph, Literal, URIRef
from rdflib.namespace import PROV

from tests.acceptance.support import OM
from tests.acceptance.test_checkpoint import KernelCounter, run
from tests.acceptance.test_going_forward_ingestion import stored_text, the_unit, units_at
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.kernel.tbox import AS
from vartari.store.states import RecordState

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/claude_code/question_answer_session.jsonl"
LABEL = "question_tool_use"
BODY = "## Completed\n\n- question tool use fixture\n"
QUESTION_TOOL = "AskUserQuestion"
USER_REJECTED = "user-rejected"


def raw_lines() -> dict[str, str]:
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    return {json.loads(line)["uuid"]: line for line in lines}


def fixture_records() -> dict[str, dict]:
    return {position: json.loads(line) for position, line in raw_lines().items()}


def blocks(record: dict) -> list[dict]:
    content = record.get("message", {}).get("content")
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def tool_uses(record: dict) -> list[dict]:
    return [block for block in blocks(record) if block.get("type") == "tool_use"]


def text_of(record: dict) -> str:
    return "".join(block["text"] for block in blocks(record) if block.get("type") == "text")


def compact(tool_input: dict) -> str:
    return json.dumps(tool_input, ensure_ascii=False, separators=(",", ":"))


def question_inputs(records: dict[str, dict]) -> dict[str, dict]:
    return {
        position: block["input"]
        for position, record in records.items()
        if record["type"] == "assistant"
        for block in tool_uses(record)
        if block["name"] == QUESTION_TOOL
    }


def question_tool_ids(records: dict[str, dict]) -> dict[str, str]:
    return {
        block["id"]: position
        for position, record in records.items()
        if record["type"] == "assistant"
        for block in tool_uses(record)
        if block["name"] == QUESTION_TOOL
    }


def replies_to_questions(records: dict[str, dict]) -> dict[str, str]:
    asked = question_tool_ids(records)
    replies = {}
    for position, record in records.items():
        answers = record.get("toolUseResult")
        answered = isinstance(answers, dict) and isinstance(answers.get("answers"), dict)
        rejected = record.get("toolDenialKind") == USER_REJECTED and isinstance(record.get("userFeedback"), str)
        for block in blocks(record):
            if block.get("type") == "tool_result" and block.get("tool_use_id") in asked and (answered or rejected):
                replies[position] = asked[block["tool_use_id"]]
    return replies


def same_call_text_records(records: dict[str, dict]) -> dict[str, str]:
    questions = question_inputs(records)
    call_of = {records[position]["message"]["id"]: position for position in questions}
    return {
        position: call_of[record["message"]["id"]]
        for position, record in records.items()
        if record["type"] == "assistant"
        and position not in questions
        and record["message"].get("id") in call_of
        and text_of(record)
    }


def other_tool_use_records(records: dict[str, dict]) -> dict[str, set[str]]:
    return {
        position: {block["name"] for block in tool_uses(record)}
        for position, record in records.items()
        if record["type"] == "assistant"
        and tool_uses(record)
        and all(block["name"] != QUESTION_TOOL for block in tool_uses(record))
    }


def end_turn_records(records: dict[str, dict]) -> dict[str, str]:
    return {
        position: text_of(record)
        for position, record in records.items()
        if record["type"] == "assistant" and record["message"].get("stop_reason") == "end_turn"
    }


def checkpoint_with_source(
    capsys: pytest.CaptureFixture[str], kernel: Kernel, store: Path, repository: Path, body: Path
) -> dict:
    argv = ["checkpoint", "--label", LABEL, "--body", str(body), "--source", str(FIXTURE), "--store", str(store)]
    code, compiled = run(capsys, argv, KernelCounter(kernel).opener(), repository)
    assert code == 0, compiled
    return compiled


def read_back(store_dir: Path, kernel: Kernel) -> tuple[Graph, dict[str, RecordState], dict[str, str]]:
    with api.open_store(store_dir, kernel) as store:
        view = api.accepted_view(store)
        units = {unit for position in fixture_records() for unit in units_at(view, position)}
        states = {str(unit): store.state(str(unit)).state for unit in units}
        texts = {str(unit): stored_text(store, unit) for unit in units}
    return view, states, texts


def model_calls_of(view: Graph, unit: URIRef) -> set:
    return {activity for activity in view.objects(unit, OM.recordOf) if (activity, RDF.type, OM.ModelCall) in view}


def tool_executions(view: Graph) -> set:
    return set(view.subjects(RDF.type, OM.ToolExecution))


def question_executions(view: Graph, call: object) -> set:
    return {
        execution
        for execution in view.subjects(PROV.wasInformedBy, call)
        if (execution, RDF.type, OM.ToolExecution) in view
        and set(view.objects(execution, OM.toolName)) == {Literal(QUESTION_TOOL)}
    }


def assert_model_unit(view: Graph, states: dict[str, RecordState], unit: URIRef, model: str) -> None:
    assert states[str(unit)] is RecordState.ACCEPTED, unit
    assert set(view.objects(unit, OM.channel)) == {OM.modelChannel}, unit
    assert set(view.objects(unit, OM.form)) == {OM.modelOutputForm}, unit
    calls = model_calls_of(view, unit)
    assert len(calls) == 1, (unit, calls)
    assert {name for call in calls for name in view.objects(call, OM.modelName)} == {Literal(model)}, unit
    assert set(view.objects(unit, PROV.wasAttributedTo)) == set(), unit


def fixture_nodes(view: Graph) -> tuple[set[URIRef], int, int]:
    units = {unit for position in fixture_records() for unit in units_at(view, position)}
    activities = {activity for unit in units for activity in view.objects(unit, OM.recordOf)}
    informed = {execution for activity in activities for execution in view.subjects(PROV.wasInformedBy, activity)}
    return units, len(activities), len(informed)


@pytest.fixture
def body(tmp_path: Path) -> Path:
    path = tmp_path / "body.md"
    path.write_text(BODY, encoding="utf-8")
    return path


def test_fixture_should_hold_every_case_the_question_tool_use_tests_read() -> None:
    records = fixture_records()
    lines = raw_lines()
    questions = question_inputs(records)
    assert questions
    for position, tool_input in questions.items():
        assert compact(tool_input) in lines[position], position
    assert set(replies_to_questions(records).values()) == set(questions)
    assert any(
        record.get("userFeedback") for position, record in records.items() if position in replies_to_questions(records)
    )
    assert same_call_text_records(records)
    assert other_tool_use_records(records)
    assert end_turn_records(records)


def test_should_leave_each_question_record_as_one_accepted_model_unit_holding_its_compact_tool_use_input(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, states, texts = read_back(store, kernel)
    records = fixture_records()
    lines = raw_lines()
    for position, tool_input in question_inputs(records).items():
        unit = the_unit(view, position)
        assert texts[str(unit)] == compact(tool_input), position
        assert texts[str(unit)] in lines[position], position
        assert_model_unit(view, states, unit, records[position]["message"]["model"])


def test_should_record_one_question_tool_execution_informed_by_the_question_model_call_and_recorded_by_no_unit(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, _, _ = read_back(store, kernel)
    questions = question_inputs(fixture_records())
    executions = set()
    for position in questions:
        calls = model_calls_of(view, the_unit(view, position))
        assert len(calls) == 1, position
        found = question_executions(view, next(iter(calls)))
        assert len(found) == 1, (position, found)
        executions |= found
    assert len(executions) == len(questions)
    named = {
        execution for execution in tool_executions(view) if (execution, OM.toolName, Literal(QUESTION_TOOL)) in view
    }
    assert named == executions
    for execution in executions:
        assert set(view.subjects(OM.recordOf, execution)) == set(), execution


def test_should_link_each_answer_and_rejection_text_by_in_reply_to_to_exactly_its_question_unit(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, _, _ = read_back(store, kernel)
    for reply, question in replies_to_questions(fixture_records()).items():
        unit = the_unit(view, reply)
        assert set(view.objects(unit, AS.inReplyTo)) == {the_unit(view, question)}, reply
        assert set(view.objects(unit, OM.channel)) == {OM.userChannel}, reply
        assert set(view.objects(unit, OM.form)) == {OM.typedForm}, reply
        assert set(view.objects(unit, OM.recordOf)) == set(), reply
        assert set(view.objects(unit, PROV.wasAttributedTo)) == {URIRef(api.STORE_USER_IRI)}, reply


def test_should_leave_each_text_record_of_a_question_model_call_as_one_accepted_verbatim_model_unit(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, states, texts = read_back(store, kernel)
    records = fixture_records()
    for position in same_call_text_records(records):
        unit = the_unit(view, position)
        assert texts[str(unit)] == text_of(records[position]), position
        assert_model_unit(view, states, unit, records[position]["message"]["model"])


def test_should_leave_no_unit_and_no_tool_execution_for_a_tool_use_record_of_another_tool(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, _, _ = read_back(store, kernel)
    recorded = {
        activity for unit in view.subjects(OM.form, OM.toolOutputForm) for activity in view.objects(unit, OM.recordOf)
    }
    informed = {execution for execution in tool_executions(view) if set(view.objects(execution, PROV.wasInformedBy))}
    for position, names in other_tool_use_records(fixture_records()).items():
        assert units_at(view, position) == set(), position
        for name in names:
            unrecorded = {
                execution
                for execution in tool_executions(view) - recorded
                if (execution, OM.toolName, Literal(name)) in view
            }
            assert unrecorded == set(), (position, name)
            assert {execution for execution in informed if (execution, OM.toolName, Literal(name)) in view} == set()


def test_should_add_no_unit_and_no_node_when_the_same_checkpoint_with_source_runs_again(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view_before, _, texts_before = read_back(store, kernel)
    again = checkpoint_with_source(capsys, kernel, store, repository, body)
    view_after, _, texts_after = read_back(store, kernel)
    assert again["ingested"]["staged"] == []
    assert texts_after == texts_before
    assert fixture_nodes(view_after) == fixture_nodes(view_before)
    records = fixture_records()
    for position in list(question_inputs(records)) + list(same_call_text_records(records)):
        assert units_at(view_after, position) == units_at(view_before, position) == {the_unit(view_after, position)}


def test_should_keep_each_end_turn_record_as_one_accepted_verbatim_model_unit_informing_no_tool_execution(
    tmp_path: Path, repository: Path, kernel: Kernel, body: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with_source(capsys, kernel, store, repository, body)
    view, states, texts = read_back(store, kernel)
    records = fixture_records()
    for position, text in end_turn_records(records).items():
        unit = the_unit(view, position)
        assert texts[str(unit)] == text, position
        assert_model_unit(view, states, unit, records[position]["message"]["model"])
        for call in model_calls_of(view, unit):
            assert set(view.subjects(PROV.wasInformedBy, call)) == set(), position
