"""Compare waiting for any failure with waiting for failures of at least 80 ms."""
from contextlib import closing
import hashlib
from itertools import combinations_with_replacement, product
import json
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile

from peak_batch import BIN, HERE, run_batch
from replay import MCP


def cases():
    outcomes = [("failed", 79), ("failed", 80), ("failed", 81), ("passed", 100)]
    pairs = combinations_with_replacement(outcomes, 2)
    for left, right in product(pairs, repeat=2):
        rows = [{"status": status, "signature": name, "duration_ms": ms}
                for name, pair in [("auth", left), ("cart", right)] for status, ms in pair]
        rows.append({"status": "skipped", "signature": "skip", "duration_ms": 100})
        yield rows


def reference(rows, minimum):
    groups = []
    for name in ("auth", "cart"):
        times = [r["duration_ms"] for r in rows if r["signature"] == name
                 and r["status"] == "failed" and r["duration_ms"] >= minimum]
        if times:
            groups.append({"signature": name, "count": len(times), "duration_ms": sum(times)})
    return sorted(groups, key=lambda g: (-g["count"], g["signature"]))


def measure(home, minimum):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    jobs, expected = [], {}
    for i, rows in enumerate(cases()):
        key = f"case-{i:02}"
        name = key + ".jsonl"
        (home / "inputs" / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
        jobs.append({"id": key, "input": name})
        expected[key] = reference(rows, minimum)
    if len(jobs) != 100:
        raise RuntimeError("expected exactly 100 cases")
    manifest = home / "jobs.json"
    manifest.write_text(json.dumps(jobs))
    script = HERE / "latency.mica" if minimum else HERE / "triage.mica"
    batch, stats = run_batch([*args, "batch", manifest, "--workers", "4", "--script", script])
    if (batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"]) != (100, 0, 100, 4):
        raise RuntimeError("unexpected batch result")
    with closing(MCP(args)) as client:
        retained, waiting = 0, 0
        for key, top in expected.items():
            saved = client.tool("show", id=key)
            s = saved["summary"]
            if (saved["state"] != ("waiting" if top else "done") or s["top"] != top or
                    s["rows"] != 5 or s["groups"] != len(top) or s.get("min_duration_ms") != (minimum or None) or
                    s["matched"] != sum(g["count"] for g in top)):
                raise RuntimeError(f"unexpected result for {key}")
            size = len(json.dumps(s, separators=(",", ":")).encode())
            retained += size
            if top:
                waiting += size
        status = client.tool("status")
        if (status["waiting"] != sum(bool(top) for top in expected.values()) or
                status["retained_summary_bytes"] != retained or status["waiting_summary_bytes"] != waiting):
            raise RuntimeError("unexpected counts or summary sizes")
    return {
        "script": script.name, "jobs_verified": len(expected), "input_scans": batch["input_scans"],
        "waiting": status["waiting"], "waiting_summary_bytes": status["waiting_summary_bytes"],
        "retained_summary_bytes": status["retained_summary_bytes"], **stats,
    }


if __name__ == "__main__":
    if sys.platform not in ("darwin", "linux"):
        raise SystemExit("Peak RSS measurement supports macOS and Linux.")
    report = {
        "version": sp.check_output([BIN, "--version"], text=True).split()[-1],
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "platform": sys.platform, "arch": platform.machine(), "driver": "examples/latency_cases.py",
        "scope": "Two separate 100-job CLI batches, four scan workers each. RSS excludes Python and later MCP reads. No external calls.",
    }
    for label, ms in [("all_failures", 0), ("at_least_80_ms", 80)]:
        with tempfile.TemporaryDirectory() as tmp:
            report[label] = measure(Path(tmp), ms)
    print(json.dumps(report, indent=2))
