# Consistency check: the decision records

`check.py` holds the documents of text fidelity against each other. The rules that hold `../intent.md` and `../spec.md` together are described in the section "Consistency check" of `../spec.md`, with the command that runs the check. This file describes the rules for the decision records in `../adr/`.

Each bullet of the section "Decisions to record" of `../spec.md` is a decision the specification names. A decision record is a file of `../adr/`. It names its decision in one line that starts with `Decision of the specification:` followed by the text of the bullet, unchanged.

The graph adds no term of its own for them: a decision is a `skos:Concept` in a scheme of its own, as the range of `dev:decidesAbout` in the vartari ontology is, and a record is a `prov:Entity` with a `dc:date`, linked to its decision by `prov:wasDerivedFrom`.

| Shape | Statement checked |
| --- | --- |
| `RecordIsOfNamedDecision` | Every decision record is the record of exactly one decision, and the specification names that decision. |
| `DecisionHasAtMostOneRecord` | Every decision the specification names has at most one record. |

Each shape has a negative control in `check.py`: the graph is changed so that this shape and no other must fail, and the check requires exactly that.

Statements that are not written as a rule:

| Statement | Why no rule | Check that covers it |
| --- | --- | --- |
| A file of `../adr/` is named `YYYY-MM-DD-«name».md`, and names one decision. | A file that breaks either has no node in the graph, so no shape can see it. | `check.py` reports each such file as a problem. This check has no negative control. |
| The line that names the decision gives the text of the bullet unchanged. | The graph names a decision by its text without letter case and punctuation, as it names every item. | `check.py` compares the two texts and reports a difference as a problem. This check has no negative control. |
| Each of the two shapes has a negative control. | A negative control needs a record to change, and a folder without a readable record gives none. | `check.py` then reports that the shapes have no negative control. |
| A record has the sections "Context and problem", "Decision drivers", "Considered options", "Decision outcome" and "Consequences", in this order. | The graph holds no section of a document. | `check.py` compares the headings of each record. This check has no negative control. |
| The date in the name of a record is the day the record was written. | The graph holds no history of a file. | Review, and the history of the repository. |
| A record states what the specification decided, and its reasons hold against the code and the standards it cites. | The meaning of prose is not in the graph. | Review by a reader who did not write it. |
| A locator points at the lines it describes. | The graph holds no file contents. | The same review, and the commit each locator names. |
