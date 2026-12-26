"""Rebuilding the search index from the stored records."""

import sqlite3
import struct

import pytest

from team_mind_mcp import reindex as module
from team_mind_mcp.cli import run_reindex
from team_mind_mcp.embedding import embed_text
from team_mind_mcp.reindex import reindex
from team_mind_mcp.server import PluginRegistry, RecordTypeSpec, ToolProvider
from team_mind_mcp.toolkit import write_record

FACT = RecordTypeSpec(
    name="fact",
    description="A fact.",
    schema={"type": "object", "properties": {"text": {"type": "string"}}},
    embed_source=["text"],
    plugin="facts",
)
OLD_VECTOR = [0.5] * 768


class Facts(ToolProvider):
    """A plugin whose facts are found by their text."""

    name = "facts"
    version = "1.0.0"
    record_types = [FACT]

    def get_tools(self):
        return []

    async def call_tool(self, name, arguments):
        raise NotImplementedError


@pytest.fixture
def registry():
    registry = PluginRegistry()
    registry.register(Facts())
    return registry


def add_old_fact(storage, number):
    """Store a fact the way it was before the model."""
    uri = f"fact://{number}"
    return write_record(
        storage,
        "fact",
        {"text": f"Fact {number}"},
        uri,
        "default",
        spec=FACT,
        vector=OLD_VECTOR,
    )


def vector_of(storage, doc_id):
    [stored] = storage._conn.execute(
        "SELECT embedding FROM vec_documents WHERE id = ?", (doc_id,)
    ).fetchone()
    return stored


def packed(vector):
    return struct.pack("768f", *vector)


def make_outdated(storage):
    storage._conn.execute("PRAGMA user_version = 0")


def test_every_record_of_every_tenant_gets_a_new_vector(tenants, registry, monkeypatch):
    # Given two tenants with more old records than are read at a time
    monkeypatch.setattr(module, "_RECORDS_AT_A_TIME", 2)
    stored = []
    tenants.create_tenant("second")
    for tenant_id in ("default", "second"):
        storage = tenants.get_adapter(tenant_id)
        stored += [(storage, n, add_old_fact(storage, n)) for n in range(5)]
        make_outdated(storage)

    # When the index is rebuilt
    rebuilt, skipped = reindex(tenants, registry)

    # Then each record has the vector of its text, and nothing is left to do
    assert (rebuilt, skipped) == (10, {})
    for storage, number, doc_id in stored:
        expected = embed_text(f"Fact {number}")
        found = struct.unpack("768f", vector_of(storage, doc_id))
        assert found == pytest.approx(expected, abs=1e-5)
        assert not storage.has_outdated_vectors()


def test_a_record_that_changes_meanwhile_keeps_its_newer_vector(
    tenants, registry, monkeypatch
):
    # Given an old record that gets a new text while its old one is embedded
    storage = tenants.get_adapter("default")
    doc_id = add_old_fact(storage, 1)

    def embed_slowly(texts):
        write_record(
            storage, "fact", {"text": "Newer."}, "fact://1", "default", spec=FACT
        )
        return [OLD_VECTOR for _ in texts]

    monkeypatch.setattr(module, "embed_texts", embed_slowly)

    # When the index is rebuilt
    reindex(tenants, registry)

    # Then the vector still fits the new text
    assert vector_of(storage, doc_id) == packed(embed_text("Newer."))


def test_work_that_is_cut_short_leaves_the_index_marked_as_old(
    tenants, registry, monkeypatch
):
    # Given an old record, and a model that fails
    storage = tenants.get_adapter("default")
    add_old_fact(storage, 1)
    make_outdated(storage)

    def fail(texts):
        raise RuntimeError("no model")

    monkeypatch.setattr(module, "embed_texts", fail)

    # When the index is rebuilt
    with pytest.raises(RuntimeError):
        reindex(tenants, registry)

    # Then searches still ask for it
    assert storage.has_outdated_vectors()


def test_records_without_a_known_text_are_counted_by_type(tenants):
    # Given two old records of a plugin that is gone
    storage = tenants.get_adapter("default")
    ids = [add_old_fact(storage, number) for number in (1, 2)]

    # When the index is rebuilt
    rebuilt, skipped = reindex(tenants, PluginRegistry())

    # Then they are reported, and left as they were
    assert (rebuilt, skipped) == (0, {"facts:fact": 2})
    assert [vector_of(storage, doc_id) for doc_id in ids] == [packed(OLD_VECTOR)] * 2


def test_a_database_in_use_is_reported_without_a_traceback(
    tmp_path, monkeypatch, capsys
):
    # Given a database that another program keeps busy
    def fail(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(module, "reindex", fail)

    # When the command to rebuild it runs
    status = run_reindex(tmp_path / "database.sqlite")

    # Then it says why it stopped, and what to do
    assert status == 1
    assert "database is locked. If another program uses" in capsys.readouterr().err
