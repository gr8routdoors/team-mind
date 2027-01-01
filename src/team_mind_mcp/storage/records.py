"""What goes into a store, and what comes out of it."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypeAlias, TypedDict

from team_mind_mcp.json_types import JsonObject

# The metadata key for a text that was sent in with its document. Reserved for
# the pipeline; a plugin that keeps a text itself uses ``local_payload``.
SENT_TEXT = "_sent_text"

# The metadata fields that a record needs, each with its exact value.
MetadataFilters: TypeAlias = Mapping[str, str | float | bool]


@dataclass(frozen=True, kw_only=True)
class SearchFilters:
    """What the records that a search finds have in common.

    None means that anything will do, and an empty list that nothing will.
    """

    plugins: list[str] | None = None
    record_types: list[str] | None = None
    metadata: MetadataFilters | None = None

    @property
    def let_nothing_by(self) -> bool:
        """Whether no record can pass."""
        return self.plugins == [] or self.record_types == []


@dataclass(frozen=True, kw_only=True)
class Envelope:
    """What is stored about a record next to its metadata.

    None is for what the caller doesn't say. A new record then gets the default, and
    one that is updated keeps what it has.
    """

    content_hash: str | None = None
    plugin_version: str | None = None
    semantic_type: str | None = None
    media_type: str | None = None
    parent_id: int | None = None


class ExistingDocument(TypedDict):
    """Which version of its source a stored document was made from, and by what."""

    id: int
    content_hash: str | None
    plugin_version: str | None


class StoredRecord(TypedDict):
    """A record as its plugin wrote it."""

    id: int
    metadata: JsonObject


class SearchHit(TypedDict):
    """A record that a search found."""

    id: int
    uri: str
    plugin: str
    record_type: str
    metadata: JsonObject
    usage_score: float
    parent_id: int | None


class SimilarityHit(SearchHit):
    """A record that is close to what was searched for. A lower rank is better."""

    score: float
    final_rank: float


class WeightHit(SearchHit):
    """A record found by its score alone. A higher rank is better."""

    weight_rank: float


class RecordFeedback(TypedDict):
    """What all the feedback on a record comes to."""

    doc_id: int
    usage_score: float
    signal_count: int
    tombstoned: bool
    last_accessed: str | None


class FeedbackLogEntry(TypedDict):
    """One feedback call, under the URI of the whole document."""

    doc_id: int
    uri: str
    plugin: str
    record_type: str
    signal: int
    tombstone: bool | None
    reason: str | None
    created_at: str


class SegmentFeedback(TypedDict):
    """A segment's content, with its feedback if it was ever rated or hidden."""

    metadata: JsonObject
    feedback: RecordFeedback | None


class ParentDocument(TypedDict):
    """A whole document, with the average score of its segments if it has any."""

    id: int
    uri: str
    plugin: str
    record_type: str
    metadata: JsonObject
    aggregate_score: float | None
    segment_count: int
    tombstoned: bool


class Segment(TypedDict):
    """A part of a document that is found and rated by itself."""

    id: int
    uri: str
    record_type: str
    metadata: JsonObject
    usage_score: float


class DocumentWithSegments(TypedDict):
    """A document and its segments in order, without the hidden ones."""

    parent: ParentDocument
    segments: list[Segment]
