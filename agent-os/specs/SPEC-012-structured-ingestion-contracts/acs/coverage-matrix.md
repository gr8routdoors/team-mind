# SPEC-012 — Coverage Matrix

Traceability from stories to acceptance criteria and coverage types.

## Story Coverage

| Story | Happy | Validation | Business rule | Edge | Integration |
|-------|-------|------------|---------------|------|-------------|
| STORY-001 Mandatory schema & guards | AC-001 | AC-002, AC-003 | AC-004 | AC-005, AC-006 | — |
| STORY-002 write_record toolkit | AC-001 | AC-002 | AC-004, AC-005, AC-006 | AC-003, AC-009 | AC-007, AC-008 |
| STORY-003 submit_structured endpoint | AC-001 | AC-004 | AC-002 | AC-005, AC-007 | AC-003, AC-006 |
| STORY-004 Discovery | AC-001 | — | AC-002 | — | AC-003 |
| STORY-005 MarkdownPlugin compliance | AC-001 | AC-004 | AC-002 | — | AC-003 |
| STORY-006 Raw content by-value | AC-001 | AC-002 | AC-005 | AC-003 | AC-004 |
| STORY-007 Documentation & ADR-011 | — (no BDD) | — | — | — | — |

## Tests

All in `tests/core/`.

| Story | AC | Test |
|-------|----|------|
| STORY-001 | AC-001 | `test_submittable_registration.py::test_a_submittable_record_type_is_found_by_its_name` |
| STORY-001 | AC-002 | `test_submittable_registration.py::test_a_schema_that_cannot_check_a_payload_is_refused` |
| STORY-001 | AC-003 | `test_submittable_registration.py::test_an_envelope_field_in_a_submittable_schema_is_refused` |
| STORY-001 | AC-004 | `test_submittable_registration.py::test_only_one_plugin_can_take_submissions_of_a_record_type` |
| STORY-001 | AC-005 | `test_submittable_registration.py::test_several_plugins_can_produce_a_record_type_that_is_not_submittable` |
| STORY-001 | AC-006 | `test_submittable_registration.py::test_a_submittable_record_type_is_found_by_its_name` |
| STORY-002 | AC-001 | `test_write_record.py::test_a_valid_payload_is_stored_as_it_is` |
| STORY-002 | AC-002 | `test_write_record.py::test_an_invalid_payload_writes_nothing` |
| STORY-002 | AC-003 | `test_write_record.py::test_a_type_without_embed_source_gets_no_vector` |
| STORY-002 | AC-004 | `test_write_record.py::test_the_reliability_is_the_starting_score` |
| STORY-002 | AC-005 | `test_write_record.py::test_the_reliability_is_the_starting_score` |
| STORY-002 | AC-006 | `test_write_record.py::test_the_reliability_is_the_starting_score` |
| STORY-002 | AC-007 | `test_write_record.py::test_a_valid_payload_is_stored_as_it_is` |
| STORY-002 | AC-008 | `test_write_record.py::test_a_changed_payload_updates_the_record` |
| STORY-002 | AC-009 | `test_write_record.py::test_a_payload_may_have_a_uri_of_its_own` |
| STORY-003 | AC-001 | `test_submit_structured.py::test_valid_records_are_written` |
| STORY-003 | AC-002 | `test_submit_structured.py::test_an_invalid_record_does_not_hold_up_the_others` |
| STORY-003 | AC-003 | `test_submit_structured.py::test_observers_hear_of_the_record_types_they_filter_for` |
| STORY-003 | AC-004 | `test_submit_structured.py::test_a_type_that_is_not_submittable_is_refused` |
| STORY-003 | AC-005 | `test_submit_structured.py::test_valid_records_are_written` |
| STORY-003 | AC-006 | `test_submit_structured.py::test_submitting_a_uri_again_updates_its_record` |
| STORY-003 | AC-007 | `test_submit_structured.py::test_an_empty_batch_is_refused` |
| STORY-004 | AC-001 | `test_discovery_plugin.py::test_ac_001_submittable_record_type_exposes_schema` |
| STORY-004 | AC-002 | `test_discovery_plugin.py::test_ac_002_submittable_flag_distinguishes_pushable_types` |
| STORY-004 | AC-003 | `test_discovery_plugin.py::test_ac_003_existing_plugin_and_record_filters_still_work` |
| STORY-005 | AC-001 | `test_markdown_compliance.py::test_ac001_ingestion_yields_parent_and_segments` |
| STORY-005 | AC-002 | `test_markdown_compliance.py::test_ac002_chunk_metadata_is_payload_only` |
| STORY-005 | AC-003 | `test_markdown_compliance.py::test_ac003_chunk_writes_go_through_validation`, `test_markdown_compliance.py::test_ac003_plugin_has_no_unvalidated_write_path` |
| STORY-005 | AC-004 | `test_submittable_registration.py::test_the_markdown_plugin_passes_the_guards`, `test_submittable_registration.py::test_a_schema_that_cannot_check_a_payload_is_refused` |
| STORY-006 | AC-001 | `test_raw_content_by_value.py::test_ac001_inline_content_processed_without_fetch` |
| STORY-006 | AC-002 | `test_raw_content_by_value.py::test_ac002_content_without_media_type_rejected` |
| STORY-006 | AC-003 | `test_raw_content_by_value.py::test_ac003_mixed_batch_uri_and_inline` |
| STORY-006 | AC-004 | `test_raw_content_by_value.py::test_ac004_uri_is_identity_key_for_inline` |
| STORY-006 | AC-005 | `test_raw_content_by_value.py::test_ac005_media_type_filtering_applies_to_inline` |

## Summary

- Total stories: 7 (6 BDD-testable, 1 documentation)
- Total ACs: 34
  - STORY-001: 6 · STORY-002: 9 · STORY-003: 7 · STORY-004: 3 · STORY-005: 4 · STORY-006: 5
- Coverage gaps: none for the testable stories. STORY-007 is documentation-only (verified by review, not BDD).

## Cross-cutting guarantees (asserted across stories)

- **No unvalidated write path** — every write goes through `write_record`, except a SPEC-011 parent, which is checked with `validate_record` first (STORY-002 AC-002; STORY-005 AC-003).
- **metadata 1:1 with payload; envelope isolation** — STORY-002 AC-001/AC-009; STORY-005 AC-002.
- **Idempotency on `uri`** — STORY-002 AC-007/AC-008; STORY-003 AC-006; STORY-006 AC-004.
- **Reliability ladder (SPEC-007)** — STORY-002 AC-004/AC-005/AC-006.
