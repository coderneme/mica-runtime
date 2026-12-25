"""Cross-check fresh reports and the executable used for this run. No network or customer data."""
import hashlib
import json
from pathlib import Path
import platform
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def summary(directory, executable):
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    reports = {}
    for name in ("storage", "contention", "benchmark"):
        raw = (directory / (name+".json")).read_bytes()
        report = json.loads(raw)
        require(report["binary_sha256"] == digest, "unexpected binary for " + name)
        require((report["platform"], report["arch"]) == (sys.platform, platform.machine()),
                "unexpected host for " + name)
        reports[name] = report
    storage, contention, benchmark = (reports[k] for k in ("storage", "contention", "benchmark"))
    require((storage["jobs"], storage["workers"], storage["final_verified_answers"]) == (100,4,100),
            "incomplete recovery trial")
    require((storage["preserved_answers"], storage["pending_after_restart"],
             storage["committed_on_replay"], storage["duplicate_commits"]) == (37,63,63,0),
            "inconsistent commit counts")
    require(storage["integrity_after_restart"] == storage["integrity_final"] == "ok" and
            storage["state_after_failed_write"] == "waiting", "recovery integrity failed")
    require(contention["clients"] == 8 and contention["validated_summaries"] == 100 and
            len(contention["client_runs"]) == 8 and
            sum(client["created"] for client in contention["client_runs"]) == 100 and
            all(1 <= client["workers_granted"] <= 4 for client in contention["client_runs"]),
            "client or scan count mismatch")
    require(benchmark["params"] == {"jobs":100, "rounds":3, "rows":4096} and
            len(benchmark["rounds"]) == 3 and benchmark["validated_summaries_per_mode"] == 300,
            "incomplete benchmark")
    rss = []
    for result in benchmark["rounds"]:
        row = result["mica"]
        require(row["version"] == storage["version"] == contention["status"]["version"], "version mismatch")
        require(row["scan_capacity"] == 4 and row["waiting"] == 100 and
                row["max_waiting_summary_bytes"] <= 8192 and not row["storage"]["input_over_budget"],
                "resource budget exceeded")
        require(0 < row["peak_rss_mib"] < 256, "RSS threshold failed")
        rss.append(row["peak_rss_mib"])
    require(storage["model_calls"] == benchmark["model_calls"] == 0, "unexpected model use")
    return {
        "platform": sys.platform, "arch": platform.machine(), "version": storage["version"],
        "binary_sha256": digest, "jobs": storage["jobs"], "scan_slots": storage["workers"],
        "recovered_answers": storage["final_verified_answers"], "duplicate_commits": storage["duplicate_commits"],
        "validated_concurrent_summaries": contention["validated_summaries"],
        "highest_single_process_rss_mib": max(rss), "median_single_process_rss_mib": sorted(rss)[1],
        "model_calls": 0, "scope": "Synthetic measurement checks only. See the verification log for tests and skips."
    }


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Expected a measurements directory and the exact executable")
    print(json.dumps(summary(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
