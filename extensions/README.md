# Input log

A coding agent's session file may not say who wrote a message. Pi stores typed text, text that an extension sent and an expanded skill in the same way. The input log states the source of each input, so that vartari can save what came from the person and leave the rest.

## Who writes and who reads it

`VARTARI_INPUT_LOG` names a folder by its absolute path. When it is not set, nothing is written and nothing is read.

- [pi-input-log.js](pi-input-log.js) is an extension for Pi. It appends one line for each input to `«folder»/«session id».jsonl`. It creates the folder and the file when they are missing, readable by their owner only. It writes nothing for a session that Pi does not save, and nothing in print and JSON mode, such as `pi -p`.
- `vartari checkpoint --source` and `vartari replay` read that file when the source is the Pi session file with the same session id. The log is never read without its session file.

## Format, version 1

The file is JSON Lines: one JSON object on each line, in UTF-8. The writer only appends.

| Field | Value |
| --- | --- |
| `version` | The number `1`. A reader refuses a file that holds another version. |
| `session` | The session id, as the session file states it. |
| `time` | When the input arrived, in ISO 8601 with an offset. The Pi extension writes UTC, marked `Z`. A reader accepts any offset and refuses a time without one. |
| `source` | Where the input came from, as the agent states it. Pi states `interactive`, `rpc` or `extension`. |
| `text` | The input before the agent expands a skill or a template. An extension that Pi runs earlier can already have changed it. |

```json
{"version":1,"session":"01a2ac27-4a33-70c7-a8ea-7f3776b4f649","time":"2026-12-25T07:43:05.861Z","source":"interactive","text":"From now on, never retry a request more than three times."}
```

## What vartari does with it

An input of source `interactive` becomes a unit on the user channel, with the text and the time of the log. An input of any other source is not saved.

The unit is linked as a reply to a reply of the model when the session file shows it: the first user message stored after the input directly follows that reply, the input arrived after the reply was stored, and no other logged input could be that message. A summary or a change of settings in between does not count. Otherwise the unit has no link.

`interactive` is what Pi states, and it is not proof of a person. A program that types into the screen of Pi gets it too. Pi also states it for `pi -p`, where a script or the model itself can pass the prompt. The extension therefore writes nothing there, and a prompt given with `pi -p` is not saved as the words of the user. Two cases remain in the screen of Pi, and both are saved as typed:

- A prompt given on the command line, such as `pi "fix this"`, whoever started Pi. With `pi @notes.md "fix this"` it holds the text of the file too.
- A text that Pi puts back into the editor and that the person sends again. It can be a waiting message of an extension.
