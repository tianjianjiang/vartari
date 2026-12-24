import json
from pathlib import Path

import pytest

from vartari.adapters import SourceError
from vartari.adapters.claude_code import read

SESSION = "session-1"


def record(uuid: str, content: object, **fields: object) -> dict[str, object]:
    return {
        "type": "user",
        "sessionId": SESSION,
        "uuid": uuid,
        "timestamp": "2026-11-05T10:00:00.000Z",
        "message": {"role": "user", "content": content},
        **fields,
    }


def transcript(tmp_path: Path, lines: list[str]) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def records_file(tmp_path: Path, records: list[dict[str, object]]) -> Path:
    return transcript(tmp_path, [json.dumps(item) for item in records])


def test_should_count_a_string_record_that_no_listed_class_covers_as_unclassified(tmp_path: Path) -> None:
    source = read(
        records_file(
            tmp_path,
            [
                record("other-kind", "typed text", origin={"kind": "user"}, promptSource="typed"),
                record("no-origin", "typed text", promptSource="typed"),
                record("sdk", "sdk text", promptSource="sdk"),
                record("relay", "Another Claude session sent a message: hi"),
                record("local", "<command-name>/clear</command-name>"),
                record("stdout", "<local-command-stdout>done</local-command-stdout>"),
            ],
        )
    )
    assert source.units == ()
    assert source.unclassified == ("other-kind", "no-origin", "sdk")


def test_should_count_a_stacked_original_input_without_a_prompt_id_as_unclassified(tmp_path: Path) -> None:
    fields = {"origin": {"kind": "human"}, "stackedOriginalInput": "/review"}
    source = read(records_file(tmp_path, [record("first", "<command-message>review</command-message>", **fields)]))
    assert source.units == ()
    assert source.unclassified == ("first",)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("{not json", "line 1: not a JSON record"),
        ("[1, 2]", "line 1: not a JSON object"),
        (json.dumps({"type": "assistant", "message": {"stop_reason": "end_turn", "content": "x"}}), "line 1"),
    ],
)
def test_should_refuse_a_complete_line_that_is_not_a_readable_record(tmp_path: Path, line: str, message: str) -> None:
    with pytest.raises(SourceError, match=message):
        read(transcript(tmp_path, [line]))


IMAGE_BLOCK = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
TYPED_FIELDS = {"origin": {"kind": "human"}, "promptSource": "typed"}


def test_should_ingest_the_text_of_a_typed_message_with_list_content_and_report_its_other_blocks(
    tmp_path: Path,
) -> None:
    content = [{"type": "text", "text": "look at "}, IMAGE_BLOCK, {"type": "text", "text": "this screenshot"}]
    source = read(records_file(tmp_path, [record("typed-image", content, **TYPED_FIELDS)]))
    assert [(unit.position, unit.channel, unit.text) for unit in source.units] == [
        ("typed-image", "user", "look at this screenshot")
    ]
    assert source.unclassified == ("typed-image",)


def test_should_ingest_a_typed_message_whose_list_content_holds_only_text_without_a_report(tmp_path: Path) -> None:
    source = read(records_file(tmp_path, [record("typed-list", [{"type": "text", "text": "hello"}], **TYPED_FIELDS)]))
    assert [(unit.position, unit.text) for unit in source.units] == [("typed-list", "hello")]
    assert source.unclassified == ()


def test_should_report_a_typed_message_whose_list_content_holds_no_text(tmp_path: Path) -> None:
    source = read(records_file(tmp_path, [record("typed-only-image", [IMAGE_BLOCK], **TYPED_FIELDS)]))
    assert source.units == ()
    assert source.unclassified == ("typed-only-image",)


def test_should_leave_an_interrupt_marker_with_list_content_out_without_a_report(tmp_path: Path) -> None:
    content = [{"type": "text", "text": "[Request interrupted by user for tool use]"}]
    source = read(records_file(tmp_path, [record("interrupt", content)]))
    assert source.units == ()
    assert source.unclassified == ()


def test_should_report_a_human_record_with_an_image_and_an_unlisted_prompt_source_once(tmp_path: Path) -> None:
    fields = {"origin": {"kind": "human"}, "promptSource": "unlisted"}
    source = read(records_file(tmp_path, [record("unlisted-image", [IMAGE_BLOCK], **fields)]))
    assert source.units == ()
    assert source.unclassified == ("unlisted-image",)


def test_should_report_a_tool_result_record_that_also_holds_text(tmp_path: Path) -> None:
    content = [{"type": "tool_result", "tool_use_id": "toolu_x", "content": "done"}, {"type": "text", "text": "also"}]
    source = read(records_file(tmp_path, [record("mixed", content, **TYPED_FIELDS)]))
    assert source.units == ()
    assert source.unclassified == ("mixed",)


@pytest.mark.parametrize(
    "harness_text",
    [
        "<system-reminder>\nThe date is 2026-11-05.\n</system-reminder>",
        "\n<system-reminder>The date is 2026-11-05.</system-reminder>",
        "Another Claude session sent a message: hello",
        "[Request interrupted by user]",
    ],
)
def test_should_keep_a_harness_text_block_of_a_typed_message_off_the_user_channel_and_report_it(
    tmp_path: Path, harness_text: str
) -> None:
    content = [{"type": "text", "text": harness_text}, {"type": "text", "text": "my own words"}]
    source = read(records_file(tmp_path, [record("typed-reminder", content, **TYPED_FIELDS)]))
    assert [(unit.position, unit.channel, unit.text) for unit in source.units] == [
        ("typed-reminder", "user", "my own words")
    ]
    assert source.unclassified == ("typed-reminder",)


def test_should_report_a_typed_message_whose_list_content_holds_only_a_harness_block(tmp_path: Path) -> None:
    content = [{"type": "text", "text": "<system-reminder>reminder</system-reminder>"}]
    source = read(records_file(tmp_path, [record("only-reminder", content, **TYPED_FIELDS)]))
    assert source.units == ()
    assert source.unclassified == ("only-reminder",)


def queued_human_prompt(uuid: str, prompt: object) -> dict[str, object]:
    return {
        "type": "attachment",
        "sessionId": SESSION,
        "uuid": uuid,
        "timestamp": "2026-11-05T10:00:06.000Z",
        "attachment": {
            "type": "queued_command",
            "prompt": prompt,
            "commandMode": "prompt",
            "origin": {"kind": "human"},
            "humanTurn": True,
            "timestamp": "2026-11-05T10:00:05.250Z",
        },
    }


def test_should_ingest_a_queued_human_prompt_that_is_a_string(tmp_path: Path) -> None:
    source = read(records_file(tmp_path, [queued_human_prompt("queued-text", "next step please")]))
    assert [(unit.position, unit.channel, unit.text) for unit in source.units] == [
        ("queued-text", "user", "next step please")
    ]
    assert source.unclassified == ()


def test_should_ingest_the_text_of_a_queued_human_prompt_with_list_content(tmp_path: Path) -> None:
    prompt = [{"type": "text", "text": "next step please"}]
    source = read(records_file(tmp_path, [queued_human_prompt("queued-list", prompt)]))
    assert [(unit.position, unit.channel, unit.text) for unit in source.units] == [
        ("queued-list", "user", "next step please")
    ]
    assert source.unclassified == ()


def test_should_ingest_only_the_own_text_of_a_queued_list_prompt_and_report_the_rest(tmp_path: Path) -> None:
    prompt = [
        {"type": "text", "text": "<system-reminder>r</system-reminder>"},
        IMAGE_BLOCK,
        {"type": "text", "text": "go"},
    ]
    source = read(records_file(tmp_path, [queued_human_prompt("queued-mixed", prompt)]))
    assert [(unit.position, unit.channel, unit.text) for unit in source.units] == [("queued-mixed", "user", "go")]
    assert source.unclassified == ("queued-mixed",)


@pytest.mark.parametrize("prompt", [{"text": "x"}, 7, None])
def test_should_report_a_queued_human_prompt_that_is_neither_a_string_nor_a_list(
    tmp_path: Path, prompt: object
) -> None:
    source = read(records_file(tmp_path, [queued_human_prompt("queued-list", prompt)]))
    assert source.units == ()
    assert source.unclassified == ("queued-list",)


def test_should_leave_an_empty_queued_human_prompt_out_without_a_report(tmp_path: Path) -> None:
    source = read(records_file(tmp_path, [queued_human_prompt("queued-empty", "")]))
    assert source.units == ()
    assert source.unclassified == ()


SDK_FIELDS = {"promptSource": "sdk", "turnOrigin": "sdk", "entrypoint": "host-app"}


def test_should_report_an_sdk_prompt_without_an_origin_as_unclassified(tmp_path: Path) -> None:
    source = read(records_file(tmp_path, [record("sdk-no-origin", "please review the plan", **SDK_FIELDS)]))
    assert source.units == ()
    assert source.unclassified == ("sdk-no-origin",)


def test_should_report_an_sdk_prompt_with_list_content_and_no_origin_as_unclassified(tmp_path: Path) -> None:
    content = [{"type": "text", "text": "please review the plan"}]
    source = read(records_file(tmp_path, [record("sdk-list-no-origin", content, **SDK_FIELDS)]))
    assert source.units == ()
    assert source.unclassified == ("sdk-list-no-origin",)


def test_should_ingest_an_sdk_prompt_whose_host_stamped_a_human_origin_as_a_user_unit(tmp_path: Path) -> None:
    fields = {**SDK_FIELDS, "origin": {"kind": "human"}}
    source = read(records_file(tmp_path, [record("sdk-human", "please review the plan", **fields)]))
    assert [(unit.position, unit.channel, unit.text) for unit in source.units] == [
        ("sdk-human", "user", "please review the plan")
    ]
    assert source.unclassified == ()


@pytest.mark.parametrize(
    "fields",
    [
        {"isSynthetic": True},
        {"origin": {"kind": "unclassified"}},
    ],
)
def test_should_report_an_unattributed_sdk_prompt_as_unclassified(tmp_path: Path, fields: dict[str, object]) -> None:
    source = read(records_file(tmp_path, [record("sdk-unattributed", "text", **SDK_FIELDS, **fields)]))
    assert source.units == ()
    assert source.unclassified == ("sdk-unattributed",)


@pytest.mark.parametrize(
    "origin",
    [
        {"kind": "peer", "from": "reviewer"},
        {"kind": "task-notification"},
        {"kind": "coordinator"},
        {"kind": "channel", "server": "chat"},
    ],
)
def test_should_leave_an_sdk_prompt_with_a_non_human_origin_out_without_a_report(
    tmp_path: Path, origin: dict[str, object]
) -> None:
    source = read(records_file(tmp_path, [record("sdk-non-human", "text", **SDK_FIELDS, origin=origin)]))
    assert source.units == ()
    assert source.unclassified == ()


@pytest.mark.parametrize(
    "fields",
    [
        {"promptSource": "system"},
        {"promptSource": "system", "origin": {"kind": "task-notification"}},
        {"promptSource": "system", "turnOrigin": "peer", "isMeta": True, "origin": {"kind": "peer", "from": "x"}},
    ],
)
def test_should_keep_leaving_a_system_prompt_out_without_a_report(tmp_path: Path, fields: dict[str, object]) -> None:
    source = read(records_file(tmp_path, [record("system", "text", **fields)]))
    assert source.units == ()
    assert source.unclassified == ()


def queued_prompt_without_an_origin(prompt: object, **fields: object) -> dict[str, object]:
    queued = queued_human_prompt("queued-no-origin", prompt)
    attachment = {key: value for key, value in queued["attachment"].items() if key not in {"origin", "humanTurn"}}
    return {**queued, "attachment": {**attachment, **fields}}


@pytest.mark.parametrize(
    "queued",
    [
        queued_prompt_without_an_origin("please review the plan"),
        queued_prompt_without_an_origin([{"type": "text", "text": "please review the plan"}]),
        queued_prompt_without_an_origin([{"type": "image", "source": {}}]),
        queued_prompt_without_an_origin("please review the plan", origin={"kind": "unclassified"}),
    ],
    ids=["string", "list with text", "list without text", "origin of the kind unclassified"],
)
def test_should_report_a_queued_mid_turn_prompt_without_a_stated_origin_and_keep_it_off_the_user_channel(
    tmp_path: Path, queued: dict[str, object]
) -> None:
    source = read(records_file(tmp_path, [queued]))
    assert source.units == ()
    assert source.unclassified == ("queued-no-origin",)


@pytest.mark.parametrize(
    "queued",
    [
        queued_prompt_without_an_origin("a task ended", commandMode="task-notification"),
        queued_prompt_without_an_origin("please review the plan", origin={"kind": "peer", "from": "reviewer"}),
        queued_prompt_without_an_origin("Another Claude session sent a message: done"),
        queued_prompt_without_an_origin(""),
    ],
    ids=["no prompt", "non-human origin", "harness text", "empty"],
)
def test_should_leave_a_queued_command_that_no_human_can_have_typed_out_without_a_report(
    tmp_path: Path, queued: dict[str, object]
) -> None:
    source = read(records_file(tmp_path, [queued]))
    assert source.units == ()
    assert source.unclassified == ()
