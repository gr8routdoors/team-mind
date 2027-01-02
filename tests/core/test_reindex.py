"""Rebuilding the search index from the stored records."""

from collections import Counter
from pathlib import Path

import pytest
from looking_inside import read_vector, run_sql
from stand_ins import StandInToolProvider
from stored import save_record, vector

from team_mind_mcp.cli import run_reindex
from team_mind_mcp.embedding import embed_text
from team_mind_mcp.plugins import RecordTypeSpec
from team_mind_mcp.registry import PluginRegistry
from team_mind_mcp.reindex import reindex
from team_mind_mcp.storage import RecordStore, RecordType, StorageError
from team_mind_mcp.storage.sqlite.records import SqliteRecordStore
from team_mind_mcp.storage.sqlite.store import SqliteStorage
from team_mind_mcp.toolkit import write_record

FACT = RecordTypeSpec(
    name="fact",
    description="It is found by its text.",
    schema={"type": "object", "properties": {"text": {"type": "string"}}},
    embed_source=["text"],
    plugin="facts",
)
OLD_VECTOR = vector(0.0, 1.0)


@pytest.fixture
def facts(registry: PluginRegistry) -> None:
    """Register the plugin that facts belong to."""
    registry.register(StandInToolProvider("facts", record_types=[FACT]))


async def save_old_fact(records: RecordStore, number: int) -> int:
    """Save a fact the way it was before the model."""
    fact = {"text": f"Fact {number}"}
    return await save_record(
        records,
        f"fact://{number}",
        fact,
        near=OLD_VECTOR,
        plugin="facts",
        record_type="fact",
    )


async def mark_outdated(records: SqliteRecordStore) -> None:
    """Make the database look like one from before the model."""
    run_sql(records, "PRAGMA user_version = 0")
    assert await records.has_outdated_vectors()


@pytest.mark.usefixtures("facts")
async def test_every_record_of_every_tenant_gets_a_new_vector(
    storage: SqliteStorage,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given two tenants with more old records than are read at a time
    monkeypatch.setattr("team_mind_mcp.reindex._TEXTS_AT_A_TIME", 2)
    monkeypatch.setattr("team_mind_mcp.storage.sqlite.records._RECORDS_AT_A_TIME", 3)
    await storage.create_tenant("second")
    all_records = [await storage.records_of(tenant) for tenant in ("default", "second")]
    saved = [
        (records, number, await save_old_fact(records, number))
        for records in all_records
        for number in range(5)
    ]
    for records in all_records:
        await mark_outdated(records)

    # When the index is rebuilt
    rebuilt, skipped = await reindex(storage, registry)

    # Then each record has the vector of its text, and nothing is left to do
    assert (rebuilt, skipped) == (10, {})
    for records, number, fact in saved:
        expected = embed_text(f"Fact {number}")
        assert read_vector(records, fact) == pytest.approx(expected, abs=1e-5)
        assert not await records.has_outdated_vectors()


@pytest.mark.usefixtures("facts")
async def test_a_record_that_changes_meanwhile_keeps_its_newer_vector(
    storage: SqliteStorage,
    records: SqliteRecordStore,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an old record that gets a new text while its old one is embedded
    fact = await save_old_fact(records, 1)

    async def embed_slowly(texts: list[str]) -> list[list[float]]:
        await write_record(records, "fact", {"text": "Newer."}, "fact://1", spec=FACT)
        return [OLD_VECTOR for _ in texts]

    monkeypatch.setattr("team_mind_mcp.reindex.embed_in_background", embed_slowly)

    # When the index is rebuilt, then the vector still fits the new text
    await reindex(storage, registry)
    newer = embed_text("Newer.")
    assert read_vector(records, fact) == pytest.approx(newer, abs=1e-5)


@pytest.mark.usefixtures("facts")
async def test_work_that_is_cut_short_leaves_the_index_marked_as_old(
    storage: SqliteStorage,
    records: SqliteRecordStore,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an old record, and a model that fails
    await save_old_fact(records, 1)
    await mark_outdated(records)

    async def fail(_texts: list[str]) -> list[list[float]]:
        raise RuntimeError("no model")

    monkeypatch.setattr("team_mind_mcp.reindex.embed_in_background", fail)

    # When the index is rebuilt
    with pytest.raises(RuntimeError, match="no model"):
        await reindex(storage, registry)

    # Then searches still ask for it
    assert await records.has_outdated_vectors()


async def test_records_without_a_known_text_are_counted_by_type(
    storage: SqliteStorage, records: SqliteRecordStore, registry: PluginRegistry
) -> None:
    # Given two old records of a plugin that is gone
    facts = [await save_old_fact(records, number) for number in (1, 2)]

    # When the index is rebuilt
    rebuilt, skipped = await reindex(storage, registry)

    # Then they are reported, and left as they were
    assert (rebuilt, skipped) == (0, {RecordType("facts", "fact"): 2})
    assert [read_vector(records, fact) for fact in facts] == [OLD_VECTOR, OLD_VECTOR]


async def test_a_database_in_use_is_reported_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Given a database that another program keeps busy
    async def fail(*_: object) -> None:
        raise StorageError("database is locked")

    monkeypatch.setattr("team_mind_mcp.cli.reindex", fail)

    # When the command to rebuild it runs
    status = await run_reindex(tmp_path / "database.sqlite")

    # Then it says why it stopped, and what to do
    assert status == 1
    assert "database is locked. If another program uses" in capsys.readouterr().err


async def test_the_command_names_the_types_that_it_left_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Given records of two plugins that are gone
    async def leave_some(*_: object) -> tuple[int, Counter[RecordType]]:
        skipped = {RecordType("notes", "note"): 1, RecordType("notes2", "note"): 2}
        return 5, Counter(skipped)

    monkeypatch.setattr("team_mind_mcp.cli.reindex", leave_some)

    # When the command to rebuild the index runs
    assert await run_reindex(tmp_path / "database.sqlite") == 0

    # Then it counts what was rebuilt, and what was not by type
    *_, rebuilt, two, one = capsys.readouterr().err.splitlines()
    assert rebuilt == "Records rebuilt: 5."
    assert two.startswith("Left as they were: 2 of the type notes2:note, because")
    assert one.startswith("Left as they were: 1 of the type notes:note, because")
