# SPEC-014: Tests that Know SQLite

Every test that knows about SQLite or its files, and what becomes of it. **AC** numbers are in [acs/](acs/coverage-matrix.md): *3 / AC-006* is AC-006 of STORY-003. *Shared* tests are those in `tests/core/storage/`, which every store has to pass.

There are three outcomes:

- **Replaced:** a test on Postgres, or a shared one, shows the same thing.
- **Moved:** the same test runs on Postgres, and only how it is set up changes. Those that look inside the store go to `tests/core/postgres/`.
- **Removed:** what it shows no longer exists.

## The SQLite store's own tests (`tests/core/sqlite/`)

### test_sqlite_engine.py

| Test | Outcome |
|------|---------|
| `test_without_the_vector_extension_nothing_is_opened` | Replaced by 2 / AC-004 |
| `test_an_open_file_waits_ten_seconds_for_its_turn_to_write` | Replaced by 3 / AC-003 |
| `test_other_writers_wait_from_the_start_of_a_step` | Replaced by 3 / AC-003 |
| `test_others_can_read_during_a_large_step` | Replaced by 3 / AC-004 |
| `test_a_source_with_no_sent_text_needs_no_turn_to_write` | Moved |
| `test_a_database_opens_while_another_program_writes` | Replaced by 2 / AC-001 |
| `test_a_step_that_fails_leaves_nothing` | Replaced by 3 / AC-006 |
| `test_a_deletion_that_fails_halfway_deletes_nothing` | Replaced by 3 / AC-006 |
| `test_saving_goes_on_after_sqlite_undid_a_step_by_itself` | Replaced by 3 / AC-006, where the next call has to work |
| `test_a_source_that_is_stored_halfway_keeps_its_old_version` | Replaced by 4 / AC-004 |
| `test_an_update_that_stops_halfway_changes_nothing` | Replaced by 3 / AC-006 |
| `test_an_error_goes_by_the_name_that_sqlite_has_for_it` | Moved: the name is that of the driver's error |
| `test_a_record_that_is_too_large_is_refused` | Replaced by the shared 1 / AC-002 |
| `test_an_id_that_is_too_large_for_sqlite_is_an_error_of_the_store` | Replaced by 3 / AC-010. Such an id is now treated as any unknown one. |
| `test_another_program_can_write_during_a_large_batch` | Moved |
| `test_a_batch_that_writes_little_is_not_slowed_down` | Removed. Batches paused now and then so that others could write to the file. Postgres hands out the turns itself. |

### test_sqlite_storage.py

| Test | Outcome |
|------|---------|
| `test_nothing_is_opened_before_it_is_asked_for` | Moved: no connection before `open` |
| `test_the_system_file_has_the_plugins_and_the_tenants` | Removed. The shared tests show that both are kept. |
| `test_an_opened_tenant_is_kept_for_the_next_use` | Removed. A tenant no longer has a file to keep open. |
| `test_the_tenant_unused_for_longest_makes_room` | Removed, for the same reason |
| `test_closing_closes_every_tenant_and_the_system_database` | Replaced by 5 / AC-008 |
| `test_a_tenants_database_is_made_when_it_is_first_opened` | Removed. A tenant is a row, made when it is added. |
| `test_a_tenant_has_to_be_created_before_it_is_opened` | Replaced by the shared `test_a_tenant_that_was_not_created_has_no_records` |
| `test_a_tenants_database_only_holds_its_records` | Replaced by 4 / AC-005 |

### test_tenant_folders.py

| Test | Outcome |
|------|---------|
| `test_ordinary_names_get_their_own_folder` | Replaced by a shared test: each of these names can be used, and has records of its own |
| `test_a_relative_data_folder_works` | Removed. There is no folder. |
| `test_look_alikes_added_at_the_same_moment_do_not_both_get_in` | Moved: 2 / AC-008 |
| `test_a_tenant_from_before_the_rules_still_opens` | Removed. No database has such a tenant. |
| `test_a_registered_id_that_names_no_folder_is_not_opened` | Removed. The id leads to no folder, so it can do no harm. |
| `test_a_registry_row_without_an_id_does_no_harm` | Removed. The table doesn't allow such a row. |

### test_semantic_type_schema.py

| Test | Outcome |
|------|---------|
| `test_a_record_has_a_semantic_type_and_a_media_type` | Moved. Both are stored, but no call reads them back yet, so a shared test can't show them. |
| `test_there_is_an_index_on_the_semantic_type` | Removed. Nothing looks records up by it. |
| `test_records_from_before_the_two_types_are_kept` | Removed with the upgrades of older files |
| `test_plugins_from_before_their_types_are_kept` | Removed with them |

### test_storage_schema.py

| Test | Outcome |
|------|---------|
| `test_a_new_database_has_its_tables` | Replaced by 2 / AC-001 |
| `test_a_new_database_has_its_indexes` | Replaced by 2 / AC-001 |
| `test_an_older_database_is_brought_up_to_date` | Removed with the upgrades of older files. The first change to the Postgres tables brings a test of its own. |
| `test_an_older_database_gets_a_log_and_a_count_of_ratings` | Removed with them |
| `test_a_record_from_before_weights_counts_as_unrated` | Removed with them |
| `test_a_record_whose_metadata_is_null_matches_no_filter` | Removed. The table doesn't allow such a record. |

### test_older_files.py

All six are removed. They are about several records under one key, and about columns that were missing once. The Postgres tables allow neither.

`test_the_oldest_of_several_records_is_updated`, `test_deleting_what_was_stored_twice_deletes_both`, `test_every_version_of_a_source_is_replaced`, `test_a_segment_takes_over_the_oldest_of_several_records`, `test_feedback_from_before_ratings_were_counted_is_taken_over`, `test_a_database_without_hashes_and_versions_gets_them`

### test_stored_rows.py

| Test | Outcome |
|------|---------|
| `test_a_record_is_stored_with_all_it_is_given` | Moved, for the same reason |
| `test_a_record_has_defaults_for_what_it_is_not_given` | Moved, for the same reason |
| `test_a_new_record_has_a_weight_without_ratings` | Replaced by the shared `test_a_new_record_has_a_score_but_no_rating` |
| `test_an_update_changes_the_metadata_and_nothing_else` | Replaced by the shared `test_a_record_that_is_saved_again_keeps_what_it_was_given_since` |
| `test_a_deleted_document_leaves_no_row` | Moved: no row is left in any table but the feedback log |
| `test_a_segment_takes_over_all_of_the_feedback` | Replaced by the shared `test_a_segment_takes_over_the_feedback_on_the_old_one` |
| `test_a_record_keeps_the_types_that_an_update_leaves_out` | Moved, for the same reason as the types above |

Before a test is deleted, its shared successor is read again, and gets whatever it lacks.

## Tests of the command line

| Test | Outcome |
|------|---------|
| `test_cli.py`: `test_the_database_is_where_it_was_asked_for` | Replaced by 5 / AC-002 |
| `test_cli.py`: `test_the_database_is_in_the_home_folder_by_default` | Replaced by 5 / AC-002 |
| `test_cli.py`: `test_a_folder_is_ingested_with_its_subfolders`, `test_a_command_ends_once_a_search_finds_what_it_stored` | Moved |
| `test_cli.py`: `test_nothing_to_read_for_a_new_tenant_is_named`, `test_a_web_address_that_does_not_answer_is_named` | Moved. They name no database today, so they get the test's own. |
| `e2e/test_command_line.py`: `test_data_stays_in_the_chosen_folder` | Replaced by 5 / AC-002. The home folder is still left alone. |
| `e2e/test_command_line.py`: `test_two_databases_in_one_folder_stay_separate` | Moved: two databases on one server |
| `e2e/test_command_line.py`: `test_data_from_an_older_version_is_pointed_out` | Removed. It is about where older versions put their files. |
| `e2e/test_command_line.py`: `test_a_database_that_exists_opens_without_a_notice` | Removed with the notice. A wrong name is an error on Postgres, not a new, empty database. |
| `e2e/test_command_line.py`: `test_a_file_that_is_no_database_is_refused` | Replaced by 5 / AC-003 and 2 / AC-005: what is no address is refused |
| `e2e/test_tenants.py`: `test_each_tenant_has_its_own_data_file` | Moved, without the look at the file: no other tenant sees the note |
| `e2e/test_tenants.py`: `test_a_tenant_name_that_is_not_a_folder_name_is_refused` | Moved, without the look at the folders |

## Other tests that look inside the database

These stay, and run on Postgres. Unless it says otherwise, only how they look inside, or play another program, changes.

- **`tests/looking_inside.py` and `tests/installation.py`** do it for all others. They get the same functions for Postgres. `save_copy`, which makes a second record under one key, goes.
- **`tests/stores.py`, `tests/conftest.py`, `tests/core/conftest.py`** open the stores. They give out Postgres stores in place of SQLite ones, and no test can reach a person's database through them: 5 / AC-010.
- **`test_feedback_tool.py`:** `test_feedback_stays_in_the_tenant_that_it_names` expects the same id in two tenants. Ids are now unique in the whole database, so it is written anew: feedback for a record of one tenant, sent to another, changes nothing.
- **`test_scatter_gather.py`:** `test_a_damaged_tenant_does_not_stop_the_others` damaged a tenant's file. One tenant alone can no longer break that way, so a stand-in store fails for it. `test_records_stay_usable_while_others_are_used` and `test_a_search_during_an_ingestion_does_not_break_it` are about few open files. They run with a pool of one connection. So does `test_a_question_to_a_tenant_may_wait_for_other_work`.
- **`test_reindex.py`:** `test_work_that_is_cut_short_leaves_the_index_marked_as_old`, `test_a_database_in_use_is_reported_without_a_traceback`, `test_the_command_names_the_types_that_it_left_as_they_were`, and `test_every_record_of_every_tenant_gets_a_new_vector`, which makes the store read three records at a time.
- **`test_markdown_updates.py`, `test_sent_texts.py`:** the other program that writes at the same time is a second store, or an open transaction.
- **`e2e/test_search_by_meaning.py`, `e2e/test_ranking.py`:** the ones that make records older, or give them the vectors of an older version.
- **Only an import or an option changes:** `test_composite_scoring.py`, the rest of `test_feedback_tool.py`, `test_file_uris.py`, `test_idempotent_ingestion.py`, `test_ingest_interfaces.py`, `test_ingestion_routing.py`, `test_markdown_plugin.py`, `test_markdown_record_types.py`, `test_mcp_cli_semantic.py`, `test_pipeline_propagation.py`, `test_plugin_lifecycle.py`, `test_raw_content_by_value.py`, `test_retrieval_plugin.py`, `test_source_records.py`, `test_submit_structured.py`, `test_write_record.py`.

## The boundary (`tests/core/test_store_boundary.py`)

All four tests stay. In STORY-005 they allow both stores, and the helpers that only SQLite's own tests still need move into `tests/core/sqlite/`. In STORY-006 they are about Postgres alone: 6 / AC-002.

| Today | Then |
|-------|------|
| `test_only_the_sqlite_store_uses_sqlite` | `test_only_the_postgres_store_uses_postgres` |
| `test_only_the_command_line_chooses_the_store` | The same |
| `test_only_the_tests_of_the_sqlite_store_look_inside_its_files` | `test_only_the_tests_of_the_postgres_store_look_inside_its_tables` |
| `test_the_shared_storage_tests_work_for_any_store` | The same |
