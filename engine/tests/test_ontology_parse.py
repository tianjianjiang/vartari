from pathlib import Path

import pytest

from vartari.ontology import OntologyParseError, tbox_graph

GOOD_TTL = b"<urn:x:a> <urn:x:p> <urn:x:b> .\n"


@pytest.mark.parametrize(
    ("content", "line"),
    [
        (b"<urn:x:a> <urn:x:p> <urn:x:b> .\n\n<urn:x:a> <urn:x:p> <urn:x:b> <urn:x:c> .\n", 3),
        (b'<urn:x:a> <urn:x:p> <urn:x:b> .\n<urn:x:a> <urn:x:p> "\xff" .\n', 2),
        (b"<urn:x:a> <urn:x:p> <urn:x:b> .\n<urn:x:a> <urn:x:p>", 2),
        (b'<urn:x:a> <urn:x:p> <urn:x:b> .\n<urn:x:a> <urn:x:p> "cut', 2),
        (b'<urn:x:a> <urn:x:p> <urn:x:b> .\n<urn:x:a> <urn:x:p> """cut\nmore', 3),
        (b'<urn:x:a> <urn:x:p> <urn:x:b> .\n<urn:x:a> <urn:x:p> "a"@en1 .\n\n', 2),
        (b"<urn:x:a> <urn:x:p> <urn:x:b> .\n<urn:x:a> <urn:x:p> <urn:x:\\UFFFFFFFF> .\n\n", 2),
    ],
    ids=[
        "syntax-error",
        "not-utf8",
        "ends-after-the-predicate",
        "ends-inside-a-string",
        "ends-inside-a-long-string",
        "bad-language-tag",
        "bad-code-point",
    ],
)
def test_should_name_the_file_and_the_line_when_an_ontology_file_does_not_parse(
    tmp_path: Path, content: bytes, line: int
) -> None:
    (tmp_path / "memory.ttl").write_bytes(GOOD_TTL)
    (tmp_path / "development.ttl").write_bytes(content)
    with pytest.raises(OntologyParseError) as refused:
        tbox_graph(tmp_path)
    assert (refused.value.file, refused.value.line) == ("development.ttl", line)
