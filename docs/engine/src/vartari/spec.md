# Specification: the contract for text fidelity

Subject: `engine/src/vartari/`, with the statements about text in `README.md`, `skills/vartari/SKILL.md` and `ontology/`. Intent: `intent.md`. Consistency check: `consistency/`.

Source lines are read at commit `f63d91b9d7088b3fd98d9b10fb1d8dd55be616bc`. A locator `«path»#L«lines»` stands for `https://github.com/tianjianjiang/vartari/blob/f63d91b9d7088b3fd98d9b10fb1d8dd55be616bc/«path»#L«lines»`, and `V/` in a locator stands for `engine/src/vartari/`. This document states the contract. Where vartari behaves otherwise today, the difference is a defect listed for the plan, not an exception.

The contract replaces by name the rule of `skills/vartari/SKILL.md#L224-L235` and its restatement in `README.md#L448`. What that rule holds stays, as the transformations `surrogate replacement`, `session surrogate replacement`, `ill-formed byte replacement` and `ill-formed file`.

## Terms

- Kind of text, source end, stored end, unit of comparison, transformation and discourse unit: as in `intent.md`.
- Returned end: the form of a stored text as a command or an export file gives it back, after the JSON text that carries it is decoded (RFC 8259, https://www.rfc-editor.org/rfc/rfc8259#section-7).
- Code point, surrogate, scalar value: WHATWG Infra Standard (https://infra.spec.whatwg.org/#code-points, https://infra.spec.whatwg.org/#scalar-value).
- Ill-formed code unit sequence, byte order mark, canonical equivalent: Unicode glossary (https://www.unicode.org/glossary/#ill_formed_code_unit_sequence, https://www.unicode.org/glossary/#byte_order_mark, https://www.unicode.org/glossary/#canonical_equivalent). Canonical caseless match: the Unicode Standard, version 16.0, section 3.13, definition D145 (https://www.unicode.org/versions/Unicode16.0.0/core-spec/chapter-3/).
- RDF triple, literal term equality, lexical-to-value mapping, literal value, graph isomorphism, Skolemization and Internationalized Resource Identifier (IRI) equality: RDF 1.1 Concepts and Abstract Syntax (https://www.w3.org/TR/rdf11-concepts/#dfn-rdf-triple, https://www.w3.org/TR/rdf11-concepts/#dfn-literal-term-equality, https://www.w3.org/TR/rdf11-concepts/#dfn-lexical-to-value-mapping, https://www.w3.org/TR/rdf11-concepts/#dfn-graph-isomorphism, https://www.w3.org/TR/rdf11-concepts/#section-skolemization, https://www.w3.org/TR/rdf11-concepts/#section-IRIs).
- Relative IRI reference and escape sequence of a Turtle document: RDF 1.1 Turtle (https://www.w3.org/TR/turtle/#sec-iri-references, https://www.w3.org/TR/turtle/#sec-escapes).
- JSON value, member name: RFC 8259, sections 3 and 4.

The standards were read on 2026-12-28.

## Boundary

The contract covers a text from the moment vartari receives it, as an argument, on standard input or in a file, until vartari gives it back. Three things are outside it:

- What another program did to a text before vartari received it, the shell included. The input log that an extension of this repository writes is a file vartari receives, so reading it is inside.
- Which records of a session file become discourse units. That selection is stated in the skill. A last line without a line feed is not yet a record.
- Text that vartari writes itself: messages, the keys of its output, times of its own clock, and text it derives only to run a check and neither stores nor gives back.

## Kinds of text

Every text inside the boundary belongs to exactly one kind. The form in which vartari receives a text decides: a text inside a Turtle document that vartari receives is a Turtle statement whatever it denotes, the content of a discourse unit or of a checkpoint body is words of one of the first three kinds by where it came from, and a value that vartari receives as an option or as a member of a record is a typed value when it is stored as a typed literal and an identifier otherwise, also when vartari itself writes it into a graph.

| Kind | Source end | Stored end | Unit of comparison |
| --- | --- | --- | --- |
| `given words` | The bytes of a `--text` argument, of a `--body` file or of standard input, read as UTF-8 | The text of the discourse unit or of the checkpoint body | Code point |
| `session words` | The strings that vartari takes as words from one record of a session file or of an input log, after each line is decoded as a JSON text, joined in their order | The text of the discourse unit | Code point |
| `JSON value` | The JSON value of the input member of a tool-use record | The JSON text that is the text of the discourse unit | JSON value: member names and strings by code point, numbers by their characters as written, members and elements in their order, white space between tokens not compared |
| `Turtle statements` | The RDF graph that the bytes of a Turtle document serialize | The graph body of the record | RDF triple: IRIs by IRI equality, literals by literal term equality, blank nodes up to graph isomorphism |
| `typed value` | The string of an observation time or of the time of a source record | The lexical form of the typed literal | Literal value under the lexical-to-value mapping of the datatype |
| `identifier` | The string of a session identifier, a label, a model or tool name, a position or a repository path | The literal or the IRI in the description of the record | Code point |
| `query text` | The string of a search or query argument | None: it is compared and not stored | Code point |

For every kind that has a stored end there is a returned end, compared with the stored end in the unit of the kind.

## Allowed transformations

The list is closed. Between the stored end and the returned end no transformation is allowed.

| Name | Kind | Outcome | Where the caller is told |
| --- | --- | --- | --- |
| `surrogate replacement` | `given words` | reported | `replaced`, with the record and the number of code points |
| `ill-formed byte replacement` | `given words` | reported | `replaced`, for a byte of an argument or of standard input that is not UTF-8 |
| `ill-formed file` | `given words` | refused | |
| `empty words` | `given words` | refused | |
| `session surrogate replacement` | `session words` | reported | `replaced` under `ingested`, with the record, its position and the number of code points |
| `harness block omission` | `session words` | reported | `unclassified`, with the record and the name of this transformation |
| `ill-formed session file` | `session words` | refused | |
| `duplicate member name` | `session words` | refused | |
| `JSON surrogate replacement` | `JSON value` | reported | `replaced` under `ingested` |
| `repeated member name in a value` | `JSON value` | refused | |
| `Skolemization` | `Turtle statements` | reported | `skolemized`, with the record and the number of blank nodes |
| `record IRI re-minting` | `Turtle statements` | reported | `reminted`, with the IRI as written and the IRI stored |
| `held IRI replacement` | `Turtle statements` | reported | `accepted` and `still_held`, each with `held` and `unit` |
| `relative IRI reference` | `Turtle statements` | refused | |
| `surrogate escape sequence` | `Turtle statements` | refused | |
| `ill-formed Turtle document` | `Turtle statements` | refused | |
| `unsupported time form` | `typed value` | refused | |
| `value beyond the precision kept` | `typed value` | refused | |
| `percent-encoding in an IRI` | `identifier` | reported | `session`, which gives the IRI |
| `repository path resolution` | `identifier` | reported | `location`, with the path stored |
| `placeholder for a missing name` | `identifier` | reported | `unrecorded`, with the record |
| `identifier with a surrogate` | `identifier` | refused | |
| `unsupported identifier form` | `identifier` | refused | |

What the refusals cover: `ill-formed file` a file that is not UTF-8. `ill-formed session file` bytes that are not UTF-8, a byte order mark, a line that is not a JSON text, and a member that does not have the form its record needs. `unsupported time form` a time that is not an `xsd:dateTime`, or has no offset, or an offset that is not hours and minutes up to 14:00. `unsupported identifier form` a label or a name with a quotation mark, a backslash or a line break, and an empty name. Each refusal holds at every entry that receives the text.

## Requirements

### `one-kind` Every text has one kind

Every text inside the boundary shall belong to exactly one kind of the section "Kinds of text".

- Criterion: Every kind of text has its two ends and its unit of comparison
- Given any place where vartari takes in, stores, compares or gives back a text, when the place is looked up in the section "Places where text changes or can change", then it names one kind or is outside the boundary.

### `ends-are-stated` The documents name the ends and the unit

Where the README, the skill, a comment of the ontology or a message of the engine states that a text is kept, it shall name the kind, or the source end, the stored end and the unit of comparison of that kind.

- Criterion: Every kind of text has its two ends and its unit of comparison
- Given the definition of verbatim in the skill, when it is read, then it says that the source of session words is the decoded strings of the session file and not its bytes.

### `returned-end` A text is given back as it is stored

When vartari gives a stored text back, the returned end shall equal the stored end in the unit of comparison of its kind, and the output shall be UTF-8 whatever the locale is.

- Criterion: Every kind of text has its two ends and its unit of comparison
- Criterion: No transformation is silent
- Given a stored integer literal with the lexical form `01`, when a query returns it, then the lexical form returned is `01`.

### `hash-names-its-end` A hash over text names what it covers

Where vartari records a hash over a text, the description of that hash shall name the end and the bytes it covers.

- Criterion: Every kind of text has its two ends and its unit of comparison
- Given the hash of the container of a note, when its description is read, then it says that the hash covers the stored end and not a source file.

### `closed-list` Every difference is a listed transformation

Every difference between the source end and the stored end of a text, in the unit of comparison of its kind, shall be a transformation that the section "Allowed transformations" lists for that kind.

- Criterion: The allowed transformations of a kind are a closed, named list
- Given a Turtle file whose literal holds a carriage return and a line feed, when it is staged, then the stored literal holds both.

### `refusal-is-named` A refusal names its entry and stores nothing

If a text needs a transformation whose outcome is refused, then vartari shall end the command with an error that names the transformation and shall store nothing of that input. vartari shall refuse a text for no other reason of text, and shall not end with an exception it does not catch.

- Criterion: The allowed transformations of a kind are a closed, named list
- Criterion: No transformation is silent
- Given a label that holds a surrogate code point, when any command receives it, then the output is an error naming `identifier with a surrogate` and the store is unchanged.

### `no-silent-transformation` A reported transformation is in the output

When a transformation whose outcome is reported changes a text, the output of the command shall name the transformation and the record under the key the section "Allowed transformations" gives.

- Criterion: No transformation is silent
- Given a session record with a harness block, when it is ingested, then `unclassified` lists the record with `harness block omission`.

### `report-survives-error` An error does not hide a report

If a command ends with an error after it stored a text that a reported transformation changed, then the output shall still carry that report.

- Criterion: No transformation is silent
- Given words with a surrogate code point that are stored before a later step fails, when the command ends with the error, then `replaced` lists the record.

### `verbatim-word` "Verbatim" means equal in the unit of the kind

The README, the skill, the comments of the ontology and the messages of the engine shall use "verbatim", "word for word", "exact words", "exactly as written" and "kept as they are" only for two ends of one kind that are equal in its unit of comparison, apart from the transformations listed for that kind.

- Criterion: "Verbatim" means the definition of the contract
- Given the rule for a record that reproduces an erased passage, when it is read, then it does not contain the word "verbatim".

### `named-comparison` A comparison after normalization names its normalization

Where vartari compares two texts otherwise than in the unit of comparison of their kind, the statement of that comparison shall name the relation: "canonically equivalent", "canonical caseless match", or "match after" followed by each normalization applied.

- Criterion: "Verbatim" means the definition of the contract
- Given the check of a value added by a retry, when its statement is read, then it says that the value is canonically equivalent to a part of its content quotes.

### `earlier-records` Records from before the contract are left and marked off

vartari shall leave the bytes of every record stored before the contract, and shall be able to tell for every record whether it was stored under the contract.

- Criterion: The allowed transformations of a kind are a closed, named list
- Given a store written before the contract, when it is opened and verified, then it verifies, and each of its earlier records is told apart from a record stored under the contract.

### `cases-decided` Documents and behaviour agree with the answers

The documents and the behaviour of vartari shall agree with each answer of the section "Answers to the observed cases".

- Criterion: The observed cases are decided
- Given the two statements of the skill about a `--text` copy, when both are read, then each names its two ends and they do not disagree.

## Answers to the open questions

### Whether giving text back, for example as a string of a JSON text in the output of a command, is a third end of the contract or a kind of its own.

A third end. Options weighed: a kind of its own, a third end, or leaving it outside the contract. A kind of its own would put one text in two kinds, against `one-kind`. Leaving it out would let a query change a text unseen. The returned end is compared with the stored end in the unit of the kind, and no transformation is allowed between them.

### Which word names a comparison made after normalization.

No single new word. Options weighed: one coined word, "equivalent" for all, or the name the Unicode Standard gives each relation. The Unicode names are used: "canonically equivalent" after canonical normalization only, "canonical caseless match" after case folding as in definition D145, and otherwise "match after" with each normalization named. "Equivalent" alone would claim more than a match after white-space folding or percent-decoding gives.

### What the contract says about text that a store already holds and that was changed before the contract existed.

It is left as it is and marked off. Options weighed: rewriting it, checking it against its source, or leaving it. Rewriting breaks the hashes of the chain, against the constraint that an earlier store still verifies. Checking is not possible, because the source ends are gone. The contract therefore holds for records stored under it, and `earlier-records` requires that the two groups can be told apart.

## Answers to the observed cases

### The ends are not named.

The source end of session words is the decoded strings of the session file, joined in order, not the bytes of the file. The definition in the skill says so (`ends-are-stated`).

### Two statements with unnamed ends disagree.

Both stay true once each names its ends. A `--text` copy is verbatim to its argument as given words. It is another discourse unit than the one a session file gives, and the skill says that without the word "verbatim" (`verbatim-word`).

### A comparison after normalization is called verbatim.

Both comparisons stay and are renamed (`named-comparison`): the erasure rule is a canonical caseless match after percent-decoding and white-space folding, and the check of added values is canonical equivalence.

### The same entry treats line breaks in two ways.

Line breaks are kept on both routes. In words every code point is compared, so a carriage return stays. In a Turtle document a line break inside a literal belongs to its lexical form, so reading a file shall not change it (`closed-list`).

### A library rewrites typed literals.

A literal of a Turtle statement is stored term-equal to the literal as written. A typed value given outside Turtle is stored with the same literal value, and is refused when the value cannot be kept (`closed-list`).

### One transformation out of all of them is reported, and not always.

Every transformation with the outcome reported is in the output (`no-silent-transformation`), also when the command ends with an error (`report-survives-error`).

## Places where text changes or can change

A finding is the name of a listed transformation, `none` when the place makes no difference in the unit of its kind, `outside` when it is outside the boundary, or `defect:` with a name of the next section.

| Place | Lines | Kind | Finding |
| --- | --- | --- | --- |
| shell recipe for words | `README.md#L137`, `skills/vartari/SKILL.md#L131` | `given words` | `outside`, `defect: wording-claims-more` |
| argument decoding | `V/cli.py#L101` | `given words` | `ill-formed byte replacement` |
| standard input | `V/cli.py#L210-L212` | `given words` | `ill-formed byte replacement`, `defect: input-follows-locale` |
| standard input of a Turtle document | `V/cli.py#L316` | `Turtle statements` | `none` |
| surrogate replacement | `V/scalar_text.py#L7-L8`, `V/cli.py#L217-L218`, `V/cli.py#L436-L438` | `given words` | `surrogate replacement`, `defect: report-lost-on-error`, `defect: report-without-name` |
| body file | `V/cli.py#L323`, `V/replay.py#L245` | `given words` | `none`, `ill-formed file` |
| Turtle file | `V/cli.py#L236`, `V/cli.py#L316`, `V/replay.py#L234` | `Turtle statements` | `defect: turtle-line-breaks` |
| observation time | `V/checkpoint.py#L199-L209` | `typed value` | `none`, `unsupported time form`, `defect: typed-value-cut` |
| time of a session record | `V/adapters/claude_code.py#L39-L42` | `typed value` | `unsupported time form`, `defect: time-without-offset-accepted` |
| empty text test | `V/checkpoint.py#L223-L224` | `given words` | `empty words` |
| last line of a session file | `V/adapters/claude_code.py#L55-L57` | `session words` | `outside` |
| session file decoding | `V/adapters/claude_code.py#L356-L360` | `session words` | `ill-formed session file` |
| JSON decoding of a line | `V/adapters/claude_code.py#L307-L314` | `session words` | `none`, `defect: duplicate-member-taken` |
| joining of text blocks | `V/adapters/claude_code.py#L60-L68` | `session words` | `none` |
| joining of tool outputs | `V/adapters/claude_code.py#L157-L163` | `session words` | `none` |
| harness blocks | `V/adapters/claude_code.py#L220-L233` | `session words` | `harness block omission`, `defect: omission-unnamed` |
| tool-use input | `V/adapters/claude_code.py#L143-L144` | `JSON value` | `defect: json-value-rewritten` |
| records that give no unit | `V/adapters/claude_code.py#L104-L105`, `V/adapters/pi.py#L42-L43` | `session words` | `outside` |
| format detection | `V/adapters/pi.py#L31-L36` | `session words` | `none` |
| input log writer | `extensions/pi-input-log.js#L15-L21` | `session words` | `none` |
| input log reading | `V/adapters/input_log.py#L53-L79` | `session words` | `ill-formed session file` |
| known position | `V/ingest.py#L86-L89` | `session words` | `defect: changed-source-unreported` |
| literal parsing | `V/kernel/batch.py#L68` | `Turtle statements` | `defect: literal-rewritten` |
| observation time literal | `V/api.py#L186` | `typed value` | `defect: typed-value-cut` |
| Turtle parsing | `V/kernel/batch.py#L66-L74` | `Turtle statements` | `none`, `defect: relative-iri-resolved` |
| N-Triples lines | `V/kernel/batch.py#L34-L36` | `Turtle statements` | `defect: unlisted-refusal` |
| surrogates in Turtle | `V/kernel/batch.py#L34-L36`, `V/cli.py#L55-L66` | `Turtle statements` | `surrogate escape sequence`, `defect: uncaught-surrogate` |
| graph body canonical form | `V/store/store.py#L126-L131` | `Turtle statements` | `Skolemization`, `defect: graph-change-unreported` |
| re-minted block | `V/checkpoint.py#L300-L310` | `Turtle statements` | `record IRI re-minting`, `defect: graph-change-unreported`, `defect: literal-rewritten` |
| session and location values | `V/api.py#L119-L129`, `V/api.py#L238` | `identifier` | `percent-encoding in an IRI`, `repository path resolution`, `placeholder for a missing name`, `defect: identifier-change-unreported`, `defect: identifier-surrogate-uncaught` |
| label and model name tests | `V/checkpoint.py#L266-L267`, `V/checkpoint.py#L502-L504` | `identifier` | `unsupported identifier form`, `defect: label-refused-late` |
| re-ingestion description | `V/reingest.py#L105-L126` | `Turtle statements` | `held IRI replacement`, `defect: graph-change-unreported` |
| journal | `V/journal.py#L57-L73` | `given words` | `none` |
| ledger | `V/store/ledger.py#L314-L316` | `given words` | `none` |
| search index | `V/store/sqlite_index.py#L100-L101` | `query text` | `none` |
| reading back | `V/read.py#L267-L270`, `V/cli.py#L206-L207` | `given words` | `none`, `defect: output-follows-locale` |
| export | `V/export.py#L53-L64` | `given words` | `none` |
| typed query view | `V/kernel/index_view.py#L50-L66` | `Turtle statements` | `defect: literal-rewritten` |
| check of added values | `V/kernel/out_of_graph.py#L97-L109` | `Turtle statements` | `none`, `defect: wording-claims-more` |
| quote check | `V/kernel/out_of_graph.py#L60-L70` | `given words` | `none` |
| already accepted test | `V/checkpoint.py#L326-L334` | `Turtle statements` | `defect: literal-rewritten` |
| replay body test | `V/replay.py#L244-L249` | `given words` | `none` |
| replay stage test | `V/replay.py#L233-L239` | `Turtle statements` | `defect: turtle-line-breaks` |
| held unit test | `V/reingest.py#L173-L176` | `given words` | `none` |
| erasure match | `V/store/quotes.py#L9-L14`, `V/store/quotes.py#L39-L41` | `given words` | `none`, `defect: wording-claims-more` |
| reasoner input | `V/kernel/gate.py#L189-L199` | `typed value` | `outside` |
| content address of a body | `V/store/store.py#L408-L413` | `given words` | `none` |
| content address of a unit | `V/api.py#L142-L143` | `given words` | `none` |
| container hash of a session file | `V/adapters/claude_code.py#L369` | `session words` | `none`, `defect: hash-end-unnamed` |
| container hash of a note | `V/api.py#L224-L225` | `given words` | `none`, `defect: hash-end-unnamed` |
| snapshot and transcript hash | `V/orca_repair.py#L52-L53` | `session words` | `none` |
| plan step hash | `V/replay.py#L133-L134` | `given words` | `none` |
| workflow identifier hash | `V/replay.py#L165-L166` | `identifier` | `outside` |
| fragment hash | `V/kernel/out_of_graph.py#L35-L36` | `given words` | `none` |
| annotation address | `V/checkpoint.py#L274` | `identifier` | `outside` |
| rejected graph hash | `V/kernel/gate.py#L593` | `Turtle statements` | `none` |
| chain link hash | `V/store/chain.py#L238-L243` | `identifier` | `outside` |

## Defects against the contract

| Defect | Kind | What differs from the contract today | Requirement |
| --- | --- | --- | --- |
| `turtle-line-breaks` | `Turtle statements` | A Turtle file is read with line breaks converted, so a literal loses its carriage return, and replay compares after that conversion | `closed-list` |
| `literal-rewritten` | `Turtle statements` | rdflib rewrites the lexical form of typed literals on parsing, on re-serialising a block, in the query view and in the test for an already accepted record | `closed-list` |
| `relative-iri-resolved` | `Turtle statements` | A relative IRI reference is resolved against the working folder instead of being refused | `refusal-is-named` |
| `unlisted-refusal` | `Turtle statements` | A literal with U+2028, U+2029, U+0085 or another separator that `str.splitlines` knows is accepted when staged and rejected when compiled | `refusal-is-named` |
| `uncaught-surrogate` | `Turtle statements` | A surrogate in a Turtle escape sequence ends the command with an exception that is not caught | `refusal-is-named` |
| `graph-change-unreported` | `Turtle statements` | Skolemization, the re-minting of a record IRI and the IRIs replaced inside a description on re-ingestion are in no output | `no-silent-transformation` |
| `typed-value-cut` | `typed value` | A time with more than six fraction digits is stored with six | `closed-list` |
| `time-without-offset-accepted` | `typed value` | The time of a session record is accepted without an offset | `refusal-is-named` |
| `identifier-surrogate-uncaught` | `identifier` | A surrogate in a session identifier, a label, a model or tool name or a path ends the command with an exception that is not caught | `refusal-is-named` |
| `label-refused-late` | `identifier` | A label with a quotation mark, a backslash or a line break is stored by `checkpoint` and refused by `resume` | `refusal-is-named` |
| `identifier-change-unreported` | `identifier` | The resolved repository path and the placeholder `unrecorded` are in no output, and the ontology says a name is kept "exactly as the source gives it" | `no-silent-transformation` |
| `input-follows-locale` | `given words` | Standard input is decoded by the locale: a byte that is not UTF-8 is replaced under one locale and refused under another, and UTF-8 bytes are read as Latin-1 under a Latin-1 locale | `closed-list` |
| `report-without-name` | `given words` | `replaced` and the error of a refusal do not name the transformation, and `note` and `checkpoint` print no `session` | `no-silent-transformation` |
| `report-lost-on-error` | `given words` | `replaced` is not printed when the command ends with an error | `report-survives-error` |
| `output-follows-locale` | `given words` | Standard output is encoded by the locale, and a Latin-1 locale ends the command with an exception that is not caught | `returned-end` |
| `wording-claims-more` | `given words` | "Verbatim", "exact words" and "exactly as written" are used for comparisons after normalization, for a recipe that passes the shell, and without ends | `verbatim-word` |
| `hash-end-unnamed` | `given words` | The ontology does not say what the hash of a container covers, and for a note it covers the stored end | `hash-names-its-end` |
| `contract-start-unmarked` | `given words` | No record carries anything that tells whether it was stored under the contract | `earlier-records` |
| `duplicate-member-taken` | `session words` | Of two members with one name the last is taken without a word | `closed-list` |
| `omission-unnamed` | `session words` | `unclassified` gives the record only, among records listed for other reasons | `no-silent-transformation` |
| `changed-source-unreported` | `session words` | A text that changed at a position already stored is neither stored nor reported | `no-silent-transformation` |
| `json-value-rewritten` | `JSON value` | Numbers are rewritten and a repeated member name is dropped when the value is serialised | `closed-list` |

## Decisions to record

Each is a decision record of its own, in `adr/`, in a later pull request:

- The unit of comparison of a literal in a Turtle statement is literal term equality, and that of a typed value given outside Turtle is the literal value.
- Line breaks are kept: in words as code points, and in a Turtle document as part of the lexical form.
- A byte order mark at the start of given words is kept as U+FEFF, and at the start of a session file it is refused.
- A byte that is not UTF-8 is replaced and reported in an argument and on standard input, and refused in a file.
- The source end of session words is the decoded strings joined in order, and a last line without a line feed is not a record.
- The unit of comparison of a JSON value, and the refusal of a repeated member name.
- A relative IRI reference is refused.
- Giving text back is a third end with no transformation allowed.
- A comparison after normalization carries the Unicode name of its relation.
- Records stored before the contract are left and marked off.

## Consistency check

`consistency/check.py` reads `intent.md` and this document, states their items as an RDF graph, and validates the graph against the shapes of `consistency/shapes.ttl`. For each shape it also changes the graph so that this shape and no other must fail, and requires exactly that. Continuous integration runs it in the job `lint`. To run it:

```shell
uv run --no-project --with rdflib==7.6.0 --with pyshacl==0.40.1 python -I docs/engine/src/vartari/consistency/check.py
```

The graph adds no term of its own. Its classes are ones the vartari ontology declares or reuses, and its properties come from the ontology, from PROV-O, from SKOS and from Dublin Core: a success criterion is an `obo:IAO_0000005` and object of `dev:hasGoal`, a requirement an `obo:IAO_0000055`, a kind, a transformation, an outcome and a defect a `skos:Concept` in a scheme of its own, and a place, a question, a case and an answer a `prov:Entity`. `prov:wasDerivedFrom`, `skos:broader`, `skos:related`, `skos:inScheme`, `dc:source` and `dc:identifier` link them.

| Shape | Statement checked |
| --- | --- |
| `CriterionHasRequirement` | Every success criterion of the intent has a requirement. |
| `RequirementServesCriterion` | Every requirement names a success criterion that the intent has. |
| `TransformationHasOneKind` | Every allowed transformation belongs to one listed kind. |
| `TransformationHasOneOutcome` | Every allowed transformation ends in exactly one of reported and refused. |
| `PlaceIsDecided` | Every place names a listed transformation, a listed defect, `none` or `outside`. |
| `DefectBreaksRequirement` | Every defect names a requirement that this document has. |
| `DefectHasOneKind` | Every defect belongs to one listed kind. |
| `IntentItemIsAnswered` | Every open question and every observed case of the intent has an answer. |

Statements that are not written as a rule:

| Statement | Why no rule | Check that covers it |
| --- | --- | --- |
| Every kind has a source end, a stored end and a unit of comparison, and every reported transformation says where. | The ontology has no term for an end or a unit, and none is added. | `check.py` requires that the cells of the two tables are not empty. This check has no negative control. |
| Every place names a listed kind, and a transformation named at a place is one of that kind. | The same reason: a place is not a concept of a kind. | `check.py` compares the two tables. This check has no negative control. |
| The kinds are complete and do not overlap. | It is a statement about code, not about the documents. | The section "Places where text changes or can change", and review. |
| The text of a requirement means what its criterion asks, and an answer answers its question. | The meaning of prose is not in the graph. | Review by a reader who did not write it. |
| A locator points at the lines it describes. | The graph holds no file contents. | The same review, and the commit named at the top. |
| The ontology and the graph together are consistent under a reasoner. | The graph states instances only and adds no axiom, and a SHACL validator is not a reasoner. | Not covered here. `ontology/validate.sh` runs the reasoner over the ontology alone. |
