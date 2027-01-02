"""What goes into a store, and what comes out of it."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple, TypeAlias, TypedDict

from team_mind_mcp.json_types import JsonObject

# The numbers that stand for what a text means.
Vector: TypeAlias = Sequence[float]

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


@dataclass(frozen=True, kw_only=True)
class Envelope:
    """What is stored about a record next to its metadata.

    None is for what the caller doesn't say. A record that is updated keeps that.
    """

    content_hash: str | None = None
    plugin_version: str | None = None
    semantic_type: str | None = None
    media_type: str | None = None
    parent_id: int | None = None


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
    last_feedback_at: str


class RecordFeedback(TypedDict):
    """What all the feedback on a record came to, for the record that replaces it."""

    doc_id: int
    usage_score: float
    signal_count: int
    tombstoned: bool
    last_accessed: str | None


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
    created_at: str


class SegmentFeedback(TypedDict):
    """A segment's content, with its feedback if it was ever rated or hidden."""

    record_type: str
    metadata: JsonObject
    feedback: RecordFeedback | None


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
