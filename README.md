# vartari

Loki lost a wager and offered the dwarf his head, "but not the neck." The dwarf sewed his mouth shut instead:

> "That thong, with which Loki's mouth was sewn together, is called Vartari."
>
> — Snorri Sturluson, *Skáldskaparmál*, tr. Arthur Gilchrist Brodeur (1916)

Loki got away because nobody had said where the head ends. Vartari is a thong for AI agents: before anything an agent claims is saved, vartari checks that the claim points to the words it came from, that it does not pass off the agent's guess as something you said, and that it does not contradict the rules already written down. Vartari cannot tell whether those words really mean what the claim says, and where the rules draw no line, it has nothing to hold on to.

## What it is

Vartari is a memory engine for AI agents, used from the command line. It keeps the words of a session, and the claims an agent derives from them, as records in a local store. An agent stages notes with `vartari note`, and `vartari checkpoint` passes them through a gate that accepts them or gives the reasons why not. Accepted records are read back with SPARQL queries over the ontology.

## Quick start

You need macOS or Linux, Git, [uv](https://docs.astral.sh/uv/) and a Java Development Kit (JDK) 21, with `java` and `javac` on your `PATH`.

Install the command from a clone. Keep the clone, because the engine reads the ontology from it:

```shell
git clone https://github.com/tianjianjiang/vartari.git
cd vartari
uv tool install --editable ./engine
```

There is no default store. Name a scratch one, stage a note, and save a checkpoint:

```shell
export VARTARI_STORE="$(mktemp -d)/store"
vartari note --channel user --text 'Keep the retry limit at three.'
echo 'The retry limit stays at three. Next: update the tests.' > body.md
vartari checkpoint --label demo --body body.md
```

Then ask for everything on the user channel. The identifier in the answer differs on each run:

```shell
vartari query 'PREFIX om: <https://w3id.org/vartari/ontology#>
SELECT ?unit WHERE { ?unit om:channel om:userChannel }'
```

```json
{
  "units": [
    {
      "unit": "urn:uuid:16d5e7ea-3b38-4d1d-9245-92b8440bfee5",
      "respondsTo": null,
      "channel": "https://w3id.org/vartari/ontology#userChannel",
      "text": "Keep the retry limit at three."
    }
  ]
}
```

`vartari resume --label demo` shows the checkpoint again in a later session that uses the same store. In real use, `vartari checkpoint --source` reads the words of a session from its Claude Code transcript, so nobody retypes them. The file [skills/vartari/SKILL.md](skills/vartari/SKILL.md) tells an agent how to use the commands and what the exit codes mean.

## Durable replay

`vartari replay` runs a list of steps as one durable workflow with [DBOS](https://github.com/dbos-inc/dbos-transact-py). A step ingests a transcript, stages a file of claims, or compiles a checkpoint. Save this plan as `plan.json` beside the `body.md` of the quick start:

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

## The ontology

The files in [ontology/](ontology/) hold the vocabulary (`memory.ttl`, `development.ttl`), the shapes a record must fit (`shapes.ttl`) and the rule that derives the channel of a claim (`rules.ttl`). The channel says where a record comes from: the user, a trusted tool, an external source, the model or the engine itself.

The vocabulary reuses existing terms where it can:

- Provenance and time: the W3C Provenance Ontology (PROV-O) and OWL-Time.
- Concepts and replies: the Simple Knowledge Organization System (SKOS) and the W3C Activity Vocabulary.
- What an utterance does, such as informing or instructing: the communicative functions of ISO 24617-2, the standard for dialogue acts.
- Goals, rules and confidence: the Information Artifact Ontology and the Scientific Evidence and Provenance Information Ontology (SEPIO).
- Where the work is and what comes next: the Apollo Structured Vocabulary, ForgeFed and gist.

[NOTICE](NOTICE) names the sources of quoted definitions and their licences.

## Standards and maturity

Vartari is at version 0.0.0 and has no release. Its records are RDF. The gate runs pySHACL for the Shapes Constraint Language (SHACL) and the HermiT reasoner for OWL 2 DL, the description logic form of the Web Ontology Language. These are its limits:

- SHACL checks that a claim links to a recorded source. It does not check that the source text supports the claim.
- The channel rule says that a claim does not rank above its sources, and that it stays on the model channel until the user confirms it. A claim normally states no channel, and the rule derives one when the claim is read. SHACL rejects a claim that states a channel the rule does not allow.
- Only claims need a source. The words themselves, such as a session transcript or the body of a checkpoint, are kept as they are, and the words of a transcript do not pass through the gate.
- The engine does not verify who typed a note. `--channel user` records what the caller says, so an agent must use it only for the user's own words.
- SHACL and the reasoner treat silence differently. To SHACL, a required link that is not stated is missing, so the claim is rejected. To the reasoner, what is not stated is only unknown, so it rejects a contradiction but not a gap.
- SPARQL is used to read, and never to judge whether a claim is true. It answers `vartari query`, and the shapes and the channel rule are partly written in it.
- The Semantic Web Rule Language (SWRL) is not used.
- Claude Code transcripts are the only session format it reads.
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
