"""Check 100 logical jobs against a one-pass maximum on two tiny CI reports."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess as sp
import sys
import tempfile

from replay import MCP

HERE = Path(__file__).resolve().parent
BIN = Path(os.environ.get("MICA_BIN", HERE.parent / "target/release/mica")).resolve()


def measure(home):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    expected = {}
    for name in ("steady.jsonl", "burst.jsonl"):
        shutil.copyfile(HERE / name, home / "inputs" / name)
        with (HERE / name).open() as src:
            failed = (row for row in map(json.loads, src) if row["status"] == "failed")
            expected[name] = min(failed, key=lambda r: (-r["duration_ms"], r["signature"]))

    names = list(expected)
    jobs = [{"id": f"peak-{i:02}", "input": names[i % 2]} for i in range(100)]
    manifest = home / "jobs.json"
    manifest.write_text(json.dumps(jobs))
    cmd = [*args, "batch", manifest, "--workers", "4", "--script", HERE / "peak.mica"]
    # Measure this process alone. The client reads the committed summaries later.
    with tempfile.TemporaryFile() as output, sp.Popen(cmd, stdout=output) as proc:
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        if proc.returncode:
            raise RuntimeError(f"batch returned {proc.returncode}")
        output.seek(0)
        batch = json.load(output)
    if (batch["created"], batch["errors"], batch["worker_limit"]) != (100, 0, 4):
        raise RuntimeError("unexpected batch result")
    rss = usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
    if not 0 < rss < 256:
        raise RuntimeError(f"unexpected peak RSS {rss} MiB")

    results = {}
    client = MCP(args)
    try:
        state = client.tool("status")
        if (state["done"], state["waiting"]) != (100, 0):
            raise RuntimeError("unexpected job state")
        for job in jobs:
            name = job["input"]
            saved = client.tool("show", id=job["id"])
            summary = saved["summary"]
            best, = summary["top"]
            ref = expected[name]
            if (saved["input"], best["signature"], best["max_duration_ms"]) != (
                    name, ref["signature"], ref["duration_ms"]):
                raise RuntimeError(f"mismatch for {job['id']}")
            results[name] = {"first": best, "summary_bytes": len(
                json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode())}
    finally:
        client.close()
    return {
        "version": state["version"], "platform": sys.platform, "arch": platform.machine(),
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "scope": "One CLI batch, two synthetic inputs reused 50 times each. Excludes Python and subsequent MCP reads.",
        "jobs_verified": len(jobs), "scan_slots": batch["worker_limit"],
        "batch_peak_rss_mib": round(rss, 3), "fixtures": results,
    }


if __name__ == "__main__":
    if sys.platform not in ("darwin", "linux"):
        raise SystemExit("Peak RSS measurement supports macOS and Linux.")
    with tempfile.TemporaryDirectory() as root:
        print(json.dumps(measure(Path(root)), indent=2))
