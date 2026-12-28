# Decision record: line breaks are kept

Subject: `engine/src/vartari/`. Specification: `../spec.md`, whose terms this record uses.

Decision of the specification: Line breaks are kept: in words as code points, and in a Turtle document as part of the lexical form.

Source lines are read at commit `ccc2f8925bcf4bfdefdb78e15b5689d4077add9a`. The standards and the documentation of Python were read on 2026-12-28.

## Context and problem

One function reads both the body file of a checkpoint and a Turtle file ([cli.py lines 210 to 214][read-source]). It passes a setting for line breaks on to the runtime. For the body file of a checkpoint the setting keeps every line break ([cli.py line 323][read-body]). For a Turtle file no setting is given ([cli.py line 236][read-turtle-propose], [cli.py line 316][read-turtle-note]), and the runtime then converts: the documentation of Python says that lines "can end in '\n', '\r', or '\r\n', and these are translated into '\n' before being returned to the caller" (https://docs.python.org/3/library/functions.html#open). A carriage return followed by a line feed becomes a line feed, and a carriage return alone becomes a line feed, also inside a literal.

Replay repeats the difference. It reads the file of a staging step with the conversion, compares the converted text with the staged entries and stages the converted text ([replay.py lines 233 to 239][replay-staged]), and it reads the body file of a checkpoint step without it ([replay.py lines 244 to 245][replay-compiled]).

The conversion is in no output. The intent lists the case as "The same entry treats line breaks in two ways". The question is what the contract says about a line break in each kind of text.

## Decision drivers

- The rule in force compares the words of a discourse unit by code point (`../intent.md`, section "Constraints"). A carriage return is the code point U+000D.
- RDF 1.1 Turtle lets a literal hold a line break: the grammar of the two long forms of a string excludes neither a line feed nor a carriage return (https://www.w3.org/TR/turtle/#grammar-production-STRING_LITERAL_LONG_QUOTE), while a literal in the short form with the same quotation mark "may not contain the characters \", LF, or CR" (https://www.w3.org/TR/turtle/#turtle-literals). The standard states no conversion of line breaks. A line break inside a long string is therefore part of the lexical form.
- A literal of a Turtle statement is compared by literal term equality, lexical form included (the decision record `2026-12-28-literal-comparison.md` of this folder, and the section "Kinds of text" of the specification).
- Between the tokens of a Turtle document a line break is white space, and the graph does not depend on it. A carriage return alone counts as one: a comment continues "to the end of line (marked by characters U+000D or U+000A)" (https://www.w3.org/TR/turtle/#sec-grammar-comments).
- No transformation is silent (`../intent.md`, section "Success criteria").

## Considered options

- **Convert every line break to a line feed on every route.**
  - For: one form in the store, and the same words saved on two platforms get one content address.
  - Against: it changes code points of the words, against the rule in force, and it changes the lexical form of a literal. To be allowed it would have to be a listed transformation that is reported for every text with a carriage return.
- **Keep line breaks in words and convert them in a Turtle file, as today.**
  - For: nothing changes for existing callers.
  - Against: one entry keeps two rules, the stored literal is not term-equal to the literal as written, and the caller is not told.
- **Keep line breaks on both routes.**
  - For: no difference between the source end and the stored end, so nothing to list and nothing to report. One rule for every file.
  - Against: the same words with two kinds of line break are two texts with two content addresses, and a caller who wants one form has to convert before handing the text over. The conversion also hides a fault of the library today. When rdflib 7.6.0 parses a Turtle document given as a string, a comment that ends in a carriage return alone runs on to the next line feed, so the statement after it is lost without an error, and a carriage return alone between two tokens outside a comment is not taken as white space, so the document is refused. Without the conversion the engine has to parse such a document as the standard reads it.

## Decision outcome

The third option. In `given words` and `session words` every code point is compared, so a carriage return stays. In a Turtle document a line break inside a literal belongs to its lexical form, so reading the document changes none. No transformation for line breaks is on the list of allowed transformations, so each conversion is a defect (`closed-list`).

The first option is rejected because it needs a transformation of the words that the rule in force does not have. The second is rejected because it is the case the intent asks to decide, and it changes a literal without telling the caller.

## Consequences

- The conversion on reading a Turtle file, and the comparison after conversion in replay, are the defect `turtle-line-breaks` of the specification. The plan has to close both.
- A Turtle file has to be parsed so that a carriage return alone ends a comment and separates tokens. A test of the engine already asks this of a file ([test_checkpoint.py lines 98 to 108][carriage-return-test]), and it passes today because the conversion turns each carriage return into a line feed. The same holds for a document on standard input wherever the runtime hands the carriage returns on.
- What gets harder: a text that passed an editor or a tool that changes line breaks arrives as another text. That change happens before vartari receives the text and is outside the contract.
- A store written before the contract can hold a literal with a line feed where a carriage return and a line feed were written. It is left as it is (`earlier-records`).

[read-source]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L210-L214
[read-body]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L323
[read-turtle-propose]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L236
[read-turtle-note]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L316
[carriage-return-test]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/tests/acceptance/test_checkpoint.py#L98-L108
[replay-staged]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/replay.py#L233-L239
[replay-compiled]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/replay.py#L244-L245
