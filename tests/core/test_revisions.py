"""How the pieces of an edited text are found again, with their feedback."""

import pytest

from team_mind_mcp.revisions import Piece, match_pieces

KEYS = "Rotate the signing keys every quarter."
LUNCH = "The office lunch is on Friday."


# --- Which piece is which ---


def texts(pieces: list[str]) -> list[Piece]:
    """Pieces that are all of one kind."""
    return [Piece("text", each) for each in pieces]


@pytest.mark.parametrize(
    ("old", "new", "matches"),
    [
        pytest.param([KEYS, LUNCH], [LUNCH, KEYS], [1, 0], id="moved"),
        pytest.param([KEYS], ["Hello", KEYS], [None, 0], id="one added"),
        pytest.param([KEYS, LUNCH], [LUNCH], [1], id="one removed"),
        pytest.param(
            [KEYS, LUNCH],
            ["The office lunch is on Monday.", "Rotate the signing keys every month."],
            [1, 0],
            id="edited and moved",
        ),
        pytest.param([KEYS], [LUNCH], [None], id="replaced by something else"),
        pytest.param([KEYS], [KEYS.replace(" ", "\n")], [0], id="reflowed"),
        pytest.param(["A", "A", "B"], ["A", "B", "A"], [0, 2, 1], id="repeated"),
        pytest.param(["---"], ["***"], [None], id="no words"),
        pytest.param(
            [KEYS],
            [KEYS, "Rotate the backup keys every quarter."],
            [0, None],
            id="a similar one added",
        ),
        pytest.param(
            [KEYS],
            ["Rotate the keys.", "Rotate the signing keys every month."],
            [None, 0],
            id="the most similar one wins",
        ),
        pytest.param(
            ["Check it now", "Check it now!"],
            ["Hello", "Check it now."],
            [None, 1],
            id="of equals, the nearest one wins",
        ),
        pytest.param(
            ["署名鍵を毎月交換する"], ["署名鍵を毎年交換する"], [0], id="no spaces"
        ),
        pytest.param(
            ["API の認証には Bearer トークンを使用します。"],
            ["CLI の設定には YAML ファイルを使用します。"],
            [None],
            id="something else without spaces",
        ),
        pytest.param(["a b c d"], ["a b x y"], [0], id="half of the words"),
        pytest.param(["a b c d e"], ["a b x y z"], [None], id="less than half"),
        pytest.param([], [KEYS], [None], id="nothing before"),
        pytest.param([KEYS], [], [], id="nothing left"),
    ],
)
def test_pieces_are_found_again(
    old: list[str], new: list[str], matches: list[int | None]
) -> None:
    # Given the pieces of a text and those of its new version
    # When they are matched, then each new piece gets the old one that it was
    assert match_pieces(texts(old), texts(new)) == matches


@pytest.fixture
def long_text() -> list[str]:
    """Many paragraphs that share most of their words."""
    return [f"See the section about topic{n} for the details." for n in range(500)]


def test_an_edited_piece_of_a_long_text_is_found(long_text: list[str]) -> None:
    # Given a long text of which every paragraph is edited and moved
    new = [text.replace("details", "background") for text in reversed(long_text)]

    # When they are matched, then each is found by the word that is its own
    assert match_pieces(texts(long_text), texts(new)) == list(reversed(range(500)))


def test_words_that_are_everywhere_do_not_tell_which_piece_it_was(
    long_text: list[str],
) -> None:
    # Given a long text that gives way to one paragraph with only its common words
    new = ["See the section about it for the details."]

    # When they are matched, then that one is new
    assert match_pieces(texts(long_text), texts(new)) == [None]


def test_a_piece_of_another_kind_is_another_piece() -> None:
    # Given a heading and an item with the same text
    old = [Piece("heading", KEYS), Piece("item", KEYS)]

    # When only the item is left, or an edit of it
    same = [Piece("item", KEYS)]
    edited = [Piece("item", "Rotate the signing keys every month.")]

    # Then it is found as the item that it was, and the heading is gone
    assert match_pieces(old, same) == [1]
    assert match_pieces(old, edited) == [1]
    assert match_pieces(old[:1], same) == [None]
    assert match_pieces(old[:1], edited) == [None]


def test_a_piece_of_data_is_found_only_as_it_was() -> None:
    # Given two pieces that share what their fields are called
    old = [
        Piece("task", '{"done": false, "title": "water"}', is_text=False),
        Piece("task", '{"done": false, "title": "sweep"}', is_text=False),
    ]

    # When the first gives way to another one, and the second moves up
    new = [old[1], old[0]._replace(text='{"done": false, "title": "taxes"}')]

    # Then that other one is new
    assert match_pieces(old, new) == [1, None]
