# vartari

> *"That thong, with which Loki's mouth was sewn together, is called Vartari."*<br>
> <sub>— Snorri Sturluson, *Skáldskaparmál*, tr. Arthur Gilchrist Brodeur (1916)</sub>

<details>
<summary>Why the name</summary>

Loki lost a wager and offered the dwarf his head, "but not the neck." The dwarf sewed his mouth shut instead.

Loki got away because nobody had said where the head ends. Vartari is a thong for AI agents: before anything an agent claims is saved, vartari checks that the claim points to the words it came from, that it does not pass off the agent's guess as something you said, and that it does not contradict the rules already written down. Vartari cannot tell whether those words really mean what the claim says, and where the rules draw no line, it has nothing to hold on to.

</details>

## How it is used

Vartari is a memory engine for coding agents, such as Claude Code and Pi. It keeps what was said and decided in one session so that a later session can read it back.

You do three things once: install vartari, name a store, and give your agent the skill file. From then on the agent runs the commands:

- `vartari resume` when a session starts, to read what earlier sessions saved.
- `vartari note` after your turns, to set aside what it wants to remember.
- `vartari checkpoint` when you ask it to save the work or hand it over.

You do not type these commands in daily use. You talk to your agent as usual, and you read the memory back by asking the agent, or by running `vartari resume` yourself. Vartari does not start on its own, so an agent that does not follow the skill file saves nothing.

## Terms

- **Store**: the folder where vartari keeps everything it saves.
- **Unit**: one piece of text kept word for word, such as one message of yours.
- **Claim**: a statement the agent derives from units, written as data that a program can check.
- **Channel**: where a record comes from: you (the user), the model, a trusted tool, an external source, or the engine itself.
- **Gate**: the check a claim must pass before it is saved. It accepts the claim or gives the reasons why not.
- **Checkpoint**: one save. It sends the waiting notes through the gate and usually adds a short summary of the work.
- **Transcript**: the file in which a coding agent records a session.
- **Label**: the name of one line of work, such as `retry-work`. Checkpoints are saved and read back by label.

## Install

You need macOS or Linux, Git, [uv](https://docs.astral.sh/uv/) and a Java Development Kit (JDK) 21, with `java` and `javac` on your `PATH`.

Install the command from a clone. Keep the clone, because the engine reads the ontology (its vocabulary and rules) from it:

```shell
git clone https://github.com/tianjianjiang/vartari.git
cd vartari
uv tool install --editable ./engine
```

Check the installation with `vartari --version`. If the shell does not find the command, follow the hint about `PATH` that uv printed.

There is no default store. Name one in your shell profile, such as `~/.zshrc` or `~/.bashrc`, then open a new terminal. Vartari creates the folder at first use:

```shell
export VARTARI_STORE="$HOME/.local/share/vartari/memory"
```

An agent started from that terminal passes the variable on to the commands it runs. Without it, a command that needs the store stops with an error, unless it is given `--store`.

## Set up your agent

The file [skills/vartari/SKILL.md](skills/vartari/SKILL.md) tells an agent when to run each command, how to write a claim and what the exit codes mean.

Every recipe adds a few lines to the instruction file of your project. The recipes for Claude Code and Pi also link the skill, and the one for Pi sets up a log of what you type. Replace `retry-work` with a label for your own work.

### Claude Code

From the root of the clone, link the skill into your personal skills folder:

```shell
mkdir -p ~/.claude/skills
ln -s "$PWD/skills/vartari" ~/.claude/skills/vartari
```

Add this to the `CLAUDE.md` of the project you work on:

```markdown
## Memory

Use the vartari skill for memory, with the label `retry-work`.

- When a session starts, run `vartari resume --label retry-work`.
- When I ask you to save or hand over, write a short summary to a file and run `vartari checkpoint --label retry-work --body` with that file and `--source` with the transcript of this session, its JSON Lines (JSONL) file under `~/.claude/projects/`.
```

Start `claude` in that project and work as usual. Say "save a checkpoint" when you want to save.

### Pi

Pi does not look in `.claude/skills`. From the root of the clone, link the skill into a folder that Pi reads:

```shell
mkdir -p ~/.agents/skills
ln -s "$PWD/skills/vartari" ~/.agents/skills/vartari
```

A Pi session file does not say whether you typed a message or an extension sent it. Vartari therefore needs a log that states the source of each input. Link the extension that writes it:

```shell
mkdir -p ~/.pi/agent/extensions
ln -s "$PWD/extensions/pi-input-log.js" ~/.pi/agent/extensions/pi-input-log.js
```

The extension does nothing until you name a folder for the logs. Add this to your shell profile, next to `VARTARI_STORE`, then open a new terminal:

```shell
export VARTARI_INPUT_LOG="$HOME/.local/share/vartari/input-log"
```

The logs hold your words as plain text, in files that only you can read. [extensions/README.md](extensions/README.md) describes the format and its limits.

Do not put the extension in the `.pi/extensions` folder of a project. Pi loads that folder only after you trust the project. Where Pi cannot ask you, for example when another program runs it over RPC, it skips the extension without a message, unless an earlier choice or a setting trusts the project.

Add this to the `AGENTS.md` of the project you work on:

```markdown
## Memory

Use the vartari skill for memory, with the label `retry-work`.

- When a session starts, run `vartari resume --label retry-work`.
- When I ask you to save or hand over, write a short summary to a file and run `vartari checkpoint --label retry-work --body` with that file and `--source "$PI_SESSION_FILE"`.
```

Start `pi` in that project and work as usual. If the agent does not load the skill by itself, type `/skill:vartari`. This recipe was tested with Pi 1.11.0.

### Any other agent

The skill file is plain Markdown, so any agent that can run shell commands can follow it. Vartari cannot read the session files of other agents, so the agent stages your words itself. Add this to its instruction file, with the path of the skill file in your clone:

```markdown
## Memory

For memory, read and follow /path/to/vartari/skills/vartari/SKILL.md, with the label `retry-work`.

- When a session starts, run `vartari resume --label retry-work`.
- vartari cannot read the session files of this agent, so do not use `--source`. After each of my messages, write my exact words to a file with your file tool, not with a shell command, and stage them with `vartari note --channel user --text="$(cat words.txt)"`, where `words.txt` is that file. Never put your own words on that channel, nor a message that a script or another agent sent.
- When I ask you to save or hand over, write a short summary to a file and run `vartari checkpoint --label retry-work --body` with that file.
```

The replies of the agent are not saved this way, so this recipe does not link your approval to the proposal it answers. Without that link, a claim stays on the model channel.

## A session, step by step

This is what the agent does behind the conversation when it stages your words itself, as in the recipe for any other agent. With Claude Code and Pi the order differs. The agent skips step 2 and first runs `vartari checkpoint --source`, which saves your words from the session. It then finds the unit with `vartari query`, stages the claim and runs a checkpoint again. You can type it yourself to see how it works. The outputs are real, and `...` marks lines that were cut. Identifiers and times differ on each run, so use the ones you get.

Open a new terminal and use a scratch folder and a scratch store in it, so that nothing here reaches your real ones:

```shell
cd "$(mktemp -d)"
export VARTARI_STORE="$(mktemp -d)/store"
```

**1. The session starts.** The agent reads what is saved under the label. Nothing is there yet:

```shell
vartari resume --label retry-work
```

```json
{
  "label": "retry-work",
  "checkpoints": [],
  "journal": [],
  "held": []
}
```

**2. You say something worth keeping.** The agent stages your exact words, which means they wait in the store for the next checkpoint:

```shell
vartari note --channel user --text 'From now on, never retry a request more than three times.'
```

```json
{
  "staged": [
    "urn:uuid:7e8c18ca-09e8-4e5c-a283-96170d5688e6"
  ],
  "observed_at": "2026-12-25T15:09:07+09:00"
}
```

**3. The agent derives a claim.** It writes the claim in Turtle, a text format for linked data, and saves it as `claim.ttl`. This one says that the user has a rule, and `prov:wasDerivedFrom` points to the words from step 2. The wording of the rule stays in those words. If you type along, put the identifier that step 2 printed after `prov:wasDerivedFrom`:

```turtle
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix dev: <https://w3id.org/vartari/development#> .
@prefix obo: <http://purl.obolibrary.org/obo/> .
@prefix prov: <http://www.w3.org/ns/prov#> .

<urn:uuid:a2644b85-c8d0-439f-8075-72a754c73125> a obo:IAO_0000055 .

<urn:uuid:42a71832-60a5-494c-bb74-f8dc14a0ae52> a om:RelationshipSituation ;
    om:relationshipType dev:hasRule ;
    om:relationshipSubject <urn:vartari:agent:user> ;
    om:relationshipObject <urn:uuid:a2644b85-c8d0-439f-8075-72a754c73125> ;
    prov:wasDerivedFrom <urn:uuid:7e8c18ca-09e8-4e5c-a283-96170d5688e6> .
```

```shell
vartari note claim.ttl
```

```json
{
  "staged": [
    "urn:uuid:42a71832-60a5-494c-bb74-f8dc14a0ae52"
  ],
  "block": "urn:uuid:bdb2a73b-dae2-4c46-8bb9-a204a5d25bd5",
  "observed_at": "2026-12-25T15:09:14+09:00"
}
```

**4. The agent makes a bad claim.** The file `guess.ttl` has the same four prefixes and claims another rule. It points to no source, and it says that the claim comes from the user:

```turtle
<urn:uuid:e404c05f-3cf1-4e96-a062-e1e0c0c07d86> a obo:IAO_0000055 .

<urn:uuid:3578f8f5-307f-4fb8-8dc1-126ec61b7f7e> a om:RelationshipSituation ;
    om:relationshipType dev:hasRule ;
    om:relationshipSubject <urn:vartari:agent:user> ;
    om:relationshipObject <urn:uuid:e404c05f-3cf1-4e96-a062-e1e0c0c07d86> ;
    om:channel om:userChannel .
```

```shell
vartari note guess.ttl
```

```json
{
  "staged": [
    "urn:uuid:3578f8f5-307f-4fb8-8dc1-126ec61b7f7e"
  ],
  "block": "urn:uuid:887bf18f-0927-4fba-adc9-84a0c3a535cf",
  "observed_at": "2026-12-25T15:09:15+09:00"
}
```

**5. The agent saves a checkpoint.** It writes a short summary and sends everything through the gate:

```shell
echo 'The retry limit is three. Next: update the retry tests.' > body.md
vartari checkpoint --label retry-work --body body.md
```

```text
{
  "blocks": [
    {
      "verdict": "accepted",
      "records": [
        "urn:uuid:7e8c18ca-09e8-4e5c-a283-96170d5688e6"
      ],
      "reasons": []
    },
    {
      "verdict": "accepted",
      "records": [
        "urn:uuid:42a71832-60a5-494c-bb74-f8dc14a0ae52"
      ],
      "reasons": []
    },
    {
      "verdict": "rejected",
      "records": [
        "urn:uuid:3578f8f5-307f-4fb8-8dc1-126ec61b7f7e"
      ],
      "reasons": [
        ...
        "urn:uuid:3578f8f5-307f-4fb8-8dc1-126ec61b7f7e shacl: AssertionShape - SPARQLConstraintComponent assertion channel https://w3id.org/vartari/ontology#userChannel ranks above om:modelChannel without human approval: only a version derived from a user confirmation act (om:confirmationActForm), or a typed reply that a model-channel annotation reads as om:AcceptSuggestion of it, whose reply link (om:respondsTo for the act, as:inReplyTo for the typed reply) names a model unit its previous version was derived from may; user rule of 2026-10-28, decisions 29, 57",
        "urn:uuid:3578f8f5-307f-4fb8-8dc1-126ec61b7f7e shacl: AssertionShape http://www.w3.org/ns/prov#wasDerivedFrom MinCountConstraintComponent Less than 1 values on <urn:uuid:3578f8f5-307f-4fb8-8dc1-126ec61b7f7e>->prov:wasDerivedFrom"
      ]
    }
  ],
  "checkpoint": "urn:uuid:bdc9f4c2-e98f-43eb-9fcc-3b3120e1e1dd",
  "checkpoint_block": {
    "verdict": "accepted",
    "records": [
      "urn:uuid:bdc9f4c2-e98f-43eb-9fcc-3b3120e1e1dd"
    ],
    "reasons": []
  },
  ...
}
```

Your words, the first claim and the summary are saved. The bad claim is not, and the command ends with exit code 1. The reasons shown say that the claim ranks itself above the model channel without your approval, and that it has no source (`Less than 1 values on ... prov:wasDerivedFrom`).

**6. The agent cleans up.** A rejected claim stays staged until the agent corrects it or takes it out. The identifier is the `block` from step 4:

```shell
vartari note --unstage urn:uuid:887bf18f-0927-4fba-adc9-84a0c3a535cf
```

```json
{
  "unstaged": "urn:uuid:887bf18f-0927-4fba-adc9-84a0c3a535cf",
  "to": "discarded/2026-12-25T15:09:15+09:00-887bf18f-0927-4fba-adc9-84a0c3a535cf.json"
}
```

**7. A later session starts.** With the same store and label, the agent reads where the work stands:

```shell
vartari resume --label retry-work
```

```json
{
  "label": "retry-work",
  "checkpoints": [
    {
      "unit": "urn:uuid:bdc9f4c2-e98f-43eb-9fcc-3b3120e1e1dd",
      "accepted_at": "2026-12-25T15:09:16+09:00",
      "text": "The retry limit is three. Next: update the retry tests.\n"
    }
  ],
  "journal": [],
  "held": []
}
```

## Reading memory back

Start with `vartari resume --label`, as in step 7. It shows the checkpoints of one label, newest first, and all notes that still wait, whatever their label. In the output, `journal` lists the waiting notes, and `held` lists the identifiers of texts that the gate did not accept and that can be tried again, also whatever their label.

For anything else, ask your agent. It writes a query in SPARQL, the query language for linked data, and runs it with `vartari query`. This one asks for every unit on the user channel:

```shell
vartari query 'PREFIX om: <https://w3id.org/vartari/ontology#>
SELECT ?unit WHERE { ?unit om:channel om:userChannel }'
```

```json
{
  "units": [
    {
      "unit": "urn:uuid:7e8c18ca-09e8-4e5c-a283-96170d5688e6",
      "respondsTo": null,
      "channel": "https://w3id.org/vartari/ontology#userChannel",
      "text": "From now on, never retry a request more than three times."
    }
  ]
}
```

## Taking the words from the session file

### From Claude Code

Claude Code writes each transcript as a JSONL file, one record per line, under `~/.claude/projects/`. With `--source`, a checkpoint saves your words and the agent's final reply of each turn from that file, so nobody retypes them. Most text the agent writes between tool calls is not saved. It also saves the contents of the files the agent opened with its `Read` tool. Here `session.jsonl` is a copy of one short transcript from that folder, and the store is a new scratch store, made with the same `export` line as before:

```shell
vartari checkpoint --label retry-work --source session.jsonl
```

```text
{
  ...
  "ingested": {
    "staged": [
      "urn:uuid:07709bdd-7b55-5b05-9d19-2fee28fa9fbf",
      "urn:uuid:461dbd4f-b1bc-5b57-a319-96b5fb07ced3"
    ],
    "unclassified": [],
    "container_hash": "sha256:f8c168c9b09ddde905fb24c9d748e7e69cbca53b47930d842e0e9bc5814d1932"
  }
}
```

The two entries under `staged` are one message from the user and one reply from the model. They are already saved, in spite of the name. A second run on the same file adds nothing. An entry under `unclassified` is a record that vartari could not attribute with certainty. Prompts given with `claude -p` end up there and are not saved as your words.

### From Pi

Pi writes each session as a JSONL file under `~/.pi/agent/sessions/`. Inside Pi, the variable `PI_SESSION_FILE` names the file of the current session for the commands that the agent runs. It is empty when you start Pi with `--no-session`, and then there is no file to save from. With `--source`, a checkpoint saves the final reply of the model in each turn from that file, and what you typed from the log in `VARTARI_INPUT_LOG`. Here `pi-session.jsonl` is a copy of one short session:

```shell
vartari checkpoint --label retry-work --source pi-session.jsonl
```

```text
{
  ...
  "ingested": {
    "staged": [
      "urn:uuid:763a7bd6-6a67-556e-a360-3fc60a282b79",
      "urn:uuid:ae970e07-f08e-54d3-b82c-801e23bd04e0",
      "urn:uuid:adab3bdf-b6cf-5de0-afc6-6e52a5d66463",
      "urn:uuid:09015a5c-86b8-5b2d-a724-04f1c361f2c3"
    ],
    "unclassified": [
      "89e9ffe9",
      "ce377067"
    ],
    "container_hash": "sha256:1f4949b022b6aaa8888928967f6b3bb460d96c643c958de343243bac223374a1"
  }
}
```

The four entries under `staged` are two replies of the model and two messages that were typed. The entries under `unclassified` are the same two messages in the session file. Vartari lists them because that file does not say who wrote them, and it takes your words from the log instead. When none of your words were saved, check that `VARTARI_INPUT_LOG` is set and that the extension is linked. Prompts given with `pi -p` are not logged and are never saved as your words.

A message is linked as your answer to a reply when the session file shows that you typed it after that reply. A message that you send while the model is still answering is saved without that link. The contents of the files the agent opened are not saved.

## Durable replay

`vartari replay` runs a list of steps as one durable workflow with [DBOS](https://github.com/dbos-inc/dbos-transact-py). A step ingests a transcript, stages a file of claims, or compiles a checkpoint. Save this plan as `plan.json` beside the `body.md` of the example above:

```json
{
  "steps": [
    {"compile": "body.md", "label": "replayed", "session": "demo-session"}
  ]
}
```

```shell
vartari replay plan.json
vartari replay --status
```

If the process dies partway, run the same command again. It resumes at the first unfinished step and does not write a record twice. A finished plan writes nothing when it runs again. A locked store or a timeout is retried with growing waits, but a claim the gate rejects is not retried.

Close the scratch terminal when you have finished the examples, so that later work uses your real store.

## The ontology

The files in [ontology/](ontology/) hold the vocabulary (`memory.ttl`, `development.ttl`), the shapes a record must fit (`shapes.ttl`) and the rule that derives the channel of a claim (`rules.ttl`). The channel says where a record comes from: the user, a trusted tool, an external source, the model or the engine itself.

The vocabulary reuses existing terms where it can:

- Provenance and time: the World Wide Web Consortium (W3C) Provenance Ontology (PROV-O) and OWL-Time.
- Concepts and replies: the Simple Knowledge Organization System (SKOS) and the W3C Activity Vocabulary.
- What an utterance does, such as informing or instructing: the communicative functions of ISO 24617-2, the standard for dialogue acts.
- Goals, rules and confidence: the Information Artifact Ontology and the Scientific Evidence and Provenance Information Ontology (SEPIO).
- Where the work is and what comes next: the Apollo Structured Vocabulary, ForgeFed and gist.

[NOTICE](NOTICE) names the sources of quoted definitions and their licences.

## Standards and maturity

Vartari is at version 0.0.0 and has no release. Its records use the Resource Description Framework (RDF), the data model of linked data. The gate runs pySHACL for the Shapes Constraint Language (SHACL) and the HermiT reasoner for OWL 2 DL, the description logic form of the Web Ontology Language. These are its limits:

- SHACL checks that a claim links to a recorded source. It does not check that the source text supports the claim.
- The channel rule says that a claim does not rank above its sources, and that it stays on the model channel until the user confirms it. A claim normally states no channel, and the rule derives one when the claim is read. SHACL rejects a claim that states a channel the rule does not allow.
- Only claims need a source. The words themselves, such as a session transcript or the body of a checkpoint, are kept as they are, and the words of a transcript do not pass through the gate.
- Kept as they are means the same sequence of Unicode code points, with one exception: half of a UTF-16 surrogate pair without its other half is not a character, so vartari replaces it with U+FFFD and lists the record under `replaced` in the output of the command.
- The engine does not verify who typed a note. `--channel user` records what the caller says, so an agent must use it only for the user's own words.
- SHACL and the reasoner treat silence differently. To SHACL, a required link that is not stated is missing, so the claim is rejected. To the reasoner, what is not stated is only unknown, so it rejects a contradiction but not a gap.
- SPARQL is used to read, and never to judge whether a claim is true. It answers `vartari query`, and the shapes and the channel rule are partly written in it.
- The Semantic Web Rule Language (SWRL) is not used.
- It reads two session formats: Claude Code transcripts and Pi session files. For any other agent, the agent stages your words itself.
- For Pi, your words are the inputs that Pi states as `interactive`. That is not proof of a person: a program that types into the screen of Pi gets it too. A prompt on the command line, such as `pi "fix this"`, is saved as your words too, whoever started Pi. [extensions/README.md](extensions/README.md) lists these cases.
- `vartari export` is not a backup, and there is no import. To back up a store, copy its folder.

## Development

The checks need uv, JDK 21 and `python3`. From the root of the repository, run what the continuous integration (CI) workflow runs on the code and the ontology:

```shell
uvx ruff@0.17.8 check .
uvx ruff@0.17.8 format --check .
bash ontology/validate.sh
(cd engine && uv sync --locked && uv run --locked python -m pytest)
```

[.github/workflows/ci.yml](.github/workflows/ci.yml) also checks the workflow files, with actionlint, zizmor and tests of its own steps. On a pull request it runs only the tests the change affects.

## Licence

MIT, see [LICENSE](LICENSE). Quoted definitions stay under the licences of their sources, listed in [NOTICE](NOTICE).
