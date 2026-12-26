"""Time three ordinary stdio sessions over the same 100 synthetic jobs."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess as sp
import sys
import tempfile
import time

from replay import frame, ROOT

BIN = Path(os.environ.get("MICA_BIN", ROOT / "target/release/mica")).resolve()


def session(args, calls, *, wire=False):
    """Measure one server from startup to EOF. No client work in the timed region."""
    with tempfile.TemporaryFile() as src, tempfile.TemporaryFile() as dst:
        src.write(frame("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "mica-replay-cost", "version": "1"},
        }, 0))
        src.write(frame("notifications/initialized", {}))
        for i, call in enumerate(calls, 1):
            src.write(frame("tools/call", call, i))
        src.seek(0)
        start = time.monotonic()
        with sp.Popen([*args, "serve"], stdin=src, stdout=dst) as p:
            _, status, usage = os.wait4(p.pid, 0)
            p.returncode = os.waitstatus_to_exitcode(status)
            if p.returncode:
                raise RuntimeError(f"serve returned {p.returncode}")
        elapsed = time.monotonic() - start
        if wire:
            wire_bytes = src.seek(0, os.SEEK_END) + dst.seek(0, os.SEEK_END)
        dst.seek(0)
        messages = [json.loads(line) for line in dst]
    if [m["id"] for m in messages] != list(range(len(calls) + 1)):
        raise RuntimeError("unexpected reply count or order")
    server = messages[0]["result"]["serverInfo"]
    results = [m["result"] for m in messages[1:]]
    if server["name"] != "mica" or any(r["isError"] for r in results):
        raise RuntimeError("MCP session failed")
    rss = usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
    if not 0 < rss < 256:
        raise RuntimeError(f"unexpected peak RSS {rss} MiB")
    stats = {
        "wall_ms": round(elapsed * 1000, 3),
        "cpu_ms": round((usage.ru_utime + usage.ru_stime) * 1000, 3),
        "peak_rss_mib": round(rss, 3),
    }
    if wire:
        stats["wire_bytes"] = wire_bytes
    return server["version"], [json.loads(r["content"][0]["text"]) for r in results], stats


def measure(home):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    shutil.copyfile(ROOT / "examples/ci.jsonl", home / "inputs/ci.jsonl")
    jobs = [{"id": f"ci-{i:03}", "input": "ci.jsonl"} for i in range(100)]
    path = home / "batch.json"
    path.write_text(json.dumps(jobs))
    batch = json.loads(sp.check_output([*args, "batch", path, "--workers", "4"]))
    if batch["created"] != 100 or batch["errors"] or batch["worker_limit"] != 4:
        raise RuntimeError("unexpected batch result")
    replies, reads = [], []
    for job, ticket in zip(jobs, batch["items"], strict=True):
        if ticket["id"] != job["id"] or ticket["state"] != "waiting":
            raise RuntimeError("unexpected receipt")
        fields = {"id": job["id"], "request": ticket["request"], "answer": "reply " + job["id"]}
        replies.append({"name": "mica_resolve", "arguments": fields})
        reads.append({"name": "mica_show", "arguments": {"id": job["id"]}})

    runs = {}
    for stage in ("commit", "replay"):
        version, results, runs[stage] = session(args, replies)
        expected = [{"id": j["id"], "state": "done", "committed": stage == "commit"} for j in jobs]
        if results != expected:
            raise RuntimeError(f"unexpected {stage} result")
    _, saved, runs["read"] = session(args, reads)
    for call, result in zip(replies, saved, strict=True):
        if result["state"] != "done" or any(result[k] != v for k, v in call["arguments"].items()):
            raise RuntimeError("unexpected saved answer")
    return {
        "version": version, "platform": sys.platform, "arch": platform.machine(),
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "jobs": 100, "committed": 100, "duplicate_commits": 0, "answers_verified": 100,
        "scope": "Each stage measures one new stdio server, including startup, handshake and exit.",
        "stages": runs,
    }


if __name__ == "__main__":
    if sys.platform not in ("darwin", "linux"):
        raise SystemExit("Peak RSS measurement supports macOS and Linux.")
    with tempfile.TemporaryDirectory() as root:
        print(json.dumps(measure(Path(root)), indent=2))
