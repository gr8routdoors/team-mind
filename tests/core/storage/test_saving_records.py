"""
What a store keeps of a record, whichever way it is saved.

SPEC-001 / STORY-002: Embedded Storage Engine
SPEC-004 / STORY-004: Decay Policy of a Record Type
SPEC-007 / STORY-003: Starting Score
SPEC-011 / STORY-002: Save a Parent Document
SPEC-011 / STORY-003: Save a Segment with Its Parent
SPEC-012 / STORY-002: Save a Record without a Vector
"""

import pytest
from stored import (
    ANY_VECTOR,
    find_all,
    find_nearest,
    find_uris,
    hide,
    rate,
    save_parent,
    save_record,
    vector,
)
from stores import StoreUnderTest

from team_mind_mcp.storage import (
    DocumentDraft,
    RecordDraft,
    RecordKey,
    RecordNotFoundError,
    RecordStore,
    SourceDraft,
    StoredVersion,
)

KEY = RecordKey("note://1", "notes", "note")

both_kinds = pytest.mark.parametrize(
    "near",
    [pytest.param(ANY_VECTOR, id="with a vector"), pytest.param(None, id="without")],
)


# --- The record itself ---


@both_kinds
async def test_a_record_can_be_read_as_it_was_saved(
    records: RecordStore, near: list[float] | None
) -> None:
    """SPEC-001 / STORY-002 / AC-003: Save Payload"""
    # Given a store that isn't empty
    await save_record(records, "note://other")

    # When a record is saved with metadata of every kind
    metadata = {"author": "Ada", "tags": ["a", "b"], "size": {"cm": 1.5}, "no": None}
    saved = await save_record(
        records,
        "note://1",
        metadata,
        near=near,
        plugin="recipes",
        record_type="recipe",
        content_hash="abc123",
        plugin_version="1.2.3",
    )

    # Then all of it can be read under its URI
    [document] = await records.documents_at("note://1")
    assert (document.id, document.metadata) == (saved, metadata)
    assert (document.plugin, document.record_type) == ("recipes", "recipe")
    assert await records.versions_at("note://1", "recipes") == [
        StoredVersion(
            id=saved,
            record_type="recipe",
            content_hash="abc123",
            plugin_version="1.2.3",
        )
    ]


async def test_a_document_can_be_read_as_it_was_saved(records: RecordStore) -> None:
    """
    SPEC-011 / STORY-002 / AC-001, AC-002, AC-006: A Parent Is a Record of Its Own
    SPEC-011 / STORY-002 / AC-003, AC-004: It Has Neither a Vector nor a Weight
    """
    # When a document is saved that only holds its segments
    saved = await save_parent(
        records, metadata={"title": "Page"}, content_hash="h", plugin_version="2.0.0"
    )

    # Then it can be read under its URI, but no search finds it
    [document] = await records.documents_at("note://1")
    assert (document.id, document.metadata) == (saved, {"title": "Page"})
    [version] = await records.versions_at("note://1", "notes")
    assert (version.content_hash, version.plugin_version) == ("h", "2.0.0")
    assert await find_all(records) == []
    assert await find_uris(records) == []


async def test_what_was_saved_without_a_version_has_the_lowest(
    records: RecordStore,
) -> None:
    """SPEC-011 / STORY-002 / AC-005: Optional Fields Have Defaults"""
    # When a record and a document are saved without the version of their plugin
    await records.save(RecordDraft(key=KEY, metadata={}, content_hash=""))
    document = DocumentDraft(
        key=RecordKey("note://1", "notes", "document"), metadata={}, content_hash=""
    )
    nothing = await records.find_source(document.key)
    await records.replace_source(
        SourceDraft(document, segments=[]), replacing=nothing.revision
    )

    # Then both have the lowest one
    versions = await records.versions_at("note://1", "notes")
    assert [version.plugin_version for version in versions] == ["0.0.0", "0.0.0"]


async def test_a_record_keeps_its_vector(records: RecordStore) -> None:
    """SPEC-001 / STORY-002 / AC-003: Save Payload"""
    # Given two records with different vectors
    first = await save_record(records, near=vector(1.0, 2.0))
    second = await save_record(records, "note://2", near=vector(-3.0))

    # When each vector is searched for, then its own record is exactly there
    for record, its_own in ((first, vector(1.0, 2.0)), (second, vector(-3.0))):
        [nearest] = await find_nearest(records, its_own, limit=1)
        assert nearest.id == record
        assert nearest.distance == pytest.approx(0, abs=1e-6)


# --- Its parent ---


@both_kinds
async def test_a_segment_is_stored_with_its_parent(
    records: RecordStore, near: list[float] | None
) -> None:
    """
    SPEC-011 / STORY-003 / AC-003: The Parent Is Stored if It Exists
    SPEC-011 / STORY-003 / AC-001, AC-004: No Parent unless One Is Given
    """
    # Given two documents
    await save_parent(records, "file:///other.md")
    parent = await save_parent(records, "file:///page.md")

    # When a record is saved as a segment of the second, and another by itself
    await save_record(records, "file:///page.md#1", near=near, parent_id=parent)
    await save_record(records, "note://1", near=near)

    # Then only the first has a parent, which is that one
    segment, alone = await find_all(records)
    assert (segment.parent_id, alone.parent_id) == (parent, None)


@both_kinds
async def test_a_segment_of_an_unknown_document_is_refused(
    records: RecordStore, near: list[float] | None
) -> None:
    """SPEC-011 / STORY-003 / AC-002: An Unknown Parent Is an Error"""
    # When a record is saved as a segment of a document that isn't there
    with pytest.raises(RecordNotFoundError, match="9999"):
        await save_record(records, near=near, parent_id=9999)

    # Then nothing is stored
    assert await records.documents_at("note://1") == []
    assert await find_all(records) == []


async def test_a_record_cannot_be_its_own_parent(records: RecordStore) -> None:
    # Given a record
    record = await save_record(records)

    # When it is made a segment of itself, then that is refused, and it stays alone
    with pytest.raises(ValueError, match="its own parent"):
        await save_record(records, parent_id=record)
    [found] = await find_all(records)
    assert found.parent_id is None


# --- Its score ---


@pytest.mark.parametrize(
    ("score", "half_life_days", "score_left"),
    [
        pytest.param(0.0, None, 0.0, id="no score"),
        pytest.param(0.8, None, 0.8, id="a score that stays"),
        pytest.param(0.8, 30.0, 0.4, id="a score that fades"),
    ],
)
@both_kinds
async def test_a_new_record_has_a_score_but_no_rating(
    store: StoreUnderTest,
    records: RecordStore,
    near: list[float] | None,
    score: float,
    half_life_days: float | None,
    score_left: float,
) -> None:
    """
    SPEC-004 / STORY-002 / AC-003, AC-004: Without a Half-Life a Score Doesn't Fade
    SPEC-007 / STORY-003 / AC-001, AC-002: The Starting Score Is Zero unless Given
    SPEC-007 / STORY-003 / AC-003: It Doesn't Count as a Rating
    """
    # When a record is saved
    record = await save_record(
        records, near=near, starting_score=score, half_life_days=half_life_days
    )

    # Then it has the score that it was given, and its age counts from now
    [new] = await find_all(records)
    assert new.score == score
    assert new.score_left == pytest.approx(score, abs=0.001)

    # And after 30 days it has as much left of that as its half-life says
    store.make_older(records, record, days=30)
    [aged] = await find_all(records)
    assert aged.score == score
    assert aged.score_left == pytest.approx(score_left, abs=0.001)

    # And the next rating is its first
    assert (await rate(records, record, 3)).ratings == 1


# --- Saving it again ---


async def test_a_record_that_is_saved_again_keeps_what_it_was_given_since(
    records: RecordStore,
) -> None:
    # Given a rated segment
    parent = await save_parent(records, "file:///page.md")
    record = await save_record(
        records,
        "note://1",
        {"version": 1},
        parent_id=parent,
        starting_score=0.5,
        plugin_version="1.2.3",
    )
    rated = await rate(records, record, 4)

    # When it is saved again without a parent, a plugin version or a score
    draft = RecordDraft(key=KEY, metadata={"version": 2}, content_hash="new")
    saved = await records.save(draft)

    # Then it has the new content, and the same id, parent, score and plugin version
    assert (saved.id, saved.is_segment) == (record, True)
    [found] = await find_all(records)
    assert (found.id, found.metadata) == (record, {"version": 2})
    assert (found.parent_id, found.score) == (parent, rated.score)
    [version] = await records.versions_at("note://1", "notes")
    assert (version.content_hash, version.plugin_version) == ("new", "1.2.3")

    # And the next rating builds on the one that it had
    assert (await rate(records, record, 4)).ratings == rated.ratings + 1


async def test_a_record_that_is_saved_again_stays_hidden(records: RecordStore) -> None:
    # Given a hidden record
    await hide(records, await save_record(records, metadata={"version": 1}))

    # When it is saved again, then it has the new content and is still hidden
    await save_record(records, metadata={"version": 2})
    [document] = await records.documents_at("note://1")
    assert (document.metadata, document.is_hidden) == ({"version": 2}, True)
    assert await find_uris(records) == []


async def test_a_record_that_is_saved_again_is_found_by_its_new_vector(
    records: RecordStore,
) -> None:
    # Given two records, of which only the second is near the search
    await save_record(records, "moving", near=vector(1.0))
    await save_record(records, "staying", near=vector(0.1, 0.9))
    search = vector(0.0, 1.0)
    assert await find_uris(records, near=search) == ["staying", "moving"]

    # When the first is saved again with exactly the vector that is searched for
    await save_record(records, "moving", near=search)

    # Then it is found first, and only once
    assert await find_uris(records, near=search) == ["moving", "staying"]

    # And when it is saved without one, then it isn't found by any
    await save_record(records, "moving", near=None)
    assert await find_uris(records, near=search) == ["staying"]


async def test_a_record_stays_as_it_was_if_the_new_one_cannot_be_stored(
    records: RecordStore,
) -> None:
    # Given a record
    await save_record(records, metadata={"version": 1})
    before = await records.documents_at("note://1")

    # When it is saved again with something that isn't JSON, then that fails
    with pytest.raises(TypeError):
        await save_record(records, metadata={"version": {2}})

    # And it is as it was
    assert await records.documents_at("note://1") == before
    assert await find_uris(records) == ["note://1"]


async def test_the_last_version_says_which_one_it_is(records: RecordStore) -> None:
    # Given a stored version, next to one of another plugin
    await save_record(records, content_hash="h1", plugin_version="1.0.0")
    await save_record(records, plugin="other", content_hash="other")

    # When a new one is saved in its place, and a record of another type
    await save_record(records, content_hash="h2", plugin_version="2.0.0")
    await save_record(records, record_type="summary", content_hash="h3")

    # Then the plugin's own ones are listed, each with its last hash and version
    versions = await records.versions_at("note://1", "notes")
    assert [
        (version.record_type, version.content_hash, version.plugin_version)
        for version in versions
    ] == [("note", "h2", "2.0.0"), ("summary", "h3", "0.0.0")]


# --- Looking up what is stored ---


async def test_records_are_looked_up_with_their_hash_and_version(
    records: RecordStore,
) -> None:
    """
    SPEC-005 / STORY-001 / AC-001, AC-002: Saving Stores Hash and Version
    SPEC-005 / STORY-001 / AC-003: Looking Up a Source Returns Matches
    """
    # Given two records under one URI, and one under another
    address = "file:///doc.md"
    first = await save_record(
        records, address, content_hash="h1", plugin_version="1.0.0"
    )
    second = await save_record(
        records,
        address,
        record_type="summary",
        content_hash="h2",
        plugin_version="2.0.0",
    )
    await save_record(records, "file:///other.md", content_hash="h3")

    # When the first URI is looked up
    found = await records.versions_at(address, "notes")

    # Then both of its records are returned, each with its own hash and version
    assert found == [
        StoredVersion(
            id=first, record_type="note", content_hash="h1", plugin_version="1.0.0"
        ),
        StoredVersion(
            id=second,
            record_type="summary",
            content_hash="h2",
            plugin_version="2.0.0",
        ),
    ]


async def test_looking_up_an_unknown_uri_finds_nothing(records: RecordStore) -> None:
    """SPEC-005 / STORY-001 / AC-004: Looking Up a Source Returns Empty for No Match"""
    assert await records.versions_at("file:///nope.md", "notes") == []
