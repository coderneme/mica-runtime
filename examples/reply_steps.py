"""Time selection, new commits and identical replies on copies of one closed store."""
import argparse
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

from independent import BIN, call, check, encode, fixtures
from leaders import LEADERS, reference
from replay import MCP
from replay_cost import session
from resume import answer
from selection import waiting


def seed(binary, home):
    jobs, files, _ = fixtures()
    args = [binary, "--home", home]
    sp.check_output([*args, "init"])
    for name, raw in files.items():
        (home / "inputs" / name).write_bytes(raw)
    _, [batch], _ = session(args, [call("batch", jobs=jobs, script=LEADERS, workers=4)])
    check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
          == (100, 0, 100, 4), "batch")
    expected, replies = [], []
    for job, ticket in zip(jobs, batch["items"], strict=True):
        check(ticket["id"] == job["id"] and ticket["state"] == "waiting", "receipt")
        summary = reference(files[job["input"]], "count_and_duration", 2)
        reply = dict(id=job["id"], request=ticket["request"], answer=answer(summary))
        replies.append(reply)
        expected.append(dict(**job, request=ticket["request"], summary=summary,
                             answer=reply["answer"], state="done", expires_at_ms=None))
    check(len({r["answer"] for r in replies}) == 100, "distinct answers")
    _, saved, _ = session(args, [call("resolve", **r) for r in replies[:37]])
    check(saved == receipts(replies[:37], True), "initial 37")
    # No process has the database open. Copy only a complete, closed main file.
    db = home / "jobs.sqlite"
    check(list(home.glob("jobs.sqlite*")) == [db], "expected a standalone database")
    return db, batch["items"], replies, expected


def receipts(replies, committed):
    return [dict(id=r["id"], state="done", committed=committed) for r in replies]


def measure(binary, reader, home, db, tickets, replies, expected):
    shutil.copyfile(db, home / "jobs.sqlite")
    remaining = sorted(replies[37:], key=lambda r: r["id"])
    pending = sorted((dict(r, state="waiting", answer=None) for r in expected[37:]),
                     key=lambda r: r["id"])
    # Time the same synchronous client on one initialized server. Keep model
    # work and assertions outside the three intervals.
    client = MCP([binary, "--home", home])
    try:
        start = time.monotonic_ns()
        rows = list(waiting(client.tool, tickets))
        ready = time.monotonic_ns()
        check(rows == pending, "waiting jobs")
        begin = time.monotonic_ns()
        saved = [client.tool("resolve", **r) for r in remaining]
        done = time.monotonic_ns()
        check(saved == receipts(remaining, True), "new commits")
        again = time.monotonic_ns()
        repeated = [client.tool("resolve", **r) for r in replies]
        end = time.monotonic_ns()
        check(repeated == receipts(replies, False), "duplicate commits")
    finally:
        # Normal EOF, collecting usage for this server process alone.
        proc = client.p
        proc.stdin.close()
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        proc.stdout.close()
        check(proc.returncode == 0, "server exit")

    _, rows, _ = session([reader, "--home", home], [call("show", id=j["id"]) for j in expected])
    check(rows == expected, "saved jobs after restart")
    rss = usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
    check(0 < rss < 256, "unexpected server RSS")
    return dict(select_ms=round((ready - start) / 1e6, 3),
                commit_ms=round((done - begin) / 1e6, 3),
                replay_ms=round((end - again) / 1e6, 3),
                server_cpu_ms=round((usage.ru_utime + usage.ru_stime) * 1000, 3),
                peak_rss_mib=round(rss, 3),
                tool_bytes=client.request_bytes + client.response_bytes)


def benchmark(binaries):
    versions = [sp.check_output([b, "--version"], text=True).split()[-1] for b in binaries]
    check(len(set(versions)) == len(binaries), "use distinct versions")
    samples = {v: [] for v in versions}
    with tempfile.TemporaryDirectory() as base:
        data = seed(binaries[0], Path(base))
        order = list(zip(versions, binaries, reversed(binaries)))
        for _ in range(8):
            for version, binary, reader in order:
                with tempfile.TemporaryDirectory() as tmp:
                    samples[version].append(measure(binary, reader, Path(tmp), *data))
            order.reverse()
    sizes = {r["tool_bytes"] for group in samples.values() for r in group}
    check(len(sizes) == 1, "tool traffic changed")
    return dict(driver="examples/reply_steps.py", platform=[platform.system(), platform.machine()],
                binary_sha256={v: hashlib.sha256(b.read_bytes()).hexdigest()
                               for v, b in zip(versions, binaries)},
                first_order=versions, jobs=100, preserved=37, new_commits=63, replayed=100,
                duplicate_commits=0, verified=100,
                receipts_sha256=hashlib.sha256(encode(data[1])).hexdigest(),
                scope="Eight rounds, reversing version order each round. One closed database "
                      "copied per session without original inputs. Wall times include client and "
                      "stdio after initialization. CPU and peak RSS cover the server from startup "
                      "through EOF. Final readback uses the other build when provided.",
                samples=samples)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="local binary to compare with this build")
    args = parser.parse_args()
    builds = [args.baseline.resolve(), BIN] if args.baseline else [BIN]
    print(json.dumps(benchmark(builds), indent=2))
