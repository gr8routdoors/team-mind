"""What goes into a store, and what comes out of it."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple, NewType, TypeAlias

from team_mind_mcp.json_types import JsonObject

# The numbers that stand for what a text means, with a length of 1.
Vector: TypeAlias = Sequence[float]

# Tells a record from all others of its tenant. It is never used again.
RecordId: TypeAlias = int

# A moment in UTC, such as "2027-01-31 18:05:09".
Moment: TypeAlias = str

# Changes whenever something else is stored or deleted under a key. Only the store
# knows what it means.
Revision = NewType("Revision", str)

# The metadata key for a text that was sent in with its document. Reserved for
# the pipeline; a plugin that keeps a text itself uses ``local_payload``.
SENT_TEXT = "_sent_text"

# The metadata fields that a record needs, each with its exact value.
MetadataFilters: TypeAlias = Mapping[str, str | float | bool]


@dataclass(frozen=True, kw_only=True)
class SearchFilters:
    """What the records that a search finds have in common.

    None means that anything will do, and an empty list that nothing will. A metadata
    field has to be equal and of the same type: 3 is not "3", and not True either.
    """

    plugins: list[str] | None = None
    record_types: list[str] | None = None
    metadata: MetadataFilters | None = None

    @property
    def let_nothing_by(self) -> bool:
        """Whether no record can pass."""
        return self.plugins == [] or self.record_types == []


# For a search that looks at every record.
NO_FILTERS = SearchFilters()


@dataclass(frozen=True)
class RecordKey:
    """What a new version of a record has in common with the old one."""

    uri: str
    plugin: str
    record_type: str


@dataclass(frozen=True, kw_only=True)
class _Draft:
    key: RecordKey
    metadata: JsonObject
    content_hash: str
    plugin_version: str | None = None
    semantic_type: str | None = None
    media_type: str | None = None


@dataclass(frozen=True, kw_only=True)
class DocumentDraft(_Draft):
    """A document that only holds its segments, ready to be stored.

    It has no vector and no score, so no search finds it.
    """


@dataclass(frozen=True)
class SentText:
    """What a write says about the text that was sent in for its URI.

    The store keeps such a text with what the plugin stored under the URI, until the
    last of that is deleted. ``text`` is the one to keep from now on, or None if the
    source was read instead. ``replaces`` has the earlier copies that this ends, by the
    plugin that has them. Another plugin's copy goes only if it is still that one.
    """

    text: str | None
    replaces: Mapping[str, str]


@dataclass(frozen=True, kw_only=True)
class RecordDraft(_Draft):
    """A record that is ready to be stored.

    Without a vector it is only found by its metadata and its score. The score halves
    with every half-life, and doesn't fade if there is none. ``parent_id`` is for a
    segment that is saved by itself, and names the document that it belongs to.
    Without ``sent``, what the store keeps of a text that was sent in stays as it is.
    """

    vector: Vector | None = None
    starting_score: float = 0.0
    half_life_days: float | None = None
    parent_id: RecordId | None = None
    sent: SentText | None = None


@dataclass(frozen=True)
class SegmentDraft:
    """A part of a document that is found and rated by itself, ready to be stored.

    ``takes_over`` is the segment of the old source that it is a new version of, if
    there is one.
    """

    record: RecordDraft
    takes_over: RecordId | None = None


@dataclass(frozen=True)
class SourceDraft:
    """A document and its segments, in order, ready to be stored.

    Without ``sent``, the source was read, so the store keeps no text for the plugin
    under the URI of the document from now on.

    Raises:
        ValueError: Two of the segments have the same key.
    """

    document: DocumentDraft
    segments: Sequence[SegmentDraft]
    sent: SentText | None = None

    def __post_init__(self) -> None:
        keys = Counter(segment.record.key for segment in self.segments)
        for key, count in keys.items():
            if count > 1:
                raise ValueError(
                    f"{count} segments of type '{key.record_type}' have the same "
                    f"URI '{key.uri}'"
                )


@dataclass(frozen=True, kw_only=True)
class SavedRecord:
    """What the store made of a record that was saved.

    ``sent_text`` is the text that it keeps for the plugin under the URI by now.
    """

    id: RecordId
    is_segment: bool
    sent_text: str | None


@dataclass(frozen=True, kw_only=True)
class SavedSource:
    """What the store made of a source, with the segments in their order.

    ``sent_text`` is the text that it keeps for the plugin under the URI by now.
    """

    document_id: RecordId
    segment_ids: list[RecordId]
    sent_text: str | None


@dataclass(frozen=True, kw_only=True)
class StoredVersion:
    """Which version of its source a record was made from, and by what."""

    id: int
    record_type: str
    content_hash: str | None
    plugin_version: str | None


class RecordType(NamedTuple):
    """A kind of record, which belongs to one plugin."""

    plugin: str
    name: str

    def __str__(self) -> str:
        return f"{self.plugin}:{self.name}"


@dataclass(frozen=True, kw_only=True)
class StoredRecord:
    """A record as its plugin wrote it."""

    id: int
    metadata: JsonObject


@dataclass(frozen=True, kw_only=True)
class StoredSegment(StoredRecord):
    """A segment as its plugin wrote it."""

    record_type: str


@dataclass(frozen=True, kw_only=True)
class StoredSource:
    """What is stored under a key, for a plugin that may have to replace it.

    Older files can hold more than one version. The segments are those of all of them,
    in order, and include the hidden ones.
    """

    revision: Revision
    versions: list[StoredVersion]
    segments: list[StoredSegment]


@dataclass(frozen=True, kw_only=True)
class FoundRecord:
    """A record that a search found."""

    id: int
    uri: str
    plugin: str
    record_type: str
    metadata: JsonObject
    score: float
    parent_id: int | None


@dataclass(frozen=True, kw_only=True)
class NearRecord(FoundRecord):
    """A record that is near a vector, with what its rank is worked out from.

    The distance is the length of the straight line between the two vectors. A score
    halves with every half-life, and doesn't fade if there is none.
    """

    distance: float
    age_in_days: float
    half_life_days: float | None


@dataclass(frozen=True, kw_only=True)
class RatedRecord(FoundRecord):
    """A record found by its score, with what time has left of that."""

    score_left: float


@dataclass(frozen=True, kw_only=True)
class Feedback:
    """One call that rates a record, hides it or shows it again.

    ``signal`` is the rating, from -5 to 5. ``hidden`` is whether searches should leave
    the record out from now on, or None to keep that as it is. A signal of 0 given
    together with ``hidden`` is no rating.
    """

    signal: int
    hidden: bool | None = None
    reason: str | None = None

    @property
    def is_rating(self) -> bool:
        """Whether it counts toward the score."""
        return self.signal != 0 or self.hidden is None


@dataclass(frozen=True, kw_only=True)
class RecordScore:
    """What all the feedback on a record comes to."""

    score: float
    ratings: int
    hidden: bool
    last_feedback_at: Moment


@dataclass(frozen=True, kw_only=True)
class FeedbackEntry:
    """One call that rated a record, hid it or showed it again.

    The URI is that of the whole document. ``hidden`` is what the call set, or None if
    it was only a rating.
    """

    record_id: int
    uri: str
    plugin: str
    record_type: str
    signal: int
    hidden: bool | None
    reason: str | None
    created_at: Moment


@dataclass(frozen=True, kw_only=True)
class Segment:
    """A part of a document that is found and rated by itself."""

    id: int
    uri: str
    record_type: str
    metadata: JsonObject
    score: float


@dataclass(frozen=True, kw_only=True)
class Document:
    """A whole document, with its segments in order but without the hidden ones.

    ``sent_text`` is the text that was sent in for it, if this document keeps that.
    """

    id: int
    uri: str
    plugin: str
    record_type: str
    metadata: JsonObject
    sent_text: str | None
    is_hidden: bool
    segments: list[Segment]

    @property
    def average_score(self) -> float | None:
        """The average score of the segments, or None if there are none to show."""
        if not self.segments:
            return None
        return sum(segment.score for segment in self.segments) / len(self.segments)


# --- The store as a whole ---


@dataclass(frozen=True, kw_only=True)
class Tenant:
    """A tenant, whose records are apart from those of the others."""

    tenant_id: str
    created_at: Moment
    metadata: JsonObject | None


@dataclass(frozen=True, kw_only=True)
class PluginRecord:
    """A plugin that was added while the server ran, with the options it was given.

    An option that wasn't given is None.
    """

    name: str
    plugin_type: str
    module_path: str
    config: JsonObject | None = None
    event_filter: JsonObject | None = None
    semantic_types: list[str] | None = None
    supported_media_types: list[str] | None = None
