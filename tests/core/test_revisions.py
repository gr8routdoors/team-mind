"""How the pieces of an edited text are found again, with their feedback."""

import pytest

from team_mind_mcp.revisions import match_pieces
from team_mind_mcp.storage import StorageAdapter

KEYS = "Rotate the signing keys every quarter."
LUNCH = "The office lunch is on Friday."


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
def test_pieces_are_found_again(old, new, matches):
    # Given the pieces of a text and those of its new version
    # When they are matched
    # Then each new piece gets the old one that it was
    assert match_pieces(old, new) == matches


def test_an_edited_piece_of_a_long_text_is_found():
    # Given a long text whose paragraphs share many of their words
    old = [f"See the section about topic{n} for the details." for n in range(500)]
    new = [text.replace("details", "background") for text in reversed(old)]

    # When every paragraph is edited and moved
    # Then each is found by the word that is its own
    assert match_pieces(old, new) == list(reversed(range(500)))


def test_words_that_are_everywhere_do_not_tell_which_piece_it_was():
    # Given a long text whose paragraphs share many of their words
    old = [f"See the section about topic{n} for the details." for n in range(500)]

    # When all of them give way to one that has only those words in common with them
    # Then that one is new
    assert match_pieces(old, ["See the section about it for the details."]) == [None]


@pytest.fixture
def storage(tmp_path):
    """A database with a document in two segments."""
    adapter = StorageAdapter(str(tmp_path / "database.sqlite"))
    adapter.initialize()
    save_document(adapter)
    yield adapter
    adapter.close()


def save_document(storage: StorageAdapter, plugin: str = "p") -> list[int]:
    """Save a document with the segments "one" and "two", and return their ids."""
    parent = storage.save_parent("file:///a", plugin, "source", {})
    return [
        storage.save_payload(
            f"file:///a#{text}",
            {"text": text},
            [0.1] * 768,
            plugin=plugin,
            record_type="piece",
            parent_id=parent,
            initial_score=0.5,
        )
        for text in ("one", "two")
    ]


def test_feedback_can_be_read_and_given_to_the_new_segment(storage):
    # Given a document of which the second segment is rated and hidden
    [_, rated] = storage.get_document_with_segments(1)["segments"]
    before = storage.update_weight(rated["id"], 4, tombstone=True)

    # When its feedback is read and it is stored again
    segments = storage.read_segment_feedback("file:///a", "p", "source")
    storage.delete_by_uri("file:///a", "p", "source")
    [_, new_id] = save_document(storage)
    storage.restore_feedback(new_id, segments[1]["feedback"])

    # Then the new segment has the same feedback, and the next rating builds on it
    assert [segment["metadata"]["text"] for segment in segments] == ["one", "two"]
    assert segments[0]["feedback"] is None
    [_, after] = storage.read_segment_feedback("file:///a", "p", "source")
    assert after["feedback"] == {
        "doc_id": new_id,
        "usage_score": before["usage_score"],
        "signal_count": before["signal_count"],
        "tombstoned": before["tombstoned"],
        "last_accessed": before["last_accessed"],
    }
    assert storage.update_weight(new_id, 0)["usage_score"] == 2.25


def test_the_reasons_follow_the_feedback_to_a_document_with_another_uri(storage):
    # Given a rated segment, and the document that replaces its document elsewhere
    storage.update_weight(2, 4, reason="right")
    [segment, _] = storage.read_segment_feedback("file:///a", "p", "source")
    parent = storage.save_parent("file:///renamed", "p", "source")
    new_id = storage.save_payload(
        "file:///renamed#0", {}, [0.1] * 768, "p", "piece", parent_id=parent
    )

    # When the new segment gets the feedback
    storage.restore_feedback(new_id, segment["feedback"])

    # Then the reason is listed for the new document, and no more for the old one
    [entry] = storage.read_feedback_log(["file:///renamed"], limit=5)
    assert (entry["doc_id"], entry["reason"]) == (new_id, "right")
    assert storage.read_feedback_log(["file:///a"], limit=5) == []


def test_feedback_from_before_ratings_were_counted_is_read(storage):
    # Given a rating by an older version, which didn't store the number of ratings
    storage.update_weight(2, 4)
    storage._conn.execute("UPDATE doc_weights SET signal_count = 0")

    # When the feedback is read
    [rated, _] = storage.read_segment_feedback("file:///a", "p", "source")

    # Then the rating is there
    assert rated["feedback"]["usage_score"] == 4.5


def test_only_the_feedback_of_that_plugin_is_read(storage):
    # Given a document of another plugin at the same URI
    save_document(storage, plugin="other")

    # When the feedback on one of the two is read
    # Then it lists the segments of that one
    assert len(storage.read_segment_feedback("file:///a", "p", "source")) == 2
    assert storage.read_segment_feedback("file:///b", "p", "source") == []


def test_feedback_for_a_missing_record_is_refused(storage):
    # Given feedback on a record that is gone
    feedback = {
        "doc_id": 98,
        "usage_score": 4,
        "signal_count": 1,
        "tombstoned": False,
        "last_accessed": None,
    }

    # When it is given to that record
    # Then it is refused
    with pytest.raises(ValueError, match="No weight entry"):
        storage.restore_feedback(99, feedback)
