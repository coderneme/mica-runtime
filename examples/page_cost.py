"""Compare complete pending pages over MCP stdio using 100 synthetic jobs."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import subprocess as sp
import sys
import tempfile

from recovery import recover
from replay import ROOT
from replay_cost import BIN, session


def prepare(home, binary, wide):
    args = [binary, "--home", home]
    sp.check_output([*args, "init"])
    report = home / "inputs/ci.jsonl"
    source = (ROOT / "examples/triage.mica").read_text()
    if wide:
        rows = [{"status": "failed", "signature": f'checkout "{i}" · 库存校验', "duration_ms": i}
                for i in range(20)]
        report.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        source = source.replace("ci.top(failed, 5)", "ci.by_max_time(failed, 20)")
    else:
        report.write_bytes((ROOT / "examples/ci.jsonl").read_bytes())
    script = home / "plan.mica"
    script.write_text(source)
    jobs = [{"id": f"ci-{i:03}", "input": report.name} for i in range(100)]
    manifest = home / "jobs.json"
    manifest.write_text(json.dumps(jobs))
    batch = json.loads(sp.check_output([*args, "batch", manifest, "--script", script, "--workers", "4"]))
    if batch["created"] != 100 or batch["errors"] or batch["input_scans"] != 1:
        raise RuntimeError("unexpected batch")
    report.unlink()
    items, _ = recover(args, False)
    if [v["id"] for v in items] != [j["id"] for j in jobs]:
        raise RuntimeError("unexpected waiting jobs")
    return items


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def measure(home, binaries, wide):
    items = prepare(home, binaries[0], wide)
    # Pack the individually recovered jobs independently of Mica's cursors.
    pages, calls, current = [], [], []
    for item in items:
        if size(current + [item]) > 24 * 1024:
            pages.append({"items": current, "next_after": current[-1]["id"]})
            current = []
        current.append(item)
    pages.append({"items": current, "next_after": None})
    for i in range(len(pages)):
        query = {"details": True}
        if i:
            query["after"] = pages[i - 1]["next_after"]
        calls.append({"name": "mica_pending", "arguments": query})

    runs = {}
    for i in range(4):
        order = binaries if i % 2 == 0 else reversed(binaries)
        for binary in order:
            version, results, stats = session([binary, "--home", home], calls)
            if results != pages:
                raise RuntimeError(f"page or cursor mismatch on {version}")
            runs.setdefault(version, []).append(stats)
    return {
        "jobs_verified": len(items), "summary_bytes": size(items[0]["summary"]),
        "page_lengths": [len(page["items"]) for page in pages],
        "versions": {v: {"rounds": data, "median": {
            k: round(median(s[k] for s in data), 4) for k in data[0]
        }} for v, data in runs.items()},
    }


if __name__ == "__main__":
    if sys.platform not in ("darwin", "linux"):
        raise SystemExit("Peak RSS measurement supports macOS and Linux.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="Optional local v0.7.0 build")
    options = parser.parse_args()
    binaries = [options.baseline.resolve(), BIN] if options.baseline else [BIN]
    builds = {sp.check_output([b, "--version"], text=True).split()[-1]:
              hashlib.sha256(b.read_bytes()).hexdigest() for b in binaries}
    if len(builds) != len(binaries):
        raise SystemExit("Use two distinct versions for a paired comparison.")
    report = {
        "platform": sys.platform, "arch": platform.machine(), "binary_sha256": builds,
        "driver": "examples/page_cost.py",
        "scope": "Each round covers one stdio server from startup through EOF, including handshake. Excludes setup, Python and result checks. Version order alternates.",
    }
    for shape in ["short", "long"]:
        with tempfile.TemporaryDirectory() as tmp:
            report[shape] = measure(Path(tmp), binaries, shape == "long")
    print(json.dumps(report, indent=2))
