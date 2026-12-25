import datetime
import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from vartari.adapters import SourceError, SourceRead, SourceUnit
from vartari.kernel.tbox import OM

SOURCE_SYSTEM = "claude-code"
CONTAINER_KIND = "session-transcript"
END_TURN = "end_turn"
TOOL_USE = "tool_use"
FILE_READ_TOOL = "Read"
QUESTION_TOOL = "AskUserQuestion"
USER_REJECTED = "user-rejected"
HUMAN = "human"
SDK_SOURCE = "sdk"
HUMAN_STAMPED_SOURCES = frozenset({"typed", "queued", SDK_SOURCE})
UNATTRIBUTED_KINDS = frozenset({None, "unclassified"})
SUGGESTION_ACCEPTED = "suggestion_accepted"
COMMAND_MESSAGE = "<command-message>"
STACKED_ORIGINAL_INPUT = "stackedOriginalInput"
CONFIRMATION_ACT = str(OM.confirmationActForm)
NON_HUMAN_SOURCES = frozenset({"system"})
NON_HUMAN_PREFIXES = (
    "Another Claude session sent a message:",
    "<command-name>",
    "<local-command-stdout>",
    "[Request interrupted by user",
)
HARNESS_BLOCK_PREFIXES = (*NON_HUMAN_PREFIXES, "<system-reminder>")
QUEUED_COMMAND = "queued_command"
PROMPT_MODE = "prompt"
MESSAGE_TYPES = frozenset({"user", "assistant", "attachment"})
MODEL_CHANNEL = "model"
USER_CHANNEL = "user"
XSD_DATE_TIME = re.compile(
    r"(?P<year>-?[0-9]{4,})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
    r"T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]+)?(Z|[+-]((0[0-9]|1[0-3]):[0-5][0-9]|14:00))?"
)


@dataclass
class Reading:
    file_reads: set[str] = field(default_factory=set)
    questions: set[str] = field(default_factory=set)
    question_calls: set[str] = field(default_factory=set)
    stacked_prompts: set[object] = field(default_factory=set)
    unclassified: list[str] = field(default_factory=list)
    directories: set[str] = field(default_factory=set)


def complete_lines(path: Path) -> bytes:
    data = path.read_bytes()
    return data[: data.rfind(b"\n") + 1]


def blocks_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    texts = [block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text"]
    if not all(isinstance(text, str) for text in texts):
        raise SourceError("a text block holds no string")
    return "".join(texts)


def date_time(value: object) -> str:
    matched = XSD_DATE_TIME.fullmatch(value) if isinstance(value, str) else None
    try:
        if matched is None:
            raise ValueError("not an xsd:dateTime lexical form")
        datetime.date(int(matched["year"]), int(matched["month"]), int(matched["day"]))
    except ValueError as error:
        raise SourceError(f"the time {value!r} is not an xsd:dateTime: {error}") from error
    return value


def identifier(record: dict, key: str) -> str:
    value = record[key]
    if not isinstance(value, str):
        raise SourceError(f"the {key} {value!r} is not a string")
    return value


def checked_unit(record: dict, observed_at: object, channel: str, text: str, form: str | None, activity: str | None):
    return SourceUnit(
        identifier(record, "sessionId"),
        identifier(record, "uuid"),
        date_time(observed_at),
        channel,
        text,
        form,
        activity,
    )


def source_unit(
    record: dict, channel: str, text: str, form: str | None = None, activity: str | None = None
) -> SourceUnit | None:
    if not text:
        return None
    return checked_unit(record, record["timestamp"], channel, text, form, activity)


def message_of(record: dict) -> dict:
    message = record.get("message")
    return message if isinstance(message, dict) else {}


def blocks_of(message: dict) -> list[dict]:
    content = message.get("content")
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def model_unit(record: dict, reading: Reading) -> SourceUnit | None:
    message = message_of(record)
    blocks = blocks_of(message)
    tool_uses = [block for block in blocks if block.get("type") == "tool_use"]
    reading.file_reads.update(block["id"] for block in tool_uses if block.get("name") == FILE_READ_TOOL)
    reading.questions.update(block["id"] for block in tool_uses if block.get("name") == QUESTION_TOOL)
    stop_reason = message.get("stop_reason")
    text = blocks_text(message.get("content"))
    if stop_reason == END_TURN:
        return source_unit(record, MODEL_CHANNEL, text, activity=message.get("model"))
    if stop_reason != TOOL_USE:
        return None
    if is_question(tool_uses):
        unit = source_unit(record, MODEL_CHANNEL, compact_input(tool_uses[0]), activity=message.get("model"))
        return None if unit is None else replace(unit, informed_tool=QUESTION_TOOL)
    if message.get("id") in reading.question_calls:
        return source_unit(record, MODEL_CHANNEL, text, activity=message.get("model"))
    return None


def is_question(tool_uses: list[dict]) -> bool:
    return len(tool_uses) == 1 and tool_uses[0].get("name") == QUESTION_TOOL


def compact_input(tool_use: dict) -> str:
    return json.dumps(tool_use.get("input"), ensure_ascii=False, separators=(",", ":"))


def question_calls(records: list[dict]) -> set[str]:
    return {
        message["id"]
        for message in (message_of(record) for record in records if record.get("type") == "assistant")
        if message.get("stop_reason") == TOOL_USE
        and isinstance(message.get("id"), str)
        and is_question([block for block in blocks_of(message) if block.get("type") == "tool_use"])
    }


def file_read_unit(record: dict, reading: Reading) -> SourceUnit | None:
    outputs = [
        blocks_text(block.get("content"))
        for block in blocks_of(message_of(record))
        if block.get("type") == "tool_result" and block.get("tool_use_id") in reading.file_reads
    ]
    return source_unit(record, "tool", "".join(outputs), activity=FILE_READ_TOOL)


def answered_words(record: dict, reading: Reading) -> str | None:
    if record.get("toolDenialKind") == USER_REJECTED:
        feedback = record.get("userFeedback")
        return feedback if isinstance(feedback, str) else None
    answered = any(
        block.get("type") == "tool_result" and block.get("tool_use_id") in reading.questions
        for block in blocks_of(message_of(record))
    )
    result = record.get("toolUseResult")
    answers = result.get("answers") if isinstance(result, dict) else None
    if not answered or not isinstance(answers, dict):
        return None
    if len(answers) != 1 or not all(isinstance(answer, str) for answer in answers.values()):
        reading.unclassified.append(record["uuid"])
        return None
    return next(iter(answers.values()))


def tool_result_unit(record: dict, reading: Reading) -> SourceUnit | None:
    words = answered_words(record, reading)
    if words is None:
        return file_read_unit(record, reading)
    return source_unit(record, "user", words)


def command_unit(record: dict, content: str, reading: Reading) -> SourceUnit | None:
    if record.get("stackedExpansion"):
        return None
    if STACKED_ORIGINAL_INPUT not in record:
        return source_unit(record, "user", content)
    prompt = record.get("promptId")
    if prompt is None:
        reading.unclassified.append(record["uuid"])
        return None
    if prompt in reading.stacked_prompts:
        return None
    reading.stacked_prompts.add(prompt)
    return source_unit(record, "user", record[STACKED_ORIGINAL_INPUT])


def origin_kind(record: dict) -> object:
    origin = record.get("origin")
    return origin.get("kind") if isinstance(origin, dict) else None


def non_human(record: dict, content: str) -> bool:
    prompt_source = record.get("promptSource")
    if prompt_source == SDK_SOURCE:
        return origin_kind(record) not in UNATTRIBUTED_KINDS
    if prompt_source in NON_HUMAN_SOURCES:
        return True
    return prompt_source is None and origin_kind(record) is None and content.startswith(NON_HUMAN_PREFIXES)


def own_text(block: object) -> str | None:
    if not isinstance(block, dict) or block.get("type") != "text":
        return None
    text = block.get("text")
    if not isinstance(text, str) or text.lstrip().startswith(HARNESS_BLOCK_PREFIXES):
        return None
    return text


def human_text(content: str | list) -> tuple[str, bool]:
    if isinstance(content, str):
        return content, True
    parts = [own_text(block) for block in content]
    return "".join(part for part in parts if part is not None), None not in parts


def user_unit(record: dict, reading: Reading) -> SourceUnit | None:
    message = message_of(record)
    blocks = blocks_of(message)
    if any(block.get("type") == "tool_result" for block in blocks):
        if any(block.get("type") != "tool_result" for block in blocks):
            reading.unclassified.append(record["uuid"])
        return tool_result_unit(record, reading)
    if record.get("isMeta"):
        return None
    content = message.get("content")
    if not isinstance(content, (str, list)):
        reading.unclassified.append(record["uuid"])
        return None
    if origin_kind(record) == HUMAN:
        text, whole = human_text(content)
        if not whole:
            reading.unclassified.append(record["uuid"])
        return human_unit(record, text, reading)
    if not non_human(record, blocks_text(content)):
        reading.unclassified.append(record["uuid"])
    return None


def human_unit(record: dict, content: str, reading: Reading) -> SourceUnit | None:
    prompt_source = record.get("promptSource")
    if prompt_source in HUMAN_STAMPED_SOURCES:
        return source_unit(record, "user", content)
    if prompt_source == SUGGESTION_ACCEPTED:
        return source_unit(record, "user", content, form=CONFIRMATION_ACT)
    if prompt_source is None and content.startswith(COMMAND_MESSAGE):
        return command_unit(record, content, reading)
    reading.unclassified.append(record["uuid"])
    return None


def queued_human_unit(record: dict, reading: Reading) -> SourceUnit | None:
    attachment = record.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != QUEUED_COMMAND:
        return None
    if attachment.get("commandMode") != PROMPT_MODE:
        return None
    prompt = attachment.get("prompt")
    if origin_kind(attachment) in tuple(UNATTRIBUTED_KINDS):
        if prompt not in ("", []) and not blocks_text(prompt).startswith(NON_HUMAN_PREFIXES):
            reading.unclassified.append(record["uuid"])
        return None
    if origin_kind(attachment) != HUMAN or attachment.get("humanTurn") is not True:
        return None
    if not isinstance(prompt, (str, list)):
        reading.unclassified.append(record["uuid"])
        return None
    text, whole = human_text(prompt)
    if not whole:
        reading.unclassified.append(record["uuid"])
    if not text:
        return None
    return checked_unit(record, attachment["timestamp"], "user", text, None, None)


def record_unit(record: dict, reading: Reading) -> SourceUnit | None:
    if isinstance(record.get("cwd"), str):
        reading.directories.add(record["cwd"])
    if record.get("type") == "assistant":
        return model_unit(record, reading)
    if record.get("type") == "user":
        return user_unit(record, reading)
    if record.get("type") == "attachment":
        return queued_human_unit(record, reading)
    return None


def parsed_record(number: int, line: str) -> dict:
    try:
        record = json.loads(line)
    except ValueError as error:
        raise SourceError(f"line {number}: not a JSON record: {error}") from error
    if not isinstance(record, dict):
        raise SourceError(f"line {number}: not a JSON object")
    return record


def line_unit(number: int, record: dict, reading: Reading) -> SourceUnit | None:
    try:
        return record_unit(record, reading)
    except KeyError as error:
        raise SourceError(f"line {number}: the record lacks {error}") from error
    except SourceError as error:
        raise SourceError(f"line {number}: {error}") from error


def by_uuid(records: list[dict]) -> dict[str, dict]:
    return {record["uuid"]: record for record in records if isinstance(record.get("uuid"), str)}


def parent_message(record: dict, records: dict[str, dict]) -> dict | None:
    seen: set[str] = set()
    parent_id = record.get("parentUuid")
    while isinstance(parent_id, str) and parent_id in records and parent_id not in seen:
        seen.add(parent_id)
        parent = records[parent_id]
        if parent.get("type") in MESSAGE_TYPES:
            return parent
        parent_id = parent.get("parentUuid")
    return None


def replying(unit: SourceUnit, record: dict, records: dict[str, dict], model_positions: set[str]) -> SourceUnit:
    if unit.channel != USER_CHANNEL or unit.form is not None:
        return unit
    parent = parent_message(record, records)
    if parent is None or parent["uuid"] not in model_positions:
        return unit
    return replace(unit, replies_to=parent["uuid"])


def read(path: Path) -> SourceRead:
    return read_complete(complete_lines(path))


def read_complete(complete: bytes) -> SourceRead:
    records = [
        (number, parsed_record(number, line))
        for number, line in enumerate(complete.decode("utf-8").split("\n"), start=1)
        if line.strip()
    ]
    reading = Reading(question_calls=question_calls([record for _, record in records]))
    read_units = [(record, line_unit(number, record, reading)) for number, record in records]
    found = [(record, unit) for record, unit in read_units if unit is not None]
    indexed = by_uuid([record for _, record in records])
    model_positions = {unit.position for _, unit in found if unit.channel == MODEL_CHANNEL}
    return SourceRead(
        SOURCE_SYSTEM,
        CONTAINER_KIND,
        f"sha256:{hashlib.sha256(complete).hexdigest()}",
        tuple(replying(unit, record, indexed, model_positions) for record, unit in found),
        tuple(dict.fromkeys(reading.unclassified)),
        tuple(sorted(reading.directories)),
    )
