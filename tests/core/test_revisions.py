"""How the pieces of an edited text are found again, with their feedback."""

import pytest
from stored import hide, rate, run_sql, save_parent, save_record

from team_mind_mcp.revisions import Piece, match_pieces
from team_mind_mcp.storage import RecordFeedback, SegmentFeedback, StorageAdapter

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


# --- The feedback on a piece ---


def save_document(
    storage: StorageAdapter, uri: str = "file:///a", *, plugin: str = "notes"
) -> tuple[int, int]:
    """Save a document with the segments "one" and "two", and return their ids."""
    parent = save_parent(storage, uri, plugin=plugin)
    one, two = (
        save_record(
            storage,
            f"{uri}#{text}",
            {"text": text},
            plugin=plugin,
            parent_id=parent,
            starting_score=0.5,
        )
        for text in ("one", "two")
    )
    return one, two


def feedback_on(segment: SegmentFeedback) -> RecordFeedback:
    """The feedback on a segment, which has to have some."""
    assert segment["feedback"] is not None
    return segment["feedback"]


async def test_feedback_can_be_read_and_given_to_the_new_segment(
    storage: StorageAdapter,
) -> None:
    # Given a document of which the second segment is rated and hidden
    _, rated = save_document(storage)
    await rate(storage, rated, 4)
    score = await hide(storage, rated)

    # When its feedback is read
    one, two = storage.read_segment_feedback("file:///a", "notes", "document")

    # Then only that segment has any
    assert one == {"record_type": "note", "metadata": {"text": "one"}, "feedback": None}
    given: RecordFeedback = {
        "doc_id": rated,
        "usage_score": score.score,
        "signal_count": score.ratings,
        "tombstoned": score.hidden,
        "last_accessed": score.last_feedback_at,
    }
    assert two == {
        "record_type": "note",
        "metadata": {"text": "two"},
        "feedback": given,
    }

    # When the document is stored again and the new segment gets it
    storage.delete_by_uri("file:///a", "notes", "document")
    _, new = save_document(storage)
    storage.restore_feedback(new, given)

    # Then the new segment has the same feedback, and the next rating builds on it
    _, two = storage.read_segment_feedback("file:///a", "notes", "document")
    assert two["feedback"] == {**given, "doc_id": new}
    assert (await rate(storage, new, 0)).score == 2.25


async def test_the_reasons_follow_the_feedback_to_a_document_with_another_uri(
    storage: StorageAdapter,
) -> None:
    # Given a rated segment, and the document that replaces its document elsewhere
    rated, _ = save_document(storage)
    await rate(storage, rated, 4, reason="right")
    one, _ = storage.read_segment_feedback("file:///a", "notes", "document")
    new, _ = save_document(storage, "file:///renamed")

    # When the new segment gets the feedback
    storage.restore_feedback(new, feedback_on(one))

    # Then the reason is listed for the new document, and no more for the old one
    [entry] = await storage.feedback_at(["file:///renamed"], limit=5)
    assert (entry.record_id, entry.reason) == (new, "right")
    assert await storage.feedback_at(["file:///a"], limit=5) == []


async def test_feedback_from_before_ratings_were_counted_is_read(
    storage: StorageAdapter,
) -> None:
    # Given a rating by an older version, which didn't store the number of ratings
    rated, _ = save_document(storage)
    await rate(storage, rated, 4)
    run_sql(storage, "UPDATE doc_weights SET signal_count = 0")

    # When the feedback is read, then the rating is there
    one, _ = storage.read_segment_feedback("file:///a", "notes", "document")
    assert feedback_on(one)["usage_score"] == 4.5


async def test_only_the_feedback_on_that_document_is_read(
    storage: StorageAdapter,
) -> None:
    # Given documents of two plugins at the same URI, of which one is rated
    save_document(storage)
    rated, _ = save_document(storage, plugin="other")
    await rate(storage, rated, 4)

    # When the feedback on the other one is read, then it has its own segments only
    assert storage.read_segment_feedback("file:///a", "notes", "document") == [
        {"record_type": "note", "metadata": {"text": "one"}, "feedback": None},
        {"record_type": "note", "metadata": {"text": "two"}, "feedback": None},
    ]

    # And a URI that isn't stored has none
    assert storage.read_segment_feedback("file:///b", "notes", "document") == []


async def test_feedback_for_a_missing_record_is_refused(
    storage: StorageAdapter,
) -> None:
    # Given feedback on a record
    rated, _ = save_document(storage)
    await rate(storage, rated, 4)
    one, _ = storage.read_segment_feedback("file:///a", "notes", "document")

    # When it is given to a record that isn't there, then it is refused
    with pytest.raises(ValueError, match="No weight entry for doc_id=99"):
        storage.restore_feedback(99, feedback_on(one))
