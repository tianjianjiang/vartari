import pytest

from vartari.scalar_text import scalar_value_text

HIGH = "\ud83d"
LOW = "\ude00"
REPLACEMENT = 0xFFFD


@pytest.mark.parametrize(
    ("text", "replaced_positions"),
    [
        (f"ok {HIGH}", [3]),
        (f"{LOW} ok", [0]),
        (f"a{HIGH}b{LOW}c", [1, 3]),
        (f"a{HIGH}{LOW}c", [1, 2]),
        ("\ud800\udbff\udc00\udfff", [0, 1, 2, 3]),
        ("a whole pair \U0001f600 stays", []),
        ("next to the range \ud7ff\ue000", []),
        ("no such code point, 逐字\u0000\ufffd\uffff", []),
        ("", []),
    ],
)
def test_should_replace_each_surrogate_code_point_and_keep_every_other_position(
    text: str, replaced_positions: list[int]
) -> None:
    scalar, replaced = scalar_value_text(text)
    assert [ord(point) for point in scalar] == [
        REPLACEMENT if position in replaced_positions else ord(point) for position, point in enumerate(text)
    ]
    assert replaced == len(replaced_positions)
