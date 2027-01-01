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
| STORY-004 | AC-001 | `test_discovery_plugin.py::test_an_entry_tells_what_a_caller_can_submit` |
| STORY-004 | AC-002 | `test_discovery_plugin.py::test_an_entry_tells_what_a_caller_can_submit` |
| STORY-004 | AC-003 | `test_discovery_plugin.py::test_the_filters_choose_what_is_listed` |
| STORY-005 | AC-001 | `test_markdown_plugin.py::test_a_page_is_stored_with_a_segment_for_each_paragraph` |
| STORY-005 | AC-002 | `test_markdown_plugin.py::test_a_page_is_stored_with_a_segment_for_each_paragraph` |
| STORY-005 | AC-003 | `test_markdown_plugin.py::test_a_chunk_has_to_be_a_text`, `test_markdown_plugin.py::test_the_plugin_stores_nothing_that_its_schemas_refuse` |
| STORY-005 | AC-004 | `test_submittable_registration.py::test_the_markdown_plugin_passes_the_guards`, `test_submittable_registration.py::test_a_schema_that_cannot_check_a_payload_is_refused` |
| STORY-006 | AC-001 | `test_raw_content_by_value.py::test_an_inline_text_is_stored_and_read_back_without_a_fetch` |
| STORY-006 | AC-002 | `test_raw_content_by_value.py::test_every_problem_is_named_when_nothing_can_be_stored` |
| STORY-006 | AC-003 | `test_raw_content_by_value.py::test_a_file_and_an_inline_text_can_be_ingested_together` |
| STORY-006 | AC-004 | `test_raw_content_by_value.py::test_a_text_takes_the_place_of_the_earlier_one_with_its_uri` |
| STORY-006 | AC-005 | `test_raw_content_by_value.py::test_only_processors_for_its_media_type_receive_an_inline_text` |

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
