# Decision record: a literal is compared by literal term equality, a typed value by its literal value

Subject: `engine/src/vartari/`. Specification: `../spec.md`, whose terms this record uses.

Decision of the specification: The unit of comparison of a literal in a Turtle statement is literal term equality, and that of a typed value given outside Turtle is the literal value.

Source lines are read at commit `ccc2f8925bcf4bfdefdb78e15b5689d4077add9a`. The standards were read on 2026-12-28.

## Context and problem

vartari receives a value with a datatype in two forms.

The first form is a literal inside a Turtle document. It arrives with a lexical form as its author wrote it. rdflib 7.6.0, the version the engine pins ([pyproject.toml line 7][rdflib-pin]), rewrites that lexical form when it parses the document ([kernel/batch.py line 68][parse-turtle]): the integer `01` becomes `1`, the double `1e3` becomes `1000.0`, and the time `2026-12-11T10:00:00.123Z` becomes `2026-12-11T10:00:00.123000+00:00`. The same library builds the literals when a block is written again under a new Internationalized Resource Identifier (IRI) of a record ([checkpoint.py lines 300 to 310][renamed]), when the typed query view is built ([kernel/index_view.py lines 50 to 66][query-view]), when a saved query view is read back ([read.py lines 215 to 216][saved-view]) and when the engine tests whether a staged record is already accepted ([checkpoint.py lines 326 to 334][stored-as-staged]). The ontology says of one value, the confidence score of an annotation, that it is recorded "exactly as written and typed as written" ([memory.ttl line 196][memory-as-written]).

The second form is a string that is not yet a literal: an observation time given as an option, or the time of a record in a session file. vartari chooses the datatype and builds the literal itself ([api.py line 186][observed-literal]). The check of an observation time returns the time in the form of the runtime, not in the form given ([checkpoint.py lines 199 to 209][zoned-time]), so a time given with `Z` is stored with `+00:00`.

The contract compares the source end and the stored end of every text in a unit of comparison. The question is which unit holds for each of the two forms.

## Decision drivers

- RDF 1.1 Concepts and Abstract Syntax defines when two literals are the same: "Two literals are term-equal (the same RDF literal) if and only if the two lexical forms, the two datatype IRIs, and the two language tags (if any) compare equal, character by character" (https://www.w3.org/TR/rdf11-concepts/#dfn-literal-term-equality). A literal whose lexical form was rewritten is therefore another literal than the one written.
- The same standard defines the literal value as "the result of applying the lexical-to-value mapping" of the datatype to the lexical form (https://www.w3.org/TR/rdf11-concepts/#dfn-literal-value). Several lexical forms can have one value: XML Schema Definition Language 1.1 Part 2 says that "'Z' is an alternative representation of the time zone offset '00:00'" (https://www.w3.org/TR/xmlschema11-2/#dateTime).
- For one property, the confidence score, the ontology already promises the lexical form as written.
- A string given outside Turtle has no datatype and no lexical form of a literal until vartari gives it both.
- A store written before the contract still opens and verifies (`../intent.md`, section "Constraints"). The times in such a store have the form the runtime gives.
- No transformation is silent (`../intent.md`, section "Success criteria").

## Considered options

- **The literal value for both forms.**
  - For: a query by value finds `01` and `1` alike, and most of the rewriting the library does today would be allowed.
  - Against: it allows every rewriting of a lexical form that keeps the value. The stored literal would then be another RDF literal than the one written, a caller who reads it back could not tell what was written, and the promise of the ontology for the confidence score would not hold.
- **Literal term equality for both forms.**
  - For: one unit for every value with a datatype.
  - Against: outside Turtle the source end is a string and not a literal, so there is no term to be equal to. Taking the string as the lexical form would make the form the runtime gives today a difference for every time given with `Z`, and each of them would have to be reported or refused although the value is kept.
- **Literal term equality for a literal in a Turtle statement, the literal value for a typed value given outside Turtle.**
  - For: each form is compared by what its source end is. A literal as written stays the same RDF literal. A string that vartari types itself keeps what it denotes, and the form of the times already stored stays allowed.
  - Against: two units for values of one datatype, and the reader has to know by which route a value came in.

## Decision outcome

The third option. A literal of a Turtle statement is stored term-equal to the literal as written: the same lexical form, the same datatype IRI and the same language tag. A typed value given outside Turtle is stored as a literal with the same literal value under the lexical-to-value mapping of its datatype, in whatever lexical form vartari writes, and it is refused when vartari cannot keep the value. The route decides the kind, as the section "Kinds of text" of the specification states: a value inside a Turtle document is part of `Turtle statements` whatever it denotes.

The first option is rejected because it stores another RDF literal than the one written and gives up the lexical form that the ontology promises for the confidence score. The second is rejected because it has no source term to compare with outside Turtle.

## Consequences

- The rewriting of lexical forms at the places named above is a defect, `literal-rewritten` in the specification, and the plan has to close it at each place where the library builds a literal from text that vartari received or stored.
- A typed value has no reported transformation. A lexical form that differs from the string given is no difference in its unit as long as the value is the same. A value that cannot be kept is refused under `unsupported time form` or `value beyond the precision kept`. Today a time with more than six fraction digits is stored with six, which is the defect `typed-value-cut`.
- The returned end follows the same units (`returned-end`): a query gives back the lexical form `01` for a stored `01`.
- The test for an already accepted record has to compare literals by term equality. A staged record that differs from the stored one only in the lexical form of a literal then no longer counts as already accepted, where today it does.
- vartari can no longer take the default of a library for a literal. A new version of the library that rewrites another datatype would be a defect that a test of this decision finds.
- A reader has to know the route of a value to know its unit. The table of kinds in the specification states it.

[rdflib-pin]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/pyproject.toml#L7
[parse-turtle]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/kernel/batch.py#L68
[renamed]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/checkpoint.py#L300-L310
[query-view]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/kernel/index_view.py#L50-L66
[saved-view]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/read.py#L215-L216
[stored-as-staged]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/checkpoint.py#L326-L334
[memory-as-written]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/ontology/memory.ttl#L196
[observed-literal]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/api.py#L186
[zoned-time]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/checkpoint.py#L199-L209
