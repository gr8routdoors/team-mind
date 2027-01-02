# SPEC-014: Postgres Store — Design

> **Proposed.** Nothing here is built. Facts about Postgres, pgvector and psycopg come from their own documentation, read on January 2, 2027. Those marked *tried* were also tried on a Postgres 16. pgvector itself wasn't tried, so the first story that uses it measures what matters here.

## The shape

```
src/team_mind_mcp/storage/
    interface.py, records.py, scoring.py, errors.py, tenant_ids.py, wrapper.py
    json_text.py      metadata as JSON text, with the two rules for every store
    postgres/
        address.py    reads the address, and describes it without the password
        connections.py  the pool, a read on one snapshot, a write that takes its turn
        setup.py      the extension, the tables and their version
        store.py      PostgresStorage: tenants, added plugins, each tenant's records
        records.py    PostgresRecordStore, which puts the modules below together
        writes.py     adds, changes and deletes records
        sources.py    finds a source with its segments, and replaces it
        documents.py  reads documents and records back
        search.py     finds records by a vector or by their score
        fields.py     the short values that filters look at
        ratings.py    rates and hides records, and keeps the log
        sent_texts.py keeps the texts that were sent in
        vectors.py    turns vectors into what pgvector reads
        failures.py   turns the driver's errors into Team Mind's
compose.yaml          a Postgres for a person's own computer, and one for the tests
```

The modules match those of the SQLite store, which goes. Only the command line knows which store it opens.

The interface keeps its calls and types. Three of its promises get more exact: see [Changes to the interface](#changes-to-the-interface).

## The tables

They are in a Postgres schema named `team_mind`, so that they stay apart from anything else in the database. A second knowledge base needs a second database.

| Table | What it has | Key |
|-------|-------------|-----|
| `tenants` | `tenant` (a number), `tenant_id` (the name), `metadata`, `vectors_version`, `created_at` | `tenant`; `tenant_id` is unique |
| `plugins` | The plugins that were added while the server ran, as today | `name` |
| `records` | One row for each document, segment and record | `(tenant, id)` |
| `vectors` | `tenant`, `record_id`, `embedding vector(768)` | `(tenant, record_id)` |
| `sent_texts` | `tenant`, `record_id` of the document that the text is kept with, `text` | `(tenant, record_id)` |
| `feedback_log` | One row for each rating or hiding, which outlives its record | `id` |
| `schema_version` | One row with the version of these tables | none |

`records` has these columns:

| Column | Type | Meaning |
|--------|------|---------|
| `tenant` | `bigint` | The tenant, as in `tenants` |
| `id` | `bigint`, generated | Unique in the whole database, and never used again |
| `uri`, `plugin`, `record_type` | `text` | The record's key |
| `uri_hash` | `bytea` | SHA-256 of the URI. A long URI doesn't fit in an index: Postgres stops at about 2,700 bytes (*tried*). |
| `parent_id` | `bigint` | The document that a segment belongs to |
| `metadata` | `json` | Exactly what was saved |
| `fields` | `jsonb` | The short values that filters look at |
| `has_local_payload` | `boolean` | Whether the metadata has a text under that name, which decides where a sent text goes |
| `content_hash`, `plugin_version`, `semantic_type`, `media_type` | `text` | As today |
| `score` | `double precision` | NULL for a document that only holds its segments |
| `ratings`, `hidden`, `half_life_days`, `last_feedback_at` | | What the ranking needs |
| `saved_at` | `timestamptz` | When the record was first saved. Its score fades from then on, also after an update, as today. |

**What the keys enforce:**

- `(tenant, parent_id)` refers to `(tenant, id)` in the same table. So a segment can't belong to another tenant's document (*tried*). The vectors and sent texts refer to their record in the same way, and go when it goes.
- `(tenant, uri_hash, plugin, record_type)` is unique. So no tenant has two records under one key, whatever two programs do at once. The same index finds everything under a URI.
- `(tenant, parent_id)` has an index, for reading and deleting a document's segments.

**Two things that pgvector's README suggests for speed:** the vectors are in a table of their own, and are stored uncompressed next to each other (`STORAGE PLAIN`). A search then reads vectors and short rows, and never the large metadata of records that it won't return.

## Keeping tenants apart

A `PostgresRecordStore` belongs to one tenant, and is the only thing that runs SQL on records. Every statement in it has the tenant in its `WHERE` clause or its new row. Nothing in the interface lets a caller name another tenant.

Three things keep it that way:

1. The keys above refuse a row that links two tenants.
2. Each module gets the tenant together with the connection, as one object. So a new query has the tenant at hand, and no signature can leave it out.
3. A shared test stores the same sources in two tenants, then calls every method of `RecordStore` on one of them. What the other has must stay the same, and must not show up. The test fails if the interface has a method that it doesn't cover, so a later method can't be forgotten.

**This is a wall between honest programs, not between hostile ones.** Anyone with the database's password can read every tenant. The same was true of anyone who could read the folder. Permissions come in Phase 4.

**The rules for tenant ids stay as they are,** look-alikes included, because they hold in every store. Two programs that add look-alikes at once can't both get in: adding a tenant takes a lock on the list first. The refusal's wording changes, since it speaks of folders.

**A search over several tenants** still asks one after the other and merges the answers (`search.py`). One query for all of them would be quicker, and can come later without a change for anyone.

## Finding the nearest records

```sql
SELECT r.id, v.embedding <-> %(vector)s AS distance, ...
FROM vectors v JOIN records r ON (r.tenant, r.id) = (v.tenant, v.record_id)
WHERE v.tenant = %(tenant)s AND NOT r.hidden
  AND r.plugin = ANY(%(plugins)s) AND r.fields @> %(fields)s
ORDER BY distance, r.id
LIMIT %(limit)s
```

Postgres compares the vector with every record of the tenant that passes the filters. There is no index on the vectors.

**Why no approximate index at first:**

- The interface promises that filters and hidden records never leave a search short. An HNSW index finds neighbors first and filters after. It looks at 40 of them unless told otherwise and at most 1,000, while a search may ask for 4,096. So it needs a second way of searching behind it for when too few come back.
- Tenants share the table. pgvector's README warns that one tenant's vectors then affect what another's search finds and how fast it is.
- SQLite compares all vectors today, so nothing gets worse.
- It can be added later without touching the data or the interface.

**How far that goes.** The work grows with the records of one tenant, not with the database. Story 2 measures it before anything is built on it: 100,000 records in one tenant, next to another tenant with as many, the 40 nearest ones, with and without a filter. **If the median takes longer than one second on GitHub's runner, the build stops and this decision is made again.** The steps to try, in order: let Postgres use several processor cores for it, store the vectors with half the precision, then an HNSW index with the comparison above as the fallback. The numbers go into this document.

SPEC-013 sketched the last of these on paper, before this was worked out. This replaces that sketch.

**Ranking** stays where it is: Team Mind asks for four times as many records as it shows, and ranks them in `scoring.py`. `find_best_rated` sorts in Postgres with the same formula, and the shared tests hold the two together.

## Metadata, kept exactly and filtered

Two promises pull in different directions. What is saved comes back the same, down to the order of fields, 3 apart from 3.0, and any character. And any field at the top level can be filtered by.

- Postgres's `json` type keeps the text as it came, but can't be searched once a text in it has a NUL character: reading any field then fails (*tried*).
- Its `jsonb` type can be searched, but reorders fields and refuses a NUL character.

So both are used. `metadata` is `json`, written with Python's own escapes. `fields` is a small `jsonb` object made by one function in `fields.py`:

- It has each top-level field that a filter can name (letters, digits and underscores) and whose value is a text, a number or true or false.
- Each value is stored **as the text of its JSON**: `"draft"` with its quotation marks, `3`, `true`. So 3, "3" and true are three different texts, and a NUL character is only an escape in them.
- A number that is whole is written without a fraction, so 3.0 and 3 match, as they do in Python and do today.
- A value longer than 200 characters is stored as `sha256:` and its hash. No other value starts that way, because a text starts with a quotation mark. This keeps the row short when a field holds a whole document.

A filter goes through the same function, and `fields @> filter` is then true exactly if every field is equal and of the same type (*tried*). A list or an object never matches, because it isn't in `fields`.

**Sent texts** are stored as a JSON text too, for the same reason: a text may have a NUL character in it.

**Other texts,** such as URIs, type names and the reason of a rating, are ordinary `text` columns. Postgres refuses a NUL character there, and half of a surrogate pair can't be written as UTF-8 at all. Either is a `StorageError` for that record alone, and the message says which character it is. SQLite takes the first and refuses the second. Nothing that Team Mind does needs either.

## Two rules for every store

Both are in `storage/json_text.py`, which turns metadata into JSON for whichever store is at work. They are checked before anything is written.

**NaN and infinity are refused.** JSON has no form for them, and Postgres refuses them in both types (*tried*). The interface says already what happens then: a `TypeError`, and nothing has changed. Python's own JSON code writes them anyway unless told not to, so today they slip through. `submit_structured` reports such a record by itself and stores the others. The same goes for anything else that Python can't write as JSON, such as a number with thousands of digits.

**A record takes at most 10 MB,** which is 10,000,000 bytes of metadata, as JSON in UTF-8. The escapes that Postgres is given make some texts longer, and don't count. A sent text may take as much again, since it is stored by itself. Anything larger is a `RecordTooLargeError` that names the size and the limit. Postgres could take more, up to 1 GB in a field. But MongoDB stops at 16 MB for a document, and a record that only one store can hold would be stuck there. Only the record at hand fails: a batch goes on, and a source keeps its old version.

What to do about a larger document is up to its plugin: store it as segments, or store a pointer to it. The error says so.

**For the next milestone:** Postgres's keyword index takes at most 1 MB of words for one record. So a long document has to be indexed by its segments, or in parts.

## Writing

Every write is one transaction. It begins by locking the tenant's row:

```sql
SELECT vectors_version FROM tenants WHERE tenant = %s FOR NO KEY UPDATE
```

So two writes to one tenant take turns, and each one sees what the last one left. Writes to different tenants don't meet. Reading never waits, and is never blocked. This is what SQLite does today with a file, and it is why the rules below can carry over as they are:

- **A source** is replaced only if its revision is still the one that the caller saw. The check comes after the lock, so nothing can slip in between.
- **Scores** come from `scoring.score_after`, called between reading and writing the row.
- **Sent texts** follow the rules in `sqlite/sent_texts.py`. The text stays with the plugin's oldest document under the URI, moves when that one goes, and isn't kept where the plugin has a `local_payload`. Only the place is different: a table in place of a reserved name in the metadata. `keep_sent_text` looks first, and takes no lock if there is nothing to change.

**Within one program** writes to the same tenant wait for each other before they ask for a connection. So they can't use up the connections that searches need, and a long queue of its own never counts as a lock that couldn't be had.

**How long anything waits:**

| What | How long | Then |
|------|----------|------|
| Another program's write to the same tenant | 10 seconds | `StorageError`, and nothing has changed |
| The server's answer to a new connection | 10 seconds, unless the address says otherwise | The same |
| A free connection, while all four are in use | 30 seconds | The same |
| The database at startup | 30 seconds | A message with the reason, and exit code 1 |
| A network that went dead | 30 seconds | `StorageError`. The next call gets a new connection. |
| A transaction that was left open | 60 seconds | Postgres ends it, so a program that hangs doesn't lock a tenant for good |

**If the connection breaks during the last moment of a write,** nobody can say whether it was stored. The call raises a `StorageError` either way, and doesn't try again by itself. Repeating a save, a replacement or a deletion is safe. Repeating a rating could count it twice. The interface's promise gets this one exception, because no server across a network can do better.

**Cancelling a call** ends its transaction, and nothing has changed, apart from the same last moment.

## Reading

A read that needs more than one query runs them all on one snapshot (`REPEATABLE READ`, read only). So a document never comes with the segments of its next version.

`each_record` reads a page at a time by id, and holds no connection in between, because the caller embeds texts meanwhile.

No call holds two connections. So calls can't wait for each other's.

## Connections

`psycopg`'s `AsyncConnectionPool`, with one connection kept and at most four. A server that one AI client talks to rarely needs two. Postgres takes 100 by default, so there is room for many servers. The pool checks a connection before it hands it out, and replaces one that a restart of the database has broken.

Each new connection sets the timeouts above, UTF-8, and where to look for tables: `team_mind`, and the schema that has the extension, which isn't the same on every hosted service.

`open` and `close` come in pairs. Today no command closes the storage that it opened, which SQLite forgave. Each now does, also when it fails.

On Windows, psycopg doesn't work with Python's usual event loop, so the command line asks for the other one (`SelectorEventLoop`). The checks run on Linux only, as they do today, so Windows is untested.

## The address

```bash
team-mind-mcp start                                                   # the local one
team-mind-mcp --database postgresql://devon@db.example.com/brain start
TEAM_MIND_DATABASE_URL=postgresql://devon:secret@db.example.com/brain team-mind-mcp start
```

**Which one counts:** `--database`, then `TEAM_MIND_DATABASE_URL`, then the local one, which is `postgresql://team_mind:team_mind@127.0.0.1:15432/team_mind`. Parts that the chosen address leaves out come from Postgres's own variables (`PGHOST`, `PGPASSWORD` and so on) and its defaults, because psycopg uses Postgres's own library for that.

**The password** can be in three places:

1. **Postgres's password file,** `~/.pgpass` (on Windows `%APPDATA%\postgresql\pgpass.conf`). *The README recommends this one.* On macOS and Linux, only its owner may be able to read it, or Postgres's library ignores it.
2. **`TEAM_MIND_DATABASE_URL`,** which suits the settings of an MCP client or a hosted service.
3. **`PGPASSWORD`.**

`--database` with a password in it is refused, with a pointer to the other three. Every user of a computer can see the options of its running programs, and shells keep them in their history. Team Mind itself writes the password nowhere.

**It never shows the password.** Messages name the user, host, port and database, from the parts of the address and never from the address itself. One case needs care: if a password has a `/` or `@` in it that isn't escaped, Postgres's library takes a piece of it for the port or the host, and its error shows that piece (*tried*). So Team Mind checks the address first. A port that isn't a number, or an `@` in the host or the database's name, is refused with our own words: the address can't be read, and signs such as `/` and `@` in a password have to be written as `%2F` and `%40`. An address that the library can't read at all gets the same message, without the library's.

**Encryption.** The library encrypts if the server offers it, and quietly doesn't otherwise. For a server on another computer, Team Mind asks for `sslmode=require`, unless the address or `PGSSLMODE` says something else. That stops someone who only listens. To be sure of the server's identity as well, a person adds `sslmode=verify-full`, which the README mentions.

## Opening a database

1. **Connect.** While that fails, try again for up to 30 seconds. The reason is printed at the first failure, so nobody watches a silent program. After a computer starts, Docker may take longer than the AI client.
2. **Check** that Postgres is 16 or later and that the database stores text as UTF-8.
3. **Look at the version of the tables.** If it is the current one, that is all, and nothing was locked. If it is from a newer Team Mind, stop, so that an older one can't damage it.
4. **Otherwise set up,** in one transaction, and with a lock so that two programs don't do it at once: switch pgvector on, check that it is 0.8 or later, then make the schema, the tables and the tenant "default". Each later version of the tables adds a step.

**Turning on pgvector may need an administrator.** The extension isn't marked as trusted, so only a superuser can switch it on. The local Postgres makes its user one, and hosted services have their own way. If it is on already, an ordinary user is enough (*tried* with another extension). If Team Mind may not do it, it prints the one line to run: `CREATE EXTENSION vector;`.

Each message says what was wrong, which database it was, and what to do. No traceback:

| What | Exit code |
|------|-----------|
| The address can't be read, or has a password in `--database` | 2 |
| No answer within 30 seconds, or the login was refused. For the local address: `docker compose up -d` starts it. | 1 |
| pgvector isn't installed, is too old, or may not be switched on | 1 |
| Postgres is too old, or the database isn't UTF-8 | 1 |
| The tables are from a newer Team Mind | 1 |

## A Postgres on a person's own computer

```yaml
name: team-mind
services:
  database:
    image: pgvector/pgvector:1.0.0-pg19
    restart: unless-stopped
    environment:
      POSTGRES_USER: team_mind
      POSTGRES_DB: team_mind
      POSTGRES_PASSWORD: ${TEAM_MIND_DB_PASSWORD:-team_mind}
    ports: ["127.0.0.1:15432:5432"]
    volumes: ["data:/var/lib/postgresql"]
    healthcheck:
      test: ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", "team_mind"]
      interval: 2s
      retries: 30
  test-database:                     # only for Team Mind's own tests
    image: pgvector/pgvector:1.0.0-pg19
    profiles: [tests]
    environment:
      POSTGRES_PASSWORD: postgres
      POSTGRES_INITDB_ARGS: -c fsync=off -c synchronous_commit=off
    ports: ["127.0.0.1:15433:5432"]
    tmpfs: [/var/lib/postgresql]
volumes:
  data:
```

- **Only this computer can reach it.** The port is open on 127.0.0.1 alone. It is 15432 and not the usual 5432, so it doesn't clash with a Postgres that is there already.
- **It starts again with Docker,** so the AI client finds it after a restart.
- **The data is in a volume with a fixed name,** wherever the repo is. `docker compose down` keeps it, and `down --volumes` deletes it. The README says both.
- **The password is known,** and the default address has it. On a computer with several users, set `TEAM_MIND_DB_PASSWORD` before the first start, and the address to match. This is the one setting that Postgres only reads when it makes the database.
- **The version is fixed.** A new major version of Postgres can't read the old one's files. So raising it is a change of its own, with instructions.

**Without Docker Desktop,** the same file works with other programs that run compose files. An installed Postgres works too: packages of pgvector exist for Debian, Ubuntu, Red Hat and Homebrew, and on Windows it has to be compiled. So does a hosted Postgres that offers pgvector.

## Changes to the interface

Only what is written there changes, not the calls:

- **Metadata:** NaN and infinity are named among the things that raise a `TypeError`.
- **Size:** "Each takes at least 10 MB" becomes "Each takes exactly 10 MB".
- **Failures:** "has changed nothing" gets the exception of a connection that breaks in a write's last moment.

Once SQLite is gone, so is what only its older files needed: several records under one key. `StoredSource.versions`, a list, becomes `version`, which is one or None. That restructures callers, so it is a pull request of its own.

## The driver

`psycopg[binary,pool]`, version 3. It brings Postgres's own library with it, so a person installs nothing else. It supports Python 3.11 and later and Postgres 16 to 19, has types for strict checking, and can refuse SQL that isn't a fixed text. Values never become part of a statement: each is passed as a parameter. Its licence is the LGPL 3, which allows use from a program under any licence.

pgvector's own Python package isn't needed. Vectors are written as text and cast, in `vectors.py`.

## How the tests get a Postgres

- **On GitHub,** each of the two jobs has the image as a service. The job with Python 3.11 uses Postgres 16, and the one with 3.13 uses 19. The first also has pgvector 0.8, and the second the version in `compose.yaml`. So the oldest and the newest are both tested at no extra time.
- **Locally,** `docker compose up -d test-database` starts a second Postgres on port 15433. It keeps its data in memory, and is never the one with a person's records. It only starts when it is asked for by name.
- **Any other Postgres** works through `TEAM_MIND_TEST_DATABASE_URL`. Without one that answers, the tests that need it fail with one clear line. They are never skipped, because a skipped test looks like a passing one.

Each test gets a database of its own, copied from a template that has the tables. That takes about 30 milliseconds (*tried*). Deleting one takes longer, so each run first deletes what earlier runs left. Names are random, so two runs can share a server. `tests/conftest.py` takes `TEAM_MIND_DATABASE_URL` and the `PG` variables away from every test, so none can reach a person's database by accident.

The command line and server tests use a fresh, empty database, because creating the tables is part of what they prove.

Which test goes, and what takes its place, is in [replaced-tests.md](replaced-tests.md).

## What this leaves for MongoDB

Nothing outside `storage/postgres/` and the command line knows about Postgres, and a test makes sure of that. A MongoDB store would be one more package that passes the shared tests, and a choice by the start of the address (`mongodb://`). The size limit and the JSON rules are shared, so a record that Postgres took fits there too, kept as text in the same way.

## Turned down

- **A database or schema for each tenant.** It looks most like today's files. But each tenant would need its own tables, every upgrade would run once for each of them, and adding one would need rights to create things.
- **A partition for each tenant.** pgvector suggests it for an approximate index that keeps tenants apart. Without such an index, it has the same costs and brings nothing.
- **Row-level security.** Postgres adds the tenant to each query by itself. But it doesn't hold for the tables' owner or a superuser unless it is forced, and the local user is both. It fits once tenants have users of their own (Phase 4).
- **An approximate index now.** See [Finding the nearest records](#finding-the-nearest-records).
- **Only `jsonb` for metadata.** It reorders fields and refuses a NUL character. Clients see the order.
- **An index on `fields`.** A search reads all of the tenant's rows anyway. It can be added without a change to the data.
- **Keeping SQLite for small use.** Devon decided on one database. Two would mean two ways for keyword and sound search to behave.
- **Postgres inside Team Mind's package.** A person would need no Docker. But pgvector would have to be built for every system, and Team Mind would have to start, stop and upgrade a server.
- **`asyncpg`.** It is faster, and speaks to Postgres without its library. So it only knows some of the address's options, and each difference would be ours to explain.
- **SQLAlchemy.** It hides the differences between SQL databases. The interface does that already, and the statements here are few.
- **Trying a failed write again.** A rating could count twice, and writes that take turns have little reason to fail.
- **A settings file for the address.** Another place for a password, which we would have to protect.
- **A limit that differs by store.** The same record would be fine on one computer and refused on another.

## Execution plan

Each step is one or more pull requests. Each leaves `main` working and its tests passing, and either changes behavior or restructures code. SQLite stays the store that people get until step 5.

| # | Story | Pull requests |
|---|-------|---------------|
| 1 | STORY-001 | The two rules in `json_text.py`, for the SQLite store, with shared tests |
| 2 | STORY-002 | psycopg and the Postgres service in the checks · address, connection and setup · tenants and plugins · **the speed of a search, measured** |
| 3 | STORY-003 | Save, read and delete · replace a source · sent texts |
| 4 | STORY-004 | Both searches · feedback · upkeep of the vectors. All shared tests pass on both stores. |
| 5 | STORY-005 | The other tests stop depending on SQLite's tables (restructures) · the command line, `compose.yaml` and the README move to Postgres (changes behavior) |
| 6 | STORY-006 | SQLite goes · `StoredSource` loses its list |
| 7 | STORY-007 | The remaining documents and decision records |

While the Postgres store grows, `tests/stores.py` lists the test files that it passes so far. Step 4 removes that list.

The store is written anew, so steps 2 to 4 aren't something a person can see. The only moment that changes anything for them is step 5, and undoing that one pull request brings SQLite back until step 6.
