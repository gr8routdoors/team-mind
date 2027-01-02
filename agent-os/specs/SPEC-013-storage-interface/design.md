# SPEC-013: Storage Interface — Design

> **Built.** This describes the code as it is. What it was before is under [What each of the earlier calls became](#what-each-of-the-earlier-calls-became). Examples leave out most docstrings.

## The shape

```
tools, pipeline, command line, plugins
        │
        ▼
   storage/interface.py      Storage ──records_of(tenant)──▶ RecordStore
        │                    (the whole store)               (one tenant's records)
        ▼
   storage/sqlite/           the first store; Postgres is next
```

- **`RecordStore`** holds one tenant's records: save, find, rate, hide, delete.
- **`Storage`** is the whole store. It lists and adds tenants, keeps the plugins that were added while the server ran, and hands out a tenant's `RecordStore`.

A server opens one `Storage`. A plugin gets it in its constructor, and gets the records of the tenant at hand as `bundle.records`.

No SQL, connection, database row or database error comes through either of them. A `StorageError` only names the database's error as its cause.

```
src/team_mind_mcp/storage/
    interface.py      Storage and RecordStore, as abstract classes
    records.py        what goes in and comes out, as frozen dataclasses
    scoring.py        the score after a rating, and the rank in a search
    errors.py         what can go wrong in any store
    tenant_ids.py     the rules for tenant ids, which hold in every store
    wrapper.py        a RecordStore in front of another one
    sqlite/
        store.py      SqliteStorage: hands out each tenant's records, and keeps files open
        system.py     the database that lists the tenants and the added plugins
        records.py    SqliteRecordStore, which puts the modules below together
        data_file.py  a tenant's file, its transactions, and turns for other programs
        setup.py      tables, and bringing older files up to date
        writes.py     adds, changes and deletes records
        sources.py    finds every version of a source, with the segments
        documents.py  reads documents and records back
        search.py     finds records by a vector or by their score
        ratings.py    rates and hides records, and keeps the log
        sent_texts.py keeps the texts that were sent in
        vectors.py    the only code that touches sqlite-vec, which has no types
        failures.py   turns SQLite's errors into Team Mind's
```

## One tenant's records

```python
class RecordStore(ABC):
    """The records of one tenant."""

    # Save and delete
    async def save(self, record: RecordDraft) -> SavedRecord: ...
    async def find_source(self, key: RecordKey) -> StoredSource: ...
    async def replace_source(
        self, source: SourceDraft, *, replacing: Revision
    ) -> SavedSource: ...
    async def delete(self, key: RecordKey, sent: SentText | None = None) -> int: ...

    # Read and search
    async def versions_at(self, uri: str, plugin: str) -> list[StoredVersion]: ...
    async def documents_at(self, uri: str) -> list[Document]: ...
    async def find_nearest(
        self, vector: Vector, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[NearRecord]: ...
    async def find_best_rated(
        self, *, limit: int, filters: SearchFilters = NO_FILTERS
    ) -> list[RatedRecord]: ...
    async def wait_until_findable(self) -> None: ...

    # Feedback
    async def add_feedback(
        self, record_id: RecordId, feedback: Feedback
    ) -> RecordScore: ...
    async def feedback_at(self, uris: list[str], *, limit: int) -> list[FeedbackEntry]: ...

    # Texts that were sent in
    async def sent_texts_at(self, uri: str) -> dict[str, str]: ...
    async def keep_sent_text(self, uri: str, plugin: str, sent: SentText) -> None: ...

    # Upkeep of the vectors
    async def has_outdated_vectors(self) -> bool: ...
    async def count_vectors(self) -> Counter[RecordType]: ...
    def each_record(self, record_type: RecordType) -> AsyncIterator[StoredRecord]: ...
    async def replace_vector(self, record: StoredRecord, vector: Vector) -> None: ...
    async def mark_vectors_current(self) -> None: ...
```

### Saving a record

```python
@dataclass(frozen=True)
class RecordKey:
    uri: str
    plugin: str
    record_type: str


@dataclass(frozen=True, kw_only=True)
class RecordDraft:
    """A record that is ready to be stored."""

    key: RecordKey
    metadata: JsonObject
    content_hash: str
    plugin_version: str | None = None
    semantic_type: str | None = None
    media_type: str | None = None
    vector: Vector | None = None
    starting_score: float = 0.0
    half_life_days: float | None = None
    parent_id: RecordId | None = None  # For a segment that is saved by itself.
    sent: SentText | None = None
```

`save` is what `write_record` ends in. If a record with that key is there, it is replaced in place and keeps its id, score, ratings and hidden mark. A `plugin_version`, `semantic_type`, `media_type` or `parent_id` that the draft leaves at None stays as it was. None as the `vector` or `half_life_days` means that the record has none from now on. Otherwise the record is added with its starting score. `SavedRecord` has the id, whether the record is a segment, and the sent text that the plugin has there by now (see [Texts that were sent in](#texts-that-were-sent-in)).

A tenant has at most one record for each key, also when two programs save at once. Older SQLite files can hold several, because nothing prevented it. There `save` updates the oldest.

`write_record` stays the single way in for records (ADR-011). It checks the payload, makes the vector and the hash, and calls `save`. Its first half is a function of its own, `prepare_record`, because segments need it too.

### Replacing a source

A source is a document with its segments. Replacing one is the whole step that plugins used `transaction()` for.

```python
@dataclass(frozen=True)
class SourceDraft:
    """A document and its segments, in order, ready to be stored."""

    document: DocumentDraft  # A RecordDraft up to its media_type.
    segments: Sequence[SegmentDraft]
    sent: SentText | None = None


@dataclass(frozen=True)
class SegmentDraft:
    record: RecordDraft
    takes_over: RecordId | None = None  # The old segment that it is a new version of.
```

`find_source` tells what is stored under a key: the hash and plugin version, the segments with the hidden ones, and a `Revision`. That is a text which only the store understands. It changes whenever another version is stored under the key, or what is there is deleted, and "nothing is stored" has one too.

`replace_source` puts the new version in place of everything under the key. It happens completely or not at all:

- What was there is gone, with its segments and vectors. That includes an ordinary record, and the extra ones in older files.
- A segment that takes over an old one gets its score, its count of ratings, its hidden mark and its entries in the feedback log, provided that the old one was ever rated or hidden. If not, it starts with the score in its draft. This is read inside the step, so a rating that arrives a moment before isn't lost.
- A segment whose key belongs to a record of another document takes that record over, as `save` would. The same key twice in one draft is refused.
- If the revision is no longer `replacing`, nothing happens, and `SourceChangedError` is raised.

**Plugins call `store_sources`,** a function in `source_records.py` that does what each plugin had to do for itself. The plugin names the record type of its documents, since the store is asked about a source before its text is read. It also gives two functions: one reads the text of a URI, and one turns a text into the document's payload and the segments, each with its URI, record type and payload. Requests for the same URI, tenant and plugin take turns, in the order they arrived, so an older text never overwrites a newer one. For each URI of the bundle it then does this:

1. Look up what is stored. This comes before reading, so that a version which another program stores meanwhile isn't overwritten by an older one.
2. Take the text that was sent in, or read it.
3. Stop if the same text was stored by the same plugin version. Nothing is embedded in that case.
4. Parse, check the payloads and embed the segments.
5. Find each old segment in the new version of the same record type with `match_pieces`, by the text that it is found by. One without such a text is found only if its whole payload is the same.
6. Call `replace_source`. If the source has changed meanwhile, a text that was sent in is the newest, and is tried again from step 1 with the vectors that it has. A text from the source is read again after the other URIs, unless the other program stored the same text. After five reads in all, it counts as failed.

An error costs only its own URI, and is noted in `bundle.failures` with the reason. The function returns a `StoredSources`. If anything was stored, its `events()` makes one event for each record type that the plugin declares, also for a type that has no records any more.

All of it was in MarkdownPlugin before, and the plugin guide asked every other author to write it again. The store knows nothing about text or matching, and its step stays short.

### Searching

`find_nearest` returns the records nearest to a vector, nearest first. `find_best_rated` returns those with the best score, with age taken into account. Both leave out hidden records and documents that only hold segments.

- **Filters.** `SearchFilters` has plugins, record types and metadata fields. None means "any", and an empty list means "nothing". A field must be equal and of the same type. Any field at the top level will do, if its name has only letters, digits and underscores. Any other name is an error.
- **Closeness** is the straight-line distance between two vectors of length 1. So 0 is the same, and 2 is the opposite. Clients see that number.
- **Ranking a search by meaning** is done once, outside the store: `distance − score × 0.1 × 0.5 ^ (age ÷ half-life)`. The formula is `rank_by_meaning` in `scoring.py`. `find_by_meaning` in `search.py` uses it. It asks the store for four times as many records as it will show, at most 4,096, so that a good score can lift a record over nearer ones.
- **Ranking by score alone** happens in the store, since only the store can sort all its records. The shared tests hold it to the same formula.
- **Filters never leave a search short.** If enough records pass them, `limit` of them come back. A store whose index gives up early has to compare the rest one by one.
- **An index may miss a near record** now and then in a large store. SQLite compares all of them and misses none. The shared tests use few enough records for every store to find them all.

### When a record can be found

In SQLite and Postgres a saved record can be found at once. MongoDB's search index follows a moment later. So the interface promises two things:

- **What is hidden, deleted or replaced never comes back,** from the moment that the call returns. A store whose index lags checks each hit against the record itself, and looks further to fill the gap.
- **`wait_until_findable`** returns once everything saved before it can be found. In SQLite and Postgres that is at once. Tests and the command line use it, because they end or search right after they saved something. Tools don't wait.

### Feedback

```python
@dataclass(frozen=True, kw_only=True)
class Feedback:
    signal: int                  # The rating, from -5 to 5.
    hidden: bool | None = None   # None keeps it as it is.
    reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class RecordScore:
    score: float
    ratings: int
    hidden: bool
    last_feedback_at: str
```

`add_feedback` rates a record, hides it, shows it again, or does two of these in one step. It keeps the call in the log with its reason. The new score comes from a plain function in `scoring.py`, which the store calls inside its step, so the averaging isn't written again in each database's language.

`feedback_at` lists the calls on a document and its segments, newest first. They outlive the records.

### Texts that were sent in

When a text is sent in, rather than an address to read, Team Mind may hold the only copy. It is kept with what the plugin made of it, in the same step. Storage used to call back into `sent_texts.py` on each write, and that found the ingest at work through a context variable.

In the interface a sent text is a thing of its own. It belongs to **what one plugin stored under one URI,** and goes when the last of those records goes. So no plugin has to know where it is, or move it.

```python
@dataclass(frozen=True)
class SentText:
    """What a write says about the text that was sent in for its URI."""

    text: str | None                 # To keep, or None if the source was read.
    replaces: Mapping[str, str]      # The earlier copies that this ends, by plugin.
```

- **A save, replacement or deletion can carry one,** and the store applies it in the same step. When a whole document is saved or replaced, the plugin's own copy becomes `text`, whatever it was, because it has to match the record. When a record is deleted or becomes a segment, no new one matches the text, so a newer copy of its own stays. The store then applies it only if the earlier text was kept with that record, or if the record had a `local_payload`, which left a new text no place. Another plugin's copy goes if it is still the one in `replaces` and differs from `text`. A newer copy stays.
- **A `SourceDraft` without one was read from its source,** so the plugin's copy goes. A plain save or deletion without one leaves all copies as they are.
- **`keep_sent_text` does it without a write,** at the end of an ingest. There the plugin's own copy, too, is only changed if it is still the one in `replaces`. That makes it one step. If there is nothing to change, it doesn't wait for other programs.
- **A `local_payload` comes first.** A text isn't added where one of the plugin's documents under the URI has one. When the record that SQLite keeps the text with gets one, the text goes.
- **`Document.sent_text`** has it when a document is read, and the document's metadata doesn't. The metadata of a record that a search or `each_record` returns can still have it, as `_sent_text`. `without_full_text` in `search.py` takes it out.

**When** a text is kept or dropped stays in `sent_texts.py`, and the store isn't aware of it:

- A write for a text that was sent in carries it.
- A plain save or deletion for a source that is being read carries nothing. The plugin may yet fail to read it, and then the older text is the only copy. It is dropped when the plugin reports the URI as stored, or by `store_sources`, which has read it. `SavedRecord` says which copy there was, so that a text sent in later isn't dropped with it.
- A deletion carries one too, once the plugin has saved a record in the same ingest. A text that was sent in may get its place then, if the deleted record had a `local_payload`. And an older text ends with the old record if the new one is made from the source, also when the plugin fails later on. Only the plugin's own copy is in `replaces`, because the save has settled the others. A record that becomes a segment counts as deleted.

The pipeline gives each plugin a `bundle.records` that adds the `SentText`, so a plugin does nothing for it. That object belongs to one ingest, so no context variable is needed.

SQLite keeps the text where it always did, among the metadata of one of the plugin's records, under a reserved name. When that record goes, it moves the text to another one. So older files stay valid, and `submit_structured` goes on refusing the reserved name. One thing is different from before, and no tool can cause it: when a plugin deletes one of several records outside an ingest, the text stays with the others instead of going with that one. The same goes for a plugin that deletes records while it is given the URI, but doesn't report it as stored.

### Upkeep of the vectors

`reindex` gives every record a new vector after the model changes. `each_record` takes the place of paging by id. It reads some at a time, and keeps nothing open in between, because embedding takes a while. `replace_vector` does nothing if the record has changed since it was read.

## The whole store

```python
class Storage(ABC):
    """Everything that Team Mind stores."""

    async def open(self) -> None: ...
    async def close(self) -> None: ...

    async def create_tenant(
        self, tenant_id: str, metadata: JsonObject | None = None
    ) -> None: ...
    async def list_tenants(self) -> list[Tenant]: ...
    async def records_of(self, tenant_id: str) -> RecordStore: ...

    async def save_plugin(
        self, plugin: PluginRecord, *, enabled: bool = True
    ) -> None: ...
    async def enabled_plugins(self) -> list[PluginRecord]: ...
    async def has_plugin(self, name: str) -> bool: ...
    async def disable_plugin(self, name: str) -> bool: ...
```

- **A `RecordStore` is light,** and can be kept for as long as the store is open. SQLite keeps at most 64 files open and closes the one that was used longest ago, but callers no longer have to know that. Each call opens its file if it has to. None of them waits for anything halfway, so a file is never closed under a call.
- **Searching several tenants** stays in Team Mind: it asks each one and merges the answers, and leaves out one that fails if others have results. A Postgres or MongoDB store that keeps all tenants together can add a faster way later.
- **The rules for tenant ids** hold in every store, although only SQLite makes folders of them. Otherwise data couldn't move between stores.

## Promises that hold for every call

- **Steps are whole.** A call that fails has changed nothing.
- **Steps don't wait for the plugin.** No lock is held between two calls.
- **Calls are awaited, and may let other work run.** SQLite's don't: each one blocks for a moment. Only `replace_source` pauses after its step, so that other programs can write. Plugins no longer have to see to that.
- **Ids are whole numbers,** unique within a tenant, and never used again. Nothing is promised about their order, and a replaced source gets new ones. Only a segment that takes over a record of another document keeps that record's id.
- **Order is promised where it matters:** segments as in the source (in SQLite, one that kept its id comes before the new ones), documents under a URI oldest first, feedback newest first.
- **A record may be up to 10 MB** in every store. Above that a store may raise `RecordTooLargeError`, which is reported for that item alone. SQLite takes more, up to its own limit of about 1 GB.
- **What is saved comes back the same:** the order of the metadata's fields, 3 apart from 3.0, and any character in a text. Clients see all of it.
- **Times** are in UTC.
- **Errors** are Team Mind's own: `TenantNotFoundError`, `InvalidTenantIdError` and `RecordNotFoundError`, which are also `ValueError`s, then `SourceChangedError`, `RecordTooLargeError`, and `StorageError` whenever else the database fails, with the database's error as its cause. Where Team Mind names the kind of an error ("Not written: OperationalError: database is locked", and the list of plugin errors), it names that of the cause. `describe_error` does that.
- **Metadata has to be JSON.** Something that JSON has no form for, such as a set, is a `TypeError`.
- **A store is used while it is open.** Before `open` and after `close`, a call is a `RuntimeError`.

## Would it work on the other two?

Checked against the documentation in December 2026 and January 2027, not built.

| Need | Postgres with pgvector | MongoDB |
|------|------------------------|---------|
| A whole step | A transaction. The source's row is locked while its revision is compared. | A transaction over several documents, which needs a replica set. |
| One record for each key | Unique index on a hash of the key, since a long URI doesn't fit in an index | Unique index, also on a hash, and `upsert` |
| Whole-number ids | Identity column | A counter document |
| Any-field filters | `jsonb` containment, next to a `json` column that keeps what was saved, since `jsonb` reorders fields | The index only filters on fields named in it. So each record has one list with a short hash of every field and its value, and the index names that list. |
| Filters with nearest records | The index finds neighbors first and filters after. Iterative scans (pgvector 0.8 and later) go on for longer, up to a limit. If too few come back, the store compares all that pass the filters. | Filters apply inside the search. |
| Distance | `<->` is the same number | It gives a score from 0 to 1, which is turned back into the distance. |
| Hidden records stay away | At once | Hits are checked against the records. |
| 10 MB records | Yes | Yes, its limit is 16 MB, and the list of hashes is short. |
| Any character | It refuses the NUL character, so the store has to escape it. | Yes |

## What each of the earlier calls became

The specs and decision records up to SPEC-012 name the calls on the left.

| Before | Now |
|-------|------|
| `save_payload`, `save_metadata_record`, `update_payload`, `update_metadata`, `set_decay_half_life` | `save` |
| `save_parent`, `delete_by_uri`, `read_segment_feedback`, `restore_feedback`, `transaction`, `let_others_write` | `replace_source`, through `store_sources`; `delete` |
| `lookup_existing_docs` | `versions_at` for the pipeline's contexts, `find_source` for a whole source |
| `find_root_documents`, `get_document_with_segments` | `documents_at` |
| `retrieve_by_vector_similarity`, `retrieve_by_weight` | `find_by_meaning`, which ranks what `find_nearest` finds; `find_best_rated` |
| `update_weight`, `read_feedback_log` | `add_feedback`, `feedback_at` |
| `read_sent_texts`, `keep_sent_text`, `move_sent_text` | `sent_texts_at`, `keep_sent_text`, and the `SentText` that a write carries |
| `read_records` | `each_record` |
| `StorageAdapter`, `bundle.storage` | `RecordStore`, `bundle.records` |
| `TenantStorageManager` | `Storage` |
| `TenantStorageManager.get_adapter`, `keep_open` | `records_of` |
| `TenantStorageManager.query_across_tenants` | `ask_tenants` and `search_tenants` in `search.py` |
| `delete_by_id`, `get_parent_aggregate_score`, `delete_plugin_record` | Gone. Only tests used them. |

## What a plugin looks like

```python
class NotesPlugin(IngestProcessor):
    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        stored = await store_sources(
            bundle,
            self,
            document_type="note_file",
            read=read_source,
            parse=parse_notes,
        )
        return stored.events()


def parse_notes(uri: str, text: str) -> ParsedSource:
    notes = [line for line in text.splitlines() if line.strip()]
    return ParsedSource(
        payload={"source_uri": uri},
        segments=[
            ParsedSegment(
                uri=f"{uri}#note-{number}",
                record_type="note",
                payload={"text": note},
            )
            for number, note in enumerate(notes)
        ],
    )
```

Before `store_sources`, the same plugin had to compare hashes, open a transaction, compare them again inside it, read the old feedback, delete, save the parent, write each segment, match the pieces, restore the feedback and let others write. That took MarkdownPlugin about 200 lines.

## Turned down

- **`transaction()` in the interface.** It is the most flexible, but it lets any plugin hold a database lock for as long as it likes, and each store would have to allow any mix of calls in it.
- **A callback inside `replace_source`** that matches old and new pieces. The step would then run plugin code while it holds its locks.
- **Blocking calls,** run in threads for the later stores. They look simpler in a plugin, but one slow query would hold up every other request unless each caller remembers the thread.
- **Filter fields declared by each record type.** It would suit MongoDB, but takes away a filter that works today and makes a new field a change to the index.
- **Ranking in each store.** It saves some traffic, and costs a second and third version of the formula.
- **Text ids.** They suit MongoDB, but every client would see a change, and long ids are easier for an AI client to get wrong.
- **The tenant as an argument of each call.** It suits one shared database, but makes forgetting it a leak between tenants.
- **Protocols in place of abstract classes.** A store that lacks a method should fail when it is made, not when the method is first called.

## How it was built

The stories went in order, and after each pull request the server worked as before. None of them changed behavior. Tests moved to the interface together with the calls that they cover.

The tests in `tests/core/storage/` are the shared ones. They run on each store in `STORES`, in `tests/stores.py`, and know it by its interface only. A `StoreUnderTest` adds the two things that a test needs besides: a second way to the same data, as another program has it, and a way to make a record older. The checks that look at tables and files are in `tests/core/sqlite/`. `tests/core/test_store_boundary.py` makes sure that only the SQLite store, its tests and two helpers import `sqlite3`, and that only the command line chooses the store.
