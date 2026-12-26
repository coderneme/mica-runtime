#!/bin/sh
# Daily checks: sh scripts/verify.sh [source|prebuilt]
# Only an explicit --extended selects integration trials and measurements.
set -eu
cd "$(dirname "$0")/.."
extended=false
if [ "${1-}" = --extended ]; then
    extended=true
    shift
else
    export CARGO_NET_OFFLINE=true
    if [ "$#" -gt 1 ]; then
        echo 'Daily checks do not collect measurements. Review the extended suite first.' >&2
        exit 2
    fi
fi
case "$#" in 0) mode=source;; 1|2) mode=$1;; *) exit 2;; esac
case "$mode" in source|prebuilt) ;; *) echo 'Use source or prebuilt' >&2; exit 2;; esac
out=""
if [ "$#" -eq 2 ]; then
    out=$2
    mkdir -- "$out"
fi
measure() {
    if [ -n "$out" ]; then
        (set -C; python3 "scripts/$1.py" > "$out/$2.json")
        cat "$out/$2.json"
    else
        python3 "scripts/$1.py"
    fi
}
case "$mode" in
  source)
    cargo fmt --all --check
    cargo clippy --locked --all-targets -- -D warnings
    if [ "$extended" = true ]; then
        cargo test --locked
        cargo test --locked --bin mica -- --ignored --exact protocol::tests::slow_client_does_not_block_other_sessions
    else
        # Name the daily cases so new integration tests cannot join by discovery.
        cargo test --locked --lib --bin mica --example decision --example field_check -- --exact --test-threads=4 \
            tests::reuse_on_independent_inputs tests::reports_and_waits rejected_change_keeps_previous_rule \
            plan::tests::conditions_belong_to_fields tests::charge_and_duration_must_match_on_one_row tests::trace_billed_calls_in_one_stage \
            tests::declared_fields_locate_the_script_error check_rules_before_opening_input \
            tests::matched_is_the_validated_report_count tests::a_later_pass_changes_the_decision \
            plan::tests::pipelines plan::tests::duration_filter plan::tests::rejects_unsafe_or_malformed_plans \
            plan::tests::field_locations plan::tests::field_spelling plan::tests::numeric_arguments \
            plan::tests::local_selection stream::select::tests::ordered_output stream::select::tests::check_every_row \
            plan::tests::short_queries plan::tests::combined_filters stream::records::tests::combined_filters \
            stream::records::tests::missing_fields plan::tests::sum_value_is_one_group stream::records::tests::sum_value_before_ranking \
            plan::tests::sum_columns_have_types stream::records::tests::sum_by_size stream::records::tests::sum_range_and_ties \
            plan::tests::columns_have_types plan::tests::count_value_is_one_group plan::tests::text_literals stream::records::tests::counts_before_limit \
            stream::records::tests::count_value_before_ranking stream::records::tests::selected_columns_only stream::records::tests::text_matches \
            plan::tests::streaks_need_all_attempts stream::tests::streaks_end_on_pass \
            plan::tests::leaders_consume_one_stream stream::tests::leaders_match_independent_rankings \
            stream::tests::ranks_and_filters stream::tests::bounds \
            stream::tests::longest_run_is_not_the_total stream::tests::peak_ties_and_limits \
            stream::tests::failure_rates stream::tests::close_rates \
            stream::tests::duration_filter_precedes_grouping stream::tests::signature_storage \
            protocol::tests::batch_bounds \
            store::tests::reads_follow_state_changes store::tests::deadline_lookup \
            store::tests::reply_statement_reuse \
            store::tests::replay_does_not_touch_other_jobs store::tests::submission_replay_and_expiry
    fi
    python3 scripts/notices.py | cmp - THIRD_PARTY_NOTICES.txt
    # Building the example together with mica also enables development features on the CLI.
    cargo build --locked --release --example control
    cargo build --locked --release --bin mica
    MICA_BIN="$PWD/target/release/mica"
    MICA_CONTROL="$PWD/target/release/examples/control"
    ;;
  prebuilt)
    case "$(uname -s)-$(uname -m)" in
      Darwin-arm64) host=macos-arm64;;
      Linux-x86_64) host=linux-x86_64;;
      *) echo 'No included binary for this host. Run source verification.' >&2; exit 2;;
    esac
    MICA_BIN="$PWD/bin/$host/mica"
    MICA_CONTROL="$PWD/bin/$host/control"
    python3 - "$host" <<'PY'
import hashlib, sys
from pathlib import Path
records = {line.split("  ",1)[1]: line.split("  ",1)[0]
           for line in Path("SHA256SUMS").read_text().splitlines()}
for binary in ["mica","control"]:
    path = Path("bin") / sys.argv[1] / binary
    if hashlib.sha256(path.read_bytes()).hexdigest() != records[str(path)]:
        sys.exit(f"Checksum mismatch for {path}")
PY
    ;;
esac
export MICA_BIN MICA_CONTROL
uname -sm
"$MICA_BIN" --version
"$MICA_BIN" check examples/triage.mica
if [ "$extended" = false ]; then
    python3 tests/readme.py Walkthrough.test_local_links_and_json Walkthrough.test_independent_reports Walkthrough.test_batch_submission \
        Walkthrough.test_selected_receipts Walkthrough.test_recorded_benchmark_and_script \
        Walkthrough.test_size_batch Walkthrough.test_adjustment Walkthrough.test_script_tasks Walkthrough.test_recorded_omissions Walkthrough.test_recorded_equality Walkthrough.test_recorded_many Walkthrough.test_recorded_once Walkthrough.test_recorded_columns Walkthrough.test_recorded_streaks Walkthrough.test_reply_steps Walkthrough.test_recorded_reuse Walkthrough.test_recorded_resume \
        Walkthrough.test_recorded_pair Walkthrough.test_recorded_leaders Walkthrough.test_rare_failure Walkthrough.test_replay_and_diagram
    python3 tests/readme.py Walkthrough.test_script_contrasts
    python3 tests/readme.py Walkthrough.test_check_answer
    python3 tests/readme.py Walkthrough.test_answer_limits
    python3 tests/readme.py Walkthrough.test_verify_answer Walkthrough.test_attempts
    python3 tests/readme.py Walkthrough.test_combined_filters
    python3 tests/readme.py Walkthrough.test_short_plans
    python3 tests/readme.py Walkthrough.test_short_queries
    python3 tests/readme.py Walkthrough.test_embedded Walkthrough.test_same_call Walkthrough.test_decision Walkthrough.test_review
    python3 tests/readme.py Walkthrough.test_brief
    python3 tests/readme.py Walkthrough.test_questions
    python3 tests/readme.py Walkthrough.test_missing_fields
    python3 tests/readme.py Walkthrough.test_top_files
    python3 tests/readme.py Walkthrough.test_top_tools
    python3 tests/readme.py Walkthrough.test_top_tests
    python3 tests/readme.py Walkthrough.test_named_sum
    python3 tests/readme.py Walkthrough.test_handoff
    python3 tests/readme.py Walkthrough.test_select_rows
    python3 tests/readme.py Walkthrough.test_sum_cost
    python3 tests/readme.py Walkthrough.test_filter_cost
    python3 tests/readme.py Walkthrough.test_jq_rankings
    python3 tests/readme.py Walkthrough.test_jq_tasks Walkthrough.test_varied_answer
    python3 tests/readme.py Walkthrough.test_answer_pairs
    python3 tests/scheduling.py Scheduling.test_deadline_persistence_replay_and_conflict \
        Scheduling.test_expired_replies_are_not_accepted
    python3 tests/storage.py Storage.test_invalid_configuration_is_atomic \
        Storage.test_admin_operations_are_cli_only
    python3 tests/acceptance.py Acceptance.test_sync_and_no_failures Acceptance.test_retained_bytes \
        Acceptance.test_replay_mutation_cancel Acceptance.test_mcp_tools_and_invalid_source \
        Acceptance.test_junit_import Acceptance.test_peak_summary Acceptance.test_failure_rate \
        Acceptance.test_manifest_ownership Acceptance.test_manifest_all_or_nothing \
        Acceptance.test_run_stdout Acceptance.test_run_requires_local_result Acceptance.test_inline_script Acceptance.test_select Acceptance.test_top_only \
        Acceptance.test_argument_diagnostics Acceptance.test_sum_resume Acceptance.test_named_sum_resume Acceptance.test_named_count Acceptance.test_text_selection Acceptance.test_record_columns Acceptance.test_failure_streaks Acceptance.test_count_and_duration \
        Acceptance.test_duration_filter Acceptance.test_combined_filters Acceptance.test_short_queries \
        Acceptance.test_batch_shares_scans_not_decisions Acceptance.test_mcp_tool_contract Acceptance.test_mcp_batch \
        Acceptance.test_analysis_per_pass Acceptance.test_selected_receipts Acceptance.test_pending_detail_cursor Acceptance.test_pending_detail_bytes
    python3 examples/peak_batch.py
    echo 'Daily checks passed. Extended trials and benchmarks were not run.'
    exit 0
fi
python3 tests/readme.py
if [ -f tests/pilot_metrics.py ]; then python3 tests/pilot_metrics.py; fi
python3 tests/scheduling.py
python3 tests/storage.py
measure storage_trial storage
python3 tests/acceptance.py
measure contention contention
measure benchmark benchmark
if [ -n "$out" ]; then
    (set -C; python3 scripts/summarize.py "$out" "$MICA_BIN" > "$out/summary.json")
    cat "$out/summary.json"
fi
