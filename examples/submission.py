"""Compare a CLI batch, individual MCP submits and MCP batches on identical input."""
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from independent import BIN, call, check, encode, fixtures
from peak_batch import run_batch
from replay_cost import session


def submit(home, mode, jobs, files, expected):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    for name, data in files.items():
        (home / "inputs" / name).write_bytes(data)
    batch = None
    if mode == "cli":
        manifest = home / "jobs.json"
        manifest.write_bytes(encode(jobs))
        batch, stats = run_batch([*args, "batch", manifest, "--workers", "1"])
        stats["peak_rss_mib"] = stats.pop("batch_peak_rss_mib")
    else:
        calls = [call("batch", jobs=jobs, workers=1)]
        if mode == "individual":
            calls = [call("submit", **job) for job in jobs]
        elif mode == "details":
            # All IDs are known in this empty home. Prepare input before timing
            # and verify every predicted cursor against the actual reply.
            ids = sorted(expected)
            for i in range(0, 100, 25):
                calls.append(call("pending", details=True, limit=25, after=ids[i - 1] if i else ""))
        _, replies, stats = session(args, calls, wire=True)
        stats["calls"] = len(calls)
        if mode == "individual":
            tickets = [{k: row[k] for k in ("id", "request", "created", "state")} for row in replies]
        else:
            batch = replies[0]

    if batch is not None:
        check((batch["input_scans"], batch["worker_limit"], batch["scan_workers"],
               batch["created"], batch["errors"]) == (100, 1, 1, 100, 0), mode)
        tickets = batch["items"]
    # Read back every job in a fresh session outside the measured process.
    _, rows, _ = session(args, [call("show", id=j["id"]) for j in jobs])
    check(len({ticket["request"] for ticket in tickets}) == 100, mode)
    for ticket, job, row in zip(tickets, jobs, rows, strict=True):
        key = job["id"]
        check(ticket == dict(id=key, state="waiting", request=row["request"], created=True), key)
        check(row == dict(**job, state="waiting", request=ticket["request"], answer=None,
                          expires_at_ms=None, summary=expected[key]), key)
    if mode == "individual":
        check(replies == [dict(r, created=True) for r in rows], "individual summaries")
    if mode == "details":
        ordered = sorted(rows, key=lambda r: r["id"])
        for i, page in zip(range(0, 100, 25), replies[1:], strict=True):
            end = i + 25
            cursor = ordered[end - 1]["id"] if end < len(ordered) else None
            check(page == dict(items=ordered[i:end], next_after=cursor), "page mismatch")
    canonical = json.dumps(tickets, sort_keys=True, separators=(",", ":")).encode()
    return stats, hashlib.sha256(canonical).hexdigest()


def measure():
    jobs, files, expected = fixtures()
    modes = ["cli", "individual", "batch", "details"]
    samples = {m: {} for m in modes}
    digest = None
    for i in range(4):
        for mode in modes[i:] + modes[:i]:
            with tempfile.TemporaryDirectory() as folder:
                values, receipts = submit(Path(folder), mode, jobs, files, expected)
            check(digest is None or digest == receipts, "receipts changed")
            digest = receipts
            for field, value in values.items():
                samples[mode].setdefault(field, []).append(value)
    return {
        "driver": "examples/submission.py", "platform": platform.system() + " " + platform.machine(),
        "version": sp.check_output([BIN, "--version"], text=True).split()[-1],
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "verified_per_run": len(jobs), "files": len(files), "receipts_sha256": digest,
        "workers": 1, "order": modes, "rounds": 4, "rotation": "Rotate left after each round.",
        "scope": "One CLI process or one prepared MCP stdio session, startup through EOF. MCP bytes include initialization. No tools/list, model calls, setup or subsequent verification.",
        "details": "One batch plus four pages of 25 waiting jobs, using known sorted IDs in a fresh home. Each cursor and every saved summary were verified.",
        "samples": samples,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
