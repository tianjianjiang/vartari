# Intent: a contract for text fidelity

Subject: `engine/src/vartari/`, the engine package, for every text it takes in, stores and gives back, together with the statements about that text in `README.md`, `skills/vartari/SKILL.md` and `ontology/`.

## Terms

Words of this document, in their plain sense:

- Kind of text: a group of texts that vartari treats by one rule.
- Source end: the form of a text as vartari receives it.
- Stored end: the form of the same text as the store holds it.
- Unit of comparison: what is counted as equal or different between the two ends, for example a byte, a code point or a lexical form.
- Transformation: any difference between the source end and the stored end of one text, in the unit of comparison of its kind.

Words taken from the vartari ontology and from standards:

- Discourse unit: the class `DiscourseUnit` of the vartari ontology (`https://w3id.org/vartari/ontology#`), which the README calls a unit, "one piece of text kept word for word" ([README.md line 30][readme-unit]). This document writes "discourse unit" in full, so that "unit of comparison" cannot be read as one.
- Code point and surrogate: as in the WHATWG Infra Standard (https://infra.spec.whatwg.org/#code-points) and the Unicode glossary (https://www.unicode.org/glossary/#code_point).
- Literal, lexical form, literal term equality and Internationalized Resource Identifier (IRI): as in RDF 1.1 Concepts and Abstract Syntax (https://www.w3.org/TR/rdf11-concepts/#dfn-lexical-form, https://www.w3.org/TR/rdf11-concepts/#dfn-literal-term-equality, https://www.w3.org/TR/rdf11-concepts/#section-IRIs). A typed literal is a literal with its datatype.
- Turtle statement: as in RDF 1.1 Turtle (https://www.w3.org/TR/turtle/#grammar-production-statement).
- String of a JSON text: as in RFC 8259, section 7 (https://www.rfc-editor.org/rfc/rfc8259#section-7).

The standards were read on 2026-12-28.

## Problem

vartari has no contract for text fidelity. The word "verbatim" is used as a rule, and nowhere does the rule state all three things it needs: the two ends that are compared, the unit of comparison, and the transformations that are allowed. One passage states a unit and one exception without naming the ends, and the other uses of the word state none of the three. At the same time most of the transformations that do happen come from the defaults of a library or a runtime. They were not decided as rules about text, and the caller is not told about them.

Cases observed at commit `7233b406b8a92679a8937c4810b4a9509ab61c3a`:

- **The ends are not named.** The skill defines verbatim as "a unit holds the same sequence of code points as its source" ([SKILL.md lines 224 to 225][skill-definition]). For a session file, "its source" can be the bytes of the file or the string after the JSON text is decoded. The definition does not say which outright, and a later sentence about "one string of the source" only hints at the second.
- **Two statements with unnamed ends disagree.** The skill says "a `--text` copy is not verbatim" ([SKILL.md lines 73 to 74][skill-text-not]), and later says of the verbatim rule that "The same rule holds for `--body` and for the `--text` of `note` and `propose_records`" ([SKILL.md lines 231 to 232][skill-text-same]). The first compares the copy with the words in the session, the second compares the argument with the stored text, and neither says so.
- **A comparison after normalization is called verbatim.** One rule says that a record "reproduces an erased layer-1 passage verbatim" when the two texts share a substring of at least 24 characters "after both are percent-decoded, case-folded under Unicode canonical caseless matching and whitespace-normalised" ([store/quotes.py lines 10 to 14][quotes-rule]). The ontology says that a value added by a retry must "appear verbatim in its content quotes" ([memory.ttl line 88][memory-fill-in]), and the check compares both sides after Unicode Normalization Form C ([kernel/out_of_graph.py lines 106 to 109][fill-in-check]).
- **The same entry treats line breaks in two ways.** One function reads both the body file of a checkpoint and a Turtle file ([cli.py lines 210 to 214][read-source]). The body is read with its line breaks kept ([cli.py line 323][read-body]). A Turtle file is read without that setting ([cli.py line 316][read-turtle]), so a carriage return followed by a line feed becomes a line feed, also inside a literal. Neither behaviour is stated anywhere, and the second is not reported.
- **A library rewrites typed literals.** Turtle statements are parsed by rdflib ([kernel/batch.py line 68][parse-turtle]), and the observation time of every discourse unit is built as a typed literal by the same library ([api.py line 186][observed-literal]). With rdflib 7.6.0, the version the engine pins ([pyproject.toml line 7][rdflib-pin]), the lexical form `01` of an integer becomes `1`, `1e3` becomes `1000.0`, and `2026-12-11T10:00:00.123Z` becomes `2026-12-11T10:00:00.123000+00:00`. The ontology promises of one such value that it is recorded "exactly as written and typed as written" ([memory.ttl line 196][memory-as-written]). The literal after parsing and the literal as written are then not term-equal under RDF 1.1, and nothing reports the difference.
- **One transformation out of all of them is reported, and not always.** A surrogate code point becomes U+FFFD ([scalar_text.py line 8][scalar-text]), the skill names this as the exception to verbatim, and the output lists the changed record under `replaced` ([SKILL.md lines 224 to 238][skill-definition]). When the command stops with an error, the output "lists none, though the text can already be stored" ([SKILL.md lines 237 to 238][skill-error]). No other transformation named above appears in any output.

Each case can be patched where it stands. The cause would stay: without a statement of what is compared with what, in which unit, and with which transformations allowed, there is no way to tell a defect from intended behaviour, and the next default of a library changes text again without anyone deciding it.

## Proposed outcome

vartari has one contract for text fidelity, and it gives four things.

1. It names the kinds of text that vartari handles. Examples of kinds are the words of the user and of the model, Turtle statements, typed literals and identifiers. For each kind it states the source end, the stored end and the unit of comparison.
2. For each kind it gives a closed list of the transformations that are allowed between the two ends, each with a name. A transformation that is not on the list is a defect.
3. Every transformation on a list ends in one of two ways: the caller is told that it happened, or the input is refused. None happens silently.
4. The word "verbatim" is used only where the definition of the contract holds. A comparison made after normalization is called by another word.

## Affected users and systems

- The person whose words vartari keeps, who relies on getting back what was said and written.
- The coding agent that follows the skill, which has to know what each way of handing over text does to that text.
- The caller of a command, who reads its output to learn what was stored and what was changed.
- A maintainer or reviewer of vartari, who has to judge whether a change to text is a defect.
- The parts of vartari that take text in, store it, compare it and give it back, and the documents that describe them: the README, the skill and the comments of the ontology.

## Constraints

- The contract covers text from the moment vartari receives it. What another program did to the text before that is outside it. The description of the input log of the Pi extension states such a case: "An extension that Pi runs earlier can already have changed it" ([extensions/README.md line 22][pi-earlier]).
- The rule in force stays in force until the contract replaces it by name ([SKILL.md lines 224 to 235][skill-in-force]): the words of a discourse unit are compared by code point, a surrogate code point that is not part of a pair becomes U+FFFD, and so does a byte that is not UTF-8 in an argument or in standard input.
- A store written before the contract still opens and verifies.
- Where the vartari ontology or a published standard already names a thing, the contract uses that name and cites its source.
- This document decides no list and no mechanism. The kinds named above are examples. The kinds, the closed lists and the names of the transformations belong to the specification.

## Success criteria

### Every kind of text has its two ends and its unit of comparison

For every kind of text that vartari takes in, stores, compares or gives back, the contract states the source end, the stored end and the unit of comparison, and no such text is without a kind.

### The allowed transformations of a kind are a closed, named list

For every kind of text, the contract lists by name each transformation allowed between its source end and its stored end. Every difference between the source end and the stored end of a text, in the unit of comparison of its kind, is one of the transformations named for that kind. Any other difference is a defect.

### No transformation is silent

Whenever an allowed transformation changes a text, the caller is told which transformation changed which record, or the input is refused and nothing of it is stored. There is no input, and no way a command can end, for which the stored end differs from the source end in the unit of comparison of its kind while the caller is told nothing about it.

### "Verbatim" means the definition of the contract

Every use of "verbatim", and of wording that claims the same, such as "word for word", "exact words", "exactly as written" and "kept as they are", in the README, the skill, the comments of the ontology and the messages of the engine, names a kind of text for which the definition of the contract holds. A comparison made after normalization is named by another word.

### The observed cases are decided

For each of these observed cases the contract gives one answer, and the documents and the behaviour of vartari agree with that answer: the undefined source of a session file, the two statements about a `--text` copy, the two comparisons after normalization that are called verbatim, the different treatment of line breaks in a body file and a Turtle file, the rewriting of typed literals by a library, and the replacement that is not reported when a command stops with an error.

## Open questions

- Whether giving text back, for example as a string of a JSON text in the output of a command, is a third end of the contract or a kind of its own.
- Which word names a comparison made after normalization.
- What the contract says about text that a store already holds and that was changed before the contract existed.

[readme-unit]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/README.md#L30
[skill-definition]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/skills/vartari/SKILL.md#L224-L238
[skill-text-not]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/skills/vartari/SKILL.md#L73-L74
[skill-text-same]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/skills/vartari/SKILL.md#L231-L232
[quotes-rule]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/store/quotes.py#L10-L14
[memory-fill-in]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/ontology/memory.ttl#L88
[fill-in-check]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/kernel/out_of_graph.py#L106-L109
[read-source]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/cli.py#L210-L214
[read-body]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/cli.py#L323
[read-turtle]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/cli.py#L316
[parse-turtle]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/kernel/batch.py#L68
[observed-literal]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/api.py#L186
[rdflib-pin]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/pyproject.toml#L7
[memory-as-written]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/ontology/memory.ttl#L196
[scalar-text]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/engine/src/vartari/scalar_text.py#L8
[pi-earlier]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/extensions/README.md#L22
[skill-in-force]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/skills/vartari/SKILL.md#L224-L235
[skill-error]: https://github.com/tianjianjiang/vartari/blob/7233b406b8a92679a8937c4810b4a9509ab61c3a/skills/vartari/SKILL.md#L237-L238
