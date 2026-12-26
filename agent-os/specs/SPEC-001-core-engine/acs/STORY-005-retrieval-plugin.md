# STORY-005: Document Retrieval Plugin — Acceptance Criteria

> ACs for a dedicated plugin and ResourceResolver that fetches full document payloads given a URI, handling local vs remote pointers.

---

## Summary

| AC | Title | Coverage |
|----|-------|----------|
| AC-001 | Fetches Text That Was Sent In From the DB | Happy path |
| AC-002 | Fetches Live File Content via URI Pointer | Happy path |
| AC-003 | Handles Unreachable URI Pointers | Edge case |

---

## Acceptance Criteria

### AC-001: Fetches Text That Was Sent In From the DB

**Given** a document whose text was sent in with the ingestion request (inline `content`), and which a plugin stored
**When** the AI client calls `get_full_document` with its URI, and its tenant if that isn't `default`
**Then** nothing is read from the network or the file system
**And** the text comes back exactly as it was sent, from the copy that the tenant's database keeps
**And** if the plugin stored a text of its own (`local_payload`), that text is returned instead

---

### AC-002: Fetches Live File Content via URI Pointer

**Given** an ingested bundle that was stored purely as a Pointer (URI) without duplicating the payload locally
**When** the AI client calls `get_full_document`
**Then** the `ResourceResolver` successfully accesses the live pointer (e.g., local disk or remote fetch)
**And** streams the live content back to the client

---

### AC-003: Handles Unreachable URI Pointers

**Given** an AI client requests a URI pointer that has been deleted or moved since ingestion
**When** the `ResourceResolver` attempts to fetch the target
**Then** it gracefully catches the `404` or `FileNotFoundError`
**And** returns a clean MCP Error string indicating the document is no longer available at that Pointer
