# Team Mind

Team Mind is a collaborative AI knowledge engine built on the Model Context Protocol (MCP). It provides a persistent, decentralized "brain" that allows AI agents and development teams to share context, ingest documents, and execute semantic searches.

## Architecture & Data Flow

At its core, Team Mind operates as an extensible MCP Server. The architecture separates the communication layer from the storage and ingestion mechanisms, allowing for flexible plugin-based capabilities.

```mermaid
graph TD
    %% AI Clients
    Claude((Claude Desktop / AI Client))

    %% Core Engine
    subgraph Core Engine [Team Mind MCP Server]
        Gateway[MCP Gateway]
        Registry[Plugin Registry]
        Pipeline[Ingestion Pipeline]

        %% Plugins
        subgraph Plugins
            IngestPlugin(Ingestion Plugin)
            RetrievePlugin(Retrieval Plugin)
            MarkdownPlugin(Markdown Plugin)
            TenantPlugin(Tenant Plugin)
        end

        %% Multi-Tenancy Layer
        subgraph Multi-Tenancy
            Storage[Storage]
            SYS[(system.sqlite<br/>plugins · tenants)]
            subgraph Shards
                DB1[(default/data.sqlite)]
                DB2[(user-123/data.sqlite)]
            end
        end
    end

    %% Connections
    Claude <-->|stdio / MCP Protocol| Gateway
    Gateway --> Registry
    Registry --> IngestPlugin
    Registry --> RetrievePlugin
    Registry --> MarkdownPlugin
    Registry --> TenantPlugin

    IngestPlugin -->|Triggers| Pipeline
    Pipeline -->|routes by tenant_id| Storage
    Storage -->|injects bundle.records| MarkdownPlugin
    Storage --- SYS
    Storage --- DB1
    Storage --- DB2
    RetrievePlugin -->|Fetches full docs| Storage
```

### Core Components

- **MCP Gateway**: Handles the standard MCP protocol lifecycle and routing between the connected AI client (e.g., Claude) and the internal registry.
- **Plugin Registry**: Manages registered tools (`ToolProvider`), ingestion processors (`IngestProcessor`), and ingestion observers (`IngestObserver`). Plugins can be added and removed while the server runs, with the tools `register_plugin` and `unregister_plugin`.
- **Ingestion Pipeline**: A two-phase event-driven loop that resolves URIs, routes bundles to the processors enabled for their semantic and media types (Phase 1), then notifies observers with structured events (Phase 2).
- **Search model**: [all-mpnet-base-v2](https://huggingface.co/sentence-transformers/all-mpnet-base-v2) turns each text and each question into a vector, so that a search finds what means the same in other words. It runs on your computer, and no text leaves it.
- **Storage**: An interface with one store behind it so far, an embedded SQLite database for each tenant, utilizing the `sqlite-vec` extension for high-performance semantic vector search and `json1` for metadata.

## Usage

Team Mind is built with `uv` and exposes a unified CLI entry point.

### Starting the Server

To start the MCP Server and connect it to a client:

```bash
# Starts the stdio server (defaults to ~/.team-mind/database.sqlite)
uv run team-mind-mcp start

# Use another database; it is created if it isn't there yet
uv run team-mind-mcp --db-path ./my-project-brain.sqlite start
```

A database is a folder with several SQLite files. `my-project-brain.sqlite` is the name of that folder. The default name, `database.sqlite`, is the one exception: it stands for the folder that it is in, here `~/.team-mind/`.

### The Search Model

The first ingest or search downloads the search model from huggingface.co, about 440 MB. That happens once. If it fails, a running server tries it again after a minute at the earliest. On a computer that can't download it, set `TEAM_MIND_MODEL_DIR` to a folder with the model's `tokenizer.json` and `onnx/model.onnx`.

A database from before Team Mind searched by meaning has to be rebuilt once. Until then a search says so. The records, their ids and their ratings stay as they are:

```bash
uv run team-mind-mcp reindex
```

Stop every server of the older version first, because it would go on storing records that a search can't find. The command names the record types that it had to leave out, because their plugin isn't registered. Run it again once the plugin is back.

### Offline Bulk Ingestion

You can seamlessly pre-load the database with context from local files and directories using the `ingest` subcommand without starting the server:

```bash
# Ingest diverse targets simultaneously
uv run team-mind-mcp ingest ./docs/ ./notes.md

# Leave out files or folders, by name or by path within the target
uv run team-mind-mcp ingest ./docs/ --exclude 'draft-*' --exclude archive

# Only the folder's own files, without its subfolders
uv run team-mind-mcp ingest ./docs/ --no-recursive

# Ingest into a specific tenant shard
uv run team-mind-mcp ingest --tenant-id user-123 ./user-docs/
```

A target can also be a `file://` or `http(s)` address. If one doesn't exist or can't be read, the command names it, stores the others, and exits with 1. It does the same for anything within a folder that can't be read, and skips links that lead nowhere. A file that no plugin reads, such as a picture, is named too, but isn't an error next to files that are stored.

### Live Agent Ingestion

When the server is running, connected AI agents have two ways to add knowledge during a conversation:

- **`ingest_documents`** takes `file://` URIs of local files or directories, `http(s)` addresses of single pages, or text supplied inline, and lets the enabled plugins process it. (The kind of a web page is told from the end of its address, so the bundled Markdown plugin reads `https://…/guide.md` but not an HTML page.)
- **`submit_structured`** takes finished records and stores them if they match the JSON Schema of their record type. `list_record_types` shows which types accept them.

## Building Plugins

Want to extend Team Mind with a new plugin? See the **[Plugin Developer Guide](agent-os/context/architecture/plugin-developer-guide.md)** — it covers what you own (record types, metadata schemas, storage modes, tools), what the platform provides, and includes runnable code examples.

## Development Status

- **Phase 1: Core Engine** - **COMPLETE**
  - SPEC-001: MCP Gateway, SQLite storage, ingestion pipeline, Markdown plugin, CLI
  - SPEC-002: Record type system, plugin-scoped namespacing, scoped queries, discovery tool
  - SPEC-003: IngestProcessor/IngestObserver split, two-phase pipeline, IngestionEvent
- **Phase 2: Intelligence & Weighting** - **COMPLETE**
  - SPEC-004: Usage-based ranking (cumulative average), information decay, tombstoning, doc updates
  - SPEC-005: Idempotent ingestion (content hashing, plugin versioning, IngestionContext)
  - SPEC-006: Plugin lifecycle management (adding plugins while the server runs, filtered subscriptions, persistence)
  - SPEC-007: Reliability seeding — three-layer initial score model (ingest hint > plugin default > 0.0)
  - SPEC-008: Semantic type routing — three-type model (semantic/media/record type), registration-time routing, available vs enabled activation model
  - SPEC-009: Record type rename (`doctype` → `record_type`) throughout codebase
- **Phase 3: Reliability & Extensibility** - **IN PROGRESS**
  - SPEC-010: Multi-tenancy & metadata search — per-tenant SQLite sharding, scatter-gather cross-tenant queries, metadata filters via `json_extract`, optional vector query — **COMPLETE**
  - SPEC-011: Document segments — explicit parent-child hierarchy via `parent_id`, cascade deletes, aggregate scoring from children — **COMPLETE**
  - SPEC-012: Structured ingestion contracts — `submit_structured`, mandatory JSON Schemas enforced by `write_record`, inline content for `ingest_documents` — **COMPLETE**
  - SPEC-013: Storage interface — plugins and tools store and search through `Storage` and `RecordStore`, with SQLite as the first store behind them — **COMPLETE**

---

> **Note:** This project uses [Lit SDLC](https://github.com/buildermethods/lit-sdlc) for structured AI-assisted development. See `AGENTS.md` for the internal workflow.
