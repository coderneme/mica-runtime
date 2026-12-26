"""Check 100 independent jobs using either two shared files or 100 separate copies."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile
import time

from replay import MCP

HERE = Path(__file__).resolve().parent
BIN = Path(os.environ.get("MICA_BIN", HERE.parent / "target/release/mica")).resolve()


def run_batch(cmd):
    # Measure this process alone. The client reads the committed summaries later.
    with tempfile.TemporaryFile() as output:
        start = time.monotonic()
        with sp.Popen(cmd, stdout=output) as proc:
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            if proc.returncode:
                raise RuntimeError(f"batch returned {proc.returncode}")
        elapsed = time.monotonic() - start
        output.seek(0)
        batch = json.load(output)
    rss = usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
    if not 0 < rss < 256:
        raise RuntimeError(f"unexpected peak RSS {rss} MiB")

    return batch, {
        "wall_ms": round(elapsed * 1000, 3),
        "cpu_ms": round((usage.ru_utime + usage.ru_stime) * 1000, 3),
        "batch_peak_rss_mib": round(rss, 3),
    }


def measure(home, files, copies):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    expected, data = {}, {}
    for name in ("steady.jsonl", "burst.jsonl"):
        data[name] = (HERE / name).read_bytes() * copies
        with (HERE / name).open() as src:
            failed = (row for row in map(json.loads, src) if row["status"] == "failed")
            expected[name] = min(failed, key=lambda r: (-r["duration_ms"], r["signature"]))

    names = list(expected)
    inputs = {}
    for i in range(files):
        source = names[i % 2]
        name = f"{i:02}-{source}"
        (home / "inputs" / name).write_bytes(data[source])
        inputs[name] = source
    paths = list(inputs)
    jobs = [{"id": f"peak-{i:02}", "input": paths[i % files]} for i in range(100)]
    manifest = home / "jobs.json"
    manifest.write_text(json.dumps(jobs))
    cmd = [*args, "batch", manifest, "--workers", "4", "--script", HERE / "peak.mica"]
    batch, stats = run_batch(cmd)
    if (batch["created"], batch["errors"], batch["worker_limit"]) != (100, 0, 4):
        raise RuntimeError("unexpected batch result")
    if ([item["id"] for item in batch["items"]] != [job["id"] for job in jobs] or
            len({item["request"] for item in batch["items"]}) != len(jobs)):
        raise RuntimeError("invalid receipt order or repeated request")

    results = {}
    client = MCP(args)
    try:
        state = client.tool("status")
        if (state["done"], state["waiting"]) != (100, 0):
            raise RuntimeError("unexpected job state")
        if "input_scans" in batch and (
                batch["input_scans"], batch["scan_workers"]) != (files, min(files, 4)):
            raise RuntimeError("unexpected scan count")
        for job in jobs:
            name = job["input"]
            saved = client.tool("show", id=job["id"])
            summary = saved["summary"]
            best, = summary["top"]
            ref = expected[inputs[name]]
            if (saved["input"], best["signature"], best["max_duration_ms"], summary["rows"]) != (
                    name, ref["signature"], ref["duration_ms"], 3 * copies):
                raise RuntimeError(f"mismatch for {job['id']}")
            results[inputs[name]] = {"first": best, "summary_bytes": len(
                json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode())}
    finally:
        client.close()
    return {
        "version": state["version"], "platform": sys.platform, "arch": platform.machine(),
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "scope": "One CLI batch. Excludes Python and subsequent MCP reads.",
        "files": files, "rows_per_file": 3 * copies, "bytes_per_file": len(data[names[0]]),
        "jobs_verified": len(jobs), "scan_slots": batch["worker_limit"],
        "scan_workers": batch.get("scan_workers"), "input_scans": batch.get("input_scans"),
        **stats, "fixtures": results,
    }


if __name__ == "__main__":
    if sys.platform not in ("darwin", "linux"):
        raise SystemExit("Peak RSS measurement supports macOS and Linux.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, choices=(2, 100), default=2)
    parser.add_argument("--copies", type=int, choices=(1, 256), default=1)
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        print(json.dumps(measure(Path(root), opts.files, opts.copies), indent=2))
