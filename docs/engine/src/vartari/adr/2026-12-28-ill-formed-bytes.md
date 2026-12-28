# Decision record: a byte that is not UTF-8 is replaced and reported in an argument and on standard input, and refused in a file

Subject: `engine/src/vartari/`. Specification: `../spec.md`, whose terms this record uses.

Decision of the specification: A byte that is not UTF-8 is replaced and reported in an argument and on standard input, and refused in a file.

Source lines are read at commit `ccc2f8925bcf4bfdefdb78e15b5689d4077add9a`. The standards and the documentation of Python were read on 2026-12-28.

## Context and problem

The source end of `given words` is bytes read as UTF-8. Bytes can fail to be UTF-8: the Unicode glossary calls such bytes an ill-formed code unit sequence (https://www.unicode.org/glossary/#ill_formed_code_unit_sequence). vartari receives given words by three routes, and today each treats such bytes in its own way.

- An argument. The runtime decodes the arguments before vartari runs: "On Unix, command line arguments are passed by bytes from OS. Python decodes them with filesystem encoding and “surrogateescape” error handler" (https://docs.python.org/3.14/library/sys.html#sys.argv). That handler works byte by byte: "On decoding, replace byte with individual surrogate code ranging from U+DC80 to U+DCFF" (https://docs.python.org/3.14/library/codecs.html#error-handlers). vartari then replaces every surrogate code point with U+FFFD and counts them ([scalar_text.py lines 7 to 8][scalar-text]), and the output lists the record and the number under `replaced` ([cli.py lines 217 to 218][replaced-json]).
- Standard input, which carries given words when the body of a checkpoint is read from it. vartari reads it as the runtime opened it ([cli.py lines 210 to 214][read-source]), and the runtime chooses the encoding and the error handling from the locale and from its own settings. With Python 3.14 on macOS, a byte that is not UTF-8 ends the command with a refusal under the locale `en_US.UTF-8`, arrives as a surrogate and is replaced like a byte of an argument under the locales `C`, `POSIX` and `C.UTF-8`, and is read as a character of Latin-1 without any report under `en_US.ISO8859-1`.
- A file. A `--body` file is opened as UTF-8 with strict error handling ([cli.py lines 210 to 214][read-source]). A byte that is not UTF-8 raises an error of the decoder, which the command line catches with the other refusals ([cli.py lines 55 to 66][refused-errors], [cli.py lines 436 to 438][refusal]). The command ends with an error and stores nothing.

The skill states the first and the third route and, for the second, that the replacement applies "in standard input where the locale lets them through" ([SKILL.md lines 231 to 235][skill-rule]). The question is which outcome the contract gives each route.

## Decision drivers

- The rule in force stays in force until the contract replaces it by name (`../intent.md`, section "Constraints"): a byte that is not UTF-8 in an argument or in standard input becomes U+FFFD. The skill, which holds that rule, adds that "each such byte becomes U+FFFD" and that "A `--body` file that is not UTF-8 is refused" ([SKILL.md lines 231 to 235][skill-rule]).
- The Unicode Standard, version 16.0, conformance clause C10: "When a process interprets a code unit sequence which purports to be in a Unicode character encoding form, it shall treat ill-formed code unit sequences as an error condition and shall not interpret such sequences as characters." The text under it gives two examples of a conformant treatment: "by signaling an error or representing the code unit with a marker such as U+FFFD REPLACEMENT CHARACTER", and adds: "Silently ignoring ill-formed sequences is strongly discouraged" (https://www.unicode.org/versions/Unicode16.0.0/core-spec/chapter-3/). Refusing and replacing are the two examples the standard gives. Dropping the byte without a sign is what it discourages.
- An argument reaches vartari already decoded. A byte that was not UTF-8 is a surrogate code point by then, which the words of a discourse unit cannot hold (`surrogate replacement`). The runtime could give the byte back, but a byte that is no text has no place in the stored end either.
- For words that are text apart from a few bytes, a replacement keeps every code point that was text and tells the caller how many bytes were not. A refusal stores nothing of them.
- Bytes that are not UTF-8 can be a text in another encoding altogether, and such a text can fail at every character outside ASCII. Replacing stores it with U+FFFD, or with a wrong character, in their place.
- No transformation is silent (`../intent.md`, section "Success criteria").
- The outcome of one input shall not depend on the locale: the source end is the bytes read as UTF-8.

## Considered options

- **Refuse on every route.**
  - For: one rule, and no stored text differs from its source end because of such a byte.
  - Against: it ends the rule in force for arguments and standard input, which the intent keeps until the contract replaces it by name. It stores nothing of words that are text apart from a few bytes, where a report tells the caller what happened.
- **Replace and report on every route.**
  - For: one rule, and no input is turned away for such a byte.
  - Against: it ends the rule in force for a file. A file in another encoding would be stored with U+FFFD, or with a wrong character, in place of its characters outside ASCII.
- **Replace and report in an argument and on standard input, refuse in a file.**
  - For: the rule in force stays. Words handed over as an argument or on standard input are stored apart from the bytes that were no text, and a file that is not UTF-8 is sent back before anything of it is stored.
  - Against: two outcomes for one kind of text, and the caller has to know the route. The same bytes are stored through a pipe and refused as a file. The line between the two outcomes is the one the rule in force draws and does not follow from the bytes: an argument in another encoding is stored with replacement characters, and a file with one wrong byte is turned away.

## Decision outcome

The third option, for `given words`. A byte that is not UTF-8 in an argument or on standard input is replaced by U+FFFD under the transformation `ill-formed byte replacement`, and the output lists the record and the number of code points under `replaced`. A file that is not UTF-8 is refused under `ill-formed file`, and nothing of it is stored. Standard input is read as UTF-8 whatever the locale is, so the outcome on that route is always the replacement.

The first option is rejected because it gives up the rule in force, which the intent keeps, and stores nothing where a report tells the caller what happened. The second is rejected because it gives up the rule in force for a file and stores a file in another encoding with replacement characters in place of its own.

## Consequences

- A `--body` file that is not UTF-8 is already refused, and nothing of it is stored. An argument is already replaced and reported wherever the runtime decodes arguments as UTF-8, apart from the defects of the report named below. Standard input does not behave as decided: its outcome follows the locale, which is the defect `input-follows-locale` of the specification. The plan has to make standard input one route with one outcome.
- On macOS the runtime decodes arguments as UTF-8 by default. On other platforms the documentation of Python 3.14 lets the encoding of the locale decide in some cases (https://docs.python.org/3.14/c-api/init_config.html#c.PyConfig.filesystem_encoding). How an argument is then read under a locale that is not UTF-8 was not run, and the specification lists no defect for it.
- The number reported is the number of bytes replaced, one U+FFFD for each. The Unicode Standard describes another practice, "U+FFFD Substitution of Maximal Subparts", which gives one U+FFFD for a cut sequence of several bytes, and says that it "does not require this practice for conformance" (https://www.unicode.org/versions/Unicode16.0.0/core-spec/chapter-3/). The count of vartari is the one of the rule in force, one U+FFFD for each byte, on both routes.
- `replaced` does not yet say which transformation changed the text, and the error of the refusal does not name `ill-formed file`. Both are part of the defect `report-without-name`. When a command ends with an error after it stored the text, `replaced` is not printed at all, which is the defect `report-lost-on-error`.
- What gets easier: a caller who hands over words as an argument or on standard input is not turned away for a byte that is not UTF-8, and reads in the output how many bytes were replaced. A caller who hands over a file learns that it is not UTF-8 before anything of it is stored. On standard input one input gives one outcome under every locale.
- What gets harder: a caller has to know that the same bytes are treated differently by route, and the skill has to say so in the terms of the contract. A stored U+FFFD does not tell which byte it replaced. The bytes are not kept.
- By the specification the refusal holds at every entry that reads a file of given words. A session file is another kind, `session words`, and the specification refuses its bytes that are not UTF-8 under `ill-formed session file`.

[scalar-text]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/scalar_text.py#L7-L8
[replaced-json]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L217-L218
[read-source]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L210-L214
[refused-errors]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L55-L66
[refusal]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/engine/src/vartari/cli.py#L436-L438
[skill-rule]: https://github.com/tianjianjiang/vartari/blob/ccc2f8925bcf4bfdefdb78e15b5689d4077add9a/skills/vartari/SKILL.md#L231-L235
