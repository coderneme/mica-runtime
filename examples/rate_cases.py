"""All 100 pairs of outcome counts for two signatures with three rows each."""
from fractions import Fraction
from itertools import combinations_with_replacement, product
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile

from peak_batch import BIN, HERE, run_batch
from replay import MCP


def reference(rows):
    groups = []
    for signature in ("auth", "cart"):
        runs = [r for r in rows if r["signature"] == signature and r["status"] != "skipped"]
        failures = [r for r in runs if r["status"] == "failed"]
        if failures:
            groups.append({"signature": signature, "count": len(failures), "attempts": len(runs),
                           "duration_ms": sum(r["duration_ms"] for r in failures)})
    by_count = sorted(groups, key=lambda g: (-g["count"], g["signature"]))
    by_rate = sorted(groups, key=lambda g: (-Fraction(g["count"], g["attempts"]), g["signature"]))
    return by_rate, by_count != by_rate


def measure(home):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    outcomes = list(combinations_with_replacement(("passed", "failed", "skipped"), 3))
    jobs, expected = [], {}
    for i, pair in enumerate(product(outcomes, repeat=2)):
        key = f"case-{i:02}"
        rows = [{"status": status, "signature": name, "duration_ms": 10 + j}
                for name, states in zip(("auth", "cart"), pair)
                for j, status in enumerate(states)]
        name = key + ".jsonl"
        (home / "inputs" / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
        jobs.append({"id": key, "input": name})
        expected[key] = reference(rows)
    if len(jobs) != 100:
        raise RuntimeError("expected exactly 100 cases")
    manifest = home / "jobs.json"
    manifest.write_text(json.dumps(jobs))
    batch, stats = run_batch([*args, "batch", manifest, "--workers", "4",
                              "--script", HERE / "rate.mica"])
    if (batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"]) != (100, 0, 100, 4):
        raise RuntimeError("unexpected batch result")
    client = MCP(args)
    try:
        for key, (top, _) in expected.items():
            saved = client.tool("show", id=key)
            result = saved["summary"]
            if (saved["state"] != "done" or result["order"] != "failure_rate" or
                    result["top"] != top or result["rows"] != 6 or result["groups"] != len(top) or
                    result["matched"] != sum(g["count"] for g in top)):
                raise RuntimeError(f"unexpected result for {key}")
        version = client.tool("status")["version"]
    finally:
        client.close()
    return {
        "version": version, "platform": sys.platform, "arch": platform.machine(),
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "driver": "examples/rate_cases.py", "reference": "Python fractions.Fraction",
        "scope": "One CLI batch with four scan workers. Excludes Python and later MCP reads.",
        "jobs_verified": len(expected), "rows_per_job": 6, "input_scans": batch["input_scans"],
        "without_failures": sum(not top for top, _ in expected.values()),
        "different_order_from_failure_count": sum(changed for _, changed in expected.values()),
        **stats,
    }


if __name__ == "__main__":
    if sys.platform not in ("darwin", "linux"):
        raise SystemExit("Peak RSS measurement supports macOS and Linux.")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(measure(Path(tmp)), indent=2))
