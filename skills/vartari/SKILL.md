---
name: vartari
description: Personal memory engine on the vartari command line for any coding agent, read and written through its ontology. Use at the start of work in a repository (resume the label, then ask with a typed query before reading files), after every user turn (stage the dialogue act of the user's words and what the TBox can state with vartari note; vartari checkpoint --source ingests the words themselves where vartari can read the session file of the agent), when the user confirms a proposal, and when the user asks to save or hand off session state (vartari checkpoint compiles, verifies, validates and persists).
metadata:
  argument-hint: "[resume --label L | query SPARQL | note --text TEXT --channel user --responds-to UNIT | note FILE.ttl | note --unstage ENTRY_IRI | checkpoint --label L --body FILE --source TRANSCRIPT | reingest | validate | audit [IRI] | export FILE]"
---

# vartari: ask by typed query, write through the gate

`vartari` on PATH is an editable install of the engine
(`uv tool install --editable «worktree»/engine`). Every command prints JSON;
an unknown option or a missing required one prints usage text instead. Both
that and a refused combination of options exit `2`.
Exit codes: `0` accepted or done, `1` not accepted, `2` refused input,
`3` emergency brake (the ontology does not parse, or the chain or the
accepted view failed its check).

`vartari validate` and `vartari repair-orca-prompts` report an accepted view
that does not conform with exit `1`, not `3`. Exit `0` does not
prove an intact chain: `resume`, `query`, `validate` and `propose_records` can
end with it on a broken one. To check the chain, run `vartari audit` and read
`ok` under `verify`, not the exit code. A damaged store can also end a command
with exit `2` or a traceback: stop writing and report it.

## When each check runs (the compiler analogy)

| Moment | Command | Checks | Cost |
|---|---|---|---|
| Every user turn | `vartari note` | lexical: IRI shape, and the channel and non-empty text of a confirmation act; Turtle parses and splits into records | no reasoner, no ledger write; the note is durable at once |
| An explicit save (compile) | `vartari checkpoint` | the units of the `--source` session file ingested verbatim first, without the gate, then every staged note through the gate (SHACL and OWL 2 DL), one batch per session of text units and one per Turtle block; then the chain hash check, and SHACL over the whole accepted view unless a recorded full validation with the same ontology and engine conformed | seconds |
| Session start | `vartari resume` | reads the newest checkpoints by typed query | read only |
| After a held unit | `vartari reingest` | each held unit's bytes through the gate as a new unit, bytes already accepted skipped; then the same chain check as `checkpoint`, and its view check when a unit was written | seconds per unit; writes only when a unit is proposed |

Errors are contained like compile errors: a rejected or timed-out block stays
staged with its reasons and the other blocks still compile (exit `1`); fix
the staged Turtle and run `checkpoint` again. A broken chain or a
non-conforming accepted view is an emergency brake (exit `3`): stop writing
and report it to the user.

## Read: a typed query through the ontology

```shell
vartari query '«SPARQL that selects ?assertion, ?annotation or ?unit»'
```

- Select exactly one of `?assertion`, `?annotation`, `?unit`; rows come back
  under `assertions`, `annotations` or `units`. Only accepted records answer.
- The query runs over the TBox and OWL RL entailments, so ask for the class
  and let the reasoner add its subclasses: a query for `om:Inform` also
  answers `om:Disagreement` acts. Never spell out a subclass path.
- A communicative function is the OWL class named by its ISO 24617-2 name:

```sparql
PREFIX om: <https://w3id.org/vartari/ontology#>
SELECT ?annotation WHERE { ?annotation om:dialogueAct ?act . ?act a om:Instruct . }
```

- Proposals accepted by a confirmation act (step 4 below). It does not answer
  a typed reply read as `om:AcceptSuggestion`:

```sparql
PREFIX om: <https://w3id.org/vartari/ontology#>
SELECT ?unit WHERE { ?unit om:form om:confirmationActForm ; om:respondsTo ?p . ?p om:channel om:modelChannel . }
```

- There is no text search in the kernel. The command line still has a lexical
  `vartari search`; no task or answer uses it. A question no typed query can
  answer is a measured miss: tell the user which vocabulary is missing.

## Stage after each user turn

1. How the user's words get in depends on the agent. Where `--source` takes
   them, never stage them with `--text` as well: a `--text` copy is not
   verbatim, carries the note time unless `--observed-at` gives another, and
   has no `as:inReplyTo`. With Claude Code `--text` stays only for the
   confirmation act of step 4. With Pi it is never used.
   - **Claude Code**: `vartari checkpoint --source` ingests
     the session transcript verbatim: the user's typed, queued, accepted and
     slash-command prompts, the answer to an `AskUserQuestion` (from
     `toolUseResult.answers`), the text typed when rejecting a tool call
     (`userFeedback`), the model text of each `end_turn` record, each
     `AskUserQuestion` record as one model unit whose text is its tool-use
     input in compact JSON, with one `om:ToolExecution` named
     `AskUserQuestion` informed by that unit's `om:ModelCall`, and the text
     records sharing a question record's `message.id`. A user unit carries
     `as:inReplyTo` the model unit of the nearest message record on its
     `parentUuid` chain, so an answer to an `AskUserQuestion`, or
     the text rejecting one, replies to its question. An accepted suggestion prompt is stored without a description, so
     no typed query finds it, it has no `as:inReplyTo` and it cannot be annotated
     by its position. The output of each `Read` tool call is ingested too, as a unit
     of the external channel. Still not ingested (measured misses): model text
     in records that end in a call of another tool or in a stop sequence; an
     answer record holding several answers, and a prompt whose human origin the
     transcript does not state (both left unclassified; for Orca chats
     `vartari repair-orca-prompts` ingests the prompts that a snapshot of Orca's
     journal marks as typed, as described below). A question unit and
     a text unit of the same call record separate `om:ModelCall` nodes.
     `vartari repair-orca-prompts` makes a user unit (case `a` in its output)
     only of a prompt without a mail prefix whose journal rows have the origin
     `client`, the source kind `user` or none, and the `typedBy` value `host`
     (the desktop window) or `device` (a paired device). Such a prompt is
     case `g` and stays unclassified when its `typedBy` value is `agent`,
     another value or missing. A launch prompt written by a program is an
     example. A snapshot with a row that lacks the `typed_by` key is refused:
     take a new one from the folder `engine` with
     `uv run --locked python -m tools.orca_journal_snapshot --transcript «session file» --snapshot «new file»`.
     Limits: `typedBy` is internal to Orca and undocumented, so an Orca
     release can change it. A prompt that a person types as the first message
     when creating a chat has no value and stays unclassified. `device` rests
     on the client not declaring itself an agent, so a program that does not
     declare itself counts as a person.
   - **Pi**: `vartari checkpoint --source "$PI_SESSION_FILE"` ingests the
     model text of each reply that ends a turn, from every branch of the
     session. Pi sets that variable for the commands of its `bash` tool. The
     session file does not say who wrote a user-role message, so each one is
     listed under `unclassified` and is not saved. What the user typed comes
     from the input log, which `extensions/pi-input-log.js` writes when
     `VARTARI_INPUT_LOG` names a folder, except in print and JSON mode
     (`pi -p`): each input that Pi states as `interactive` becomes a user unit at
     the position `input:«line»:«time»`. It carries `as:inReplyTo` the reply
     it follows when the session file shows that, and none when it was queued
     while the model was still answering. When the
     file `$VARTARI_INPUT_LOG/$PI_SESSION_ID.jsonl` does not exist, no word of
     the user is saved: tell the user once. Do not stage the words with
     `--text` instead, because a script or another agent can have sent them.
     When `PI_SESSION_FILE` is empty, Pi keeps no session file: leave out
     `--source`. Not ingested: tool results, commands run with `!`, summaries and
     messages of extensions.
   - **Any other agent**: vartari cannot read its session file. After each user
     turn, write the user's exact words to a file with your file tool and
     stage them with `vartari note --channel user --text="$(cat «words.txt»)"`.
     Never put other words on that channel, such as a message that a script or
     another agent sent, and never type the words into the
     command: the shell runs backticks and `$(…)` in them, or stops at an
     apostrophe. `note` prints the IRI of the unit under `staged`.
   An annotation names the unit's IRI. A unit of `--source` gets its IRI only
   when it is ingested: run `vartari checkpoint --source` first, then find the
   unit by the identifier of its record (the uuid in a Claude Code transcript,
   the entry id or `input:«line»:«time»` for Pi) with a typed query on its
   `om:sourceCoordinates` / `om:positionInContainer`.
2. One dialogue-act annotation per communicative function the unit carries,
   as Turtle (`vartari note «file.ttl»`, one block per unit):

```turtle
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

<urn:uuid:«new»> a om:DiscourseAnnotation ;
    om:annotates <«user unit IRI»> ;
    om:dialogueAct [ a om:Instruct ] ;
    om:dimension om:taskDimension ;
    om:channel om:modelChannel ;
    om:contentAddress "sha256:«hash of the reading»" ;
    om:ingestionTime "«local ISO 8601 time»"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "«model»" ] .
```

   - The act is a blank node typed by its function class: `om:Inform`,
     `om:Instruct`, `om:Disagreement` (a subclass of `om:Inform`) or
     `om:AcceptSuggestion`, never the class itself as the value. A function
     with no class is a measured miss.
   - An `om:AcceptSuggestion` names the accepted model unit with
     `om:functionalDependence`. `--act` does not write that triple, so stage
     this act as Turtle.
   - The annotation is the model's reading of the unit, on the model channel,
     with no quote. Annotate human units only; model output carries no act.
   - A question becomes a typed query, never an assertion.
   - Prefer `vartari note --annotates «unit IRI» --act «Class» --model «model»`
     (repeat `--act` per function): the engine writes the annotation. Give no
     `om:promptVersion`: an agent has no versioned prompt, and the shapes ask
     for one only on an annotation that carries a confidence value.
3. Assertions, only where the TBox has the vocabulary: an
   `om:RelationshipSituation` whose `om:relationshipType` is an
   `om:RelationshipType` of the TBox, with `prov:wasDerivedFrom` the unit IRI
   itself, never an annotation. State no `om:channel`: the read path derives
   it from the source units, capped at the model channel. When the TBox has
   no fitting relation, write none and report the missing vocabulary; never
   coin a term the user did not approve.
   A participant's `rdf:type` triple may stand in the same block: it joins
   every record of the block that names the participant, so two versions
   of one assertion share one block and one type triple. Any other triple
   about a participant is refused.
4. The user's confirmation act (not with Pi: a typed approval is already in the
   input log, so read that unit as `om:AcceptSuggestion` in step 2, and without
   such a unit the claim stays on the model channel. With an agent that stages
   the words itself, this note replaces the one of step 1): when the user approves a model proposal,
   write the user's own words to a file and stage them with
   `vartari note --text="$(cat «words.txt»)" --channel user --responds-to «model unit IRI» --session «id»`. A new version of an
   assertion reaches the user channel only when it is derived from such an
   act, or from a typed reply that step 2 reads as `om:AcceptSuggestion` of
   the model unit it replies to, and the earlier version was derived from
   that model unit. Only the confirmation act authorizes an action.

- A note staged by mistake is unstaged with `vartari note --unstage «entry IRI»`,
  the `iri` of the entry as `vartari resume` lists it under `journal` (for a
  Turtle block, the block IRI that `note` printed under `block`). The entry
  file moves from `«store»/journal/` to `«store»/discarded/`, bytes unchanged,
  and the next checkpoint skips it. Exit `2` with `error`, nothing moved: the
  IRI names no staged entry (an unknown or an already discarded one), or a
  file of the same name already sits in `discarded/` (a move never overwrites).
  To restore, move the file back by hand: `mv -n «store»/discarded/«file» «store»/journal/`
  (there is no `--restage`). An erasure of the record also moves its copy in
  `discarded/` to the system Trash.
- `vartari propose_records` gates one batch of records at once; use it only
  when a record must be accepted before the next checkpoint.

## Checkpoint

A label names one work thread. A session checkpoints and resumes under the
label of its own work thread, never another session's.

`vartari checkpoint` writes one checkpoint: the `--body` text (a file, or `-`
for standard input) and the `--source` session file:

```shell
vartari checkpoint --label «label» --body «body.md» --session «id» --source «session.jsonl»
```

- `--source` is the session's Claude Code transcript or Pi session file (JSONL),
  recognised from its first record. Leave it out for any other agent. Its units are
  ingested verbatim, in their own transaction, before the staged notes
  compile, and a rerun adds no duplicate unit.
- Verbatim is defined on Unicode code points: a unit holds the same sequence
  of code points as its source, except that each surrogate code point
  (U+D800 to U+DFFF) that is not part of a pair is replaced by U+FFFD, as the
  WHATWG Infra Standard converts a string into a scalar value string
  (https://infra.spec.whatwg.org/). A pair stands within one string of the
  source: halves in two text blocks are both unpaired. Such a code point
  arises when a program cuts a string between the two halves of a pair.
- The same rule holds for `--body` and for the `--text` of `note` and
  `propose_records`. There it also applies to bytes that are not UTF-8 in an
  argument, and in standard input where the locale lets them through: each
  such byte becomes U+FFFD, so encode the words as UTF-8 first. A `--body`
  file that is not UTF-8 is refused.
- In the output, `replaced` lists each changed text with `record`, the IRI of
  its unit, and `code_points`, the number replaced. A command that stops with
  an `error` lists none, though the text can already be stored. For
  `--source` it stands under `ingested`, each item also has the `position` of
  the record, and a rerun on the same file lists the same items.
  `repair-orca-prompts` prints the same items at the top level. The key is
  absent when nothing was replaced.
- The body becomes one model-channel unit in a container of kind
  `checkpoint` named by the label; checkpoints under one label accumulate.
  A rejected or timed-out body is not staged: the gate holds it for
  re-ingestion, `resume` lists its IRI under `held`, and
  `checkpoint_block.reasons` says why.
- Exit `0`: every staged note and the body were accepted, the chain verifies
  and the accepted view conforms. Exit `1`: read `blocks[].reasons` and the
  staged `journal`, fix, rerun. Exit `3`: stop and report; when the
  output names `file` and `line`, the ontology does not parse: fix that
  line, run `bash ontology/validate.sh`, then rerun.
- `user_units` counts the accepted user-channel units, by typed query over
  the accepted view: `total`, `no_annotation` (no `om:annotates` names the
  unit) and `no_derived_assertion` (no assertion has `prov:wasDerivedFrom`
  the unit); with `--source`, `sessions` gives the same counts per
  `container_identifier` of the session. Report only: the exit code does
  not depend on them, since units ingested by this checkpoint carry no
  annotation yet.
- Resume a label at session start with `vartari resume --label «label»`:
  checkpoints newest first with their text, the staged notes, and the IRIs
  of the held layer-1 units. A held unit whose bytes are accepted in another
  unit is not listed.

## Re-ingest held units

```shell
vartari reingest [--time-limit «seconds per unit»]
```

- Proposes the bytes of each held unit as a new unit through the gate, with
  the held unit's description pointed at the new unit and a fresh ingestion
  time. A held unit whose bytes are already accepted in another unit is
  skipped: it is reported with that unit and nothing is written. The held
  unit stays in the chain and in `audit`. A layer-1 unit is never rejected:
  each unit is first checked on a throwaway copy of the store, and one the
  gate fails or times out stays held as it is, with nothing written to the
  chain for the failed retry. Only a unit that passes on the copy is written
  to the store.
- Output: `counts` (`held_before`, `accepted`, `skipped`, `still_held`), the
  three lists with unit IRIs only, `verify` and `validate`.
- Exit `0`: no held unit remains unresolved. Exit `1`: some unit is still held,
  read `still_held[].reasons` (when `unit` is null, nothing was written). Exit `3`: stop and report. A run after an
  all-accepted run writes nothing.

## Replay a plan durably

```shell
vartari replay «plan.json»
vartari replay --status
```

- The plan is a JSON object with a `steps` list, run in order as one DBOS
  workflow whose id is `replay-` and the SHA-256 of the resolved plan. Each
  step is one existing operation: `{"ingest": «transcript», "sha256":
  «hex», "label": «label»}` (a `checkpoint --source`),
  `{"stage": «file.ttl»}` (a `note`), or `{"compile": «body.md»,
  "label": «label», "session": «id»}` (a `checkpoint --body`). Paths are
  relative to the plan file.
- Workflow state lives in `«store»/durable/dbos.sqlite`, apart from the
  ledger and the index. Running the same plan again after a crash resumes
  at the first unfinished step; a step first checks what the store already
  holds and reports `skipped` instead of writing twice. A finished plan
  writes nothing when run again.
- A locked store or a gate timeout is retried with exponential back-off; a
  rejection fails the workflow with its reasons, and a rerun reports the
  same failure without retrying: unstage the block with
  `vartari note --unstage` and run a corrected plan. A plan that failed for
  another reason, such as used-up retries, runs again on a rerun, as a new
  workflow whose id ends in `-retry-` and a number.
- A run first finishes every interrupted replay of the store and lists those
  of other plans under `recovered`. Read their `status`: the exit code speaks
  for the plan asked for only.
- An ingest step that replaced unpaired surrogate code points lists them
  under `replaced`, as `checkpoint --source` does. When the gate rejects such
  a step, `error.reasons` gives the position and the number instead, and when
  the gate times out, the `error` of each retried attempt does.
- `--status` lists every replay workflow with each step's state
  (`pending`, `running`, `retried`, `succeeded`, `failed`), its attempts (`retried`,
  `failed`, `succeeded`) and the waits between them.
- Exit `0`: the workflow succeeded. Exit `1`: it failed, read
  `error.reasons`, and when it is empty `error.message` and the attempts
  under `steps`. Exit `2`: the plan was refused before anything ran,
  or another replay is running on the store.
  Exit `3`: stop and report.

## Inspect

```shell
vartari audit [«record IRI»]
```

Shows chain entries, derived states and the chain verification.

```shell
vartari validate
```

Validates the whole accepted view against the shapes (exit `1` when it does not
conform) and records the run in the store.

## Export

```shell
vartari export «new file.json»
```

- Not a backup: the file holds accepted records and their chain entries only,
  not held, pending, rejected or retracted records and not the full chain, and
  it cannot restore a store. Back up the store directory with `cp -R`.
- Writes JSON: `tip` (`seq` and `hash` of the chain head), `records` (each
  record in the accepted state with `iri`, `kind`, `content` and
  `descriptions`, the N-Triples graphs of a text unit, empty for other kinds)
  and `entries` (every chain entry that names one of those records).
- `index.db` is neither read nor written, and the ledger and head keep their
  bytes. It takes the writer lock, so it creates `ledger.lock` when absent and
  fails while another process holds the store. SQLite may leave an empty
  `ledger.db-wal` and a `ledger.db-shm`.
- Never overwrites a file and leaves none behind when the write fails. It
  refuses a target inside the store and a ledger it cannot read (exit `2`).
  A chain that does not verify writes nothing (exit `3`).
- The file holds the user's and the model's words verbatim and is readable by
  the owner only, and its `descriptions` name the repository path each record
  was written from: never commit it.
- Not a backup, and the engine has no import: the content of a record in any
  other state is left out, as are entries naming no accepted record and
  staged notes, so the chain cannot be rebuilt or verified from
  the file alone. A chain entry of another record still appears when it names
  an accepted one.

## Store

`--store «dir»`, else `$VARTARI_STORE`; with neither, every command is refused
with a JSON `error` and exit `2`. There is no default store: the user names it with
`$VARTARI_STORE` in the environment the agent runs in. When it is not set, ask the
user which store to use and never choose a path.
Tests get a scratch store from `engine/tests/conftest.py`; smoke runs pass a
scratch `--store`.
