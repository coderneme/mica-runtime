"""Reuse a pure calculation for one pass. Keep each reply tied to its own receipt."""
from contextlib import closing
from functools import lru_cache
import hashlib
from itertools import islice
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile
import time

from equality import REVIEW, prepare
from independent import BIN, HERE, call, check, encode, run_batch, session
from replay import MCP
from selection import waiting
from streaks import reports


def describe(summary):
    top = summary["top"]
    text = "Check " + ", ".join(g["key"] for g in top)
    if len(top) < summary["groups"]:
        text += f' (showing {len(top)} of {summary["groups"]} groups'
        if "count_by" in summary:
            visible = sum(g["count"] for g in top)
            text += f' and {visible} of {summary["matched"]} matches'
        text += ")"
    return text


def direct(row):
    return f'{describe(row["summary"])} in {row["input"]}'


def reviews(rows, analyze):
    """Use a pure bytes-to-text function for one pass over a single batch."""
    once = lru_cache(maxsize=100)(analyze)
    for row in rows:
        text = once(encode(row["summary"]))
        yield row, f'{text} in {row["input"]}'


def replies(rows, mode):
    """Count the bytes consumed by a deterministic local function on cache misses."""
    if mode == "direct":
        return [direct(r) for r in rows], []
    sizes = []

    def compute(payload):
        sizes.append(len(payload))
        data = json.loads(payload)
        return direct(data) if mode == "full" else describe(data)

    if mode == "each":
        texts = [f'{compute(encode(r["summary"]))} in {r["input"]}' for r in rows]
    elif mode == "full":
        once = lru_cache(maxsize=100)(compute)
        texts = [once(encode(dict(input=r["input"], summary=r["summary"]))) for r in rows]
    elif mode == "shared":
        texts = [text for _, text in reviews(rows, compute)]
    else:
        raise ValueError(mode)
    return texts, sizes


def compare(rows):
    expected = [direct(r) for r in rows]
    # Counterexample in memory only. A filename belongs to the individual job.
    first = {}
    wrong = sum(first.setdefault(encode(r["summary"]), text) != text
                for r, text in zip(rows, expected, strict=True))
    stats = {}
    modes = ["direct", "each", "full", "shared"]
    for offset in range(len(modes)):
        for mode in modes[offset:] + modes[:offset]:
            start = time.perf_counter_ns()
            answers, sizes = replies(rows, mode)
            elapsed = time.perf_counter_ns() - start
            check(answers == expected, "incorrect file or analysis")
            entry = stats.setdefault(mode, dict(payload_calls=len(sizes), payload_bytes=sum(sizes), client_us=[]))
            check((len(sizes), sum(sizes)) == (entry["payload_calls"], entry["payload_bytes"]), "counts changed")
            entry["client_us"].append(round(elapsed / 1000, 3))
            if mode == "shared":
                shared = answers
    return shared, dict(jobs=len(rows), wrong_if_sharing_final_text=wrong, methods=stats)


def exercise(home, limits):
    blobs = [b"".join(encode(r) + b"\n" for r in rows) for rows in reports()]
    jobs, manifest, _, summaries, _ = prepare(home, blobs)
    script = home / "review.mica"
    script.write_text(REVIEW)
    args = [BIN, "--home", home]
    # This particular report can also be produced locally, without a job store.
    raw = sp.check_output([*args, "run", HERE / "skipped.mica", "--manifest", manifest])
    local = json.loads(raw)
    items = [dict(**j, summary=s) for j, s in zip(jobs, summaries, strict=True)]
    check(local == dict(input_scans=100, items=items), "manifest results")
    check(not (home / "jobs.sqlite").exists(), "unexpected database")
    texts_by_id = {r["id"]: direct(r) for r in local["items"] if r["summary"]["matched"]}

    batch, _ = run_batch([*args, "batch", manifest, "--script", script, "--workers", "4"])
    check((batch["created"], batch["errors"], batch["scan_workers"], batch["input_scans"])
          == (100, 0, 4, 100), "batch")
    tickets = batch["items"]
    expected = []
    for j, t, s in zip(jobs, tickets, summaries, strict=True):
        state = "waiting" if s["matched"] else "done"
        check(t == dict(id=j["id"], state=state, request=t["request"], created=True), "receipt")
        expected.append(dict(**j, state=state, request=t["request"], summary=s,
                             expires_at_ms=None, answer=None))
    todo = [r for r in expected if r["state"] == "waiting"]
    check(len(todo) == sum(limits) == 75, "review count")
    phases, replay = [], []
    for limit in limits:
        with closing(MCP(args)) as client:
            rows = list(islice(waiting(client.tool, tickets), limit))
            check(rows == todo[:limit], "pending rows")
            texts, stats = compare(rows)
            for r, text in zip(rows, texts, strict=True):
                fields = dict(id=r["id"], request=r["request"], answer=text)
                result = client.tool("resolve", **fields)
                check(result == dict(id=r["id"], state="done", committed=True), "individual commit")
                replay.append(call("resolve", **fields))
            phases.append(stats)
            todo = todo[limit:]
    _, results, _ = session(args, list(reversed(replay)))
    check(results == [dict(id=req["arguments"]["id"], state="done", committed=False)
                      for req in reversed(replay)], "duplicate replay")
    _, final, _ = session(args, [call("show", id=j["id"]) for j in jobs])
    for r, row in zip(expected, final, strict=True):
        text = texts_by_id.get(r["id"])
        check(row == dict(r, state="done", answer=text), "final job")
    distinct = {r["answer"] for r in final if r["answer"] is not None}
    check(len(distinct) == len(replay) == 75, "wrong reply count")
    return dict(phases=phases, verified=len(final), distinct_replies=len(distinct),
                local_matches=len(texts_by_id), manifest_bytes=len(raw),
                duplicate_commits=sum(r["committed"] for r in results),
                final_sha256=hashlib.sha256(encode(final)).hexdigest())


def benchmark():
    results = {}
    for label, limits in [("once", [75]), ("restart", [37, 38])]:
        with tempfile.TemporaryDirectory() as folder:
            results[label] = exercise(Path(folder), limits)
    check(results["once"]["final_sha256"] == results["restart"]["final_sha256"], "different answers")
    return dict(driver="examples/reuse.py", version=sp.check_output([BIN, "--version"], text=True).strip(),
                binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),
                platform=[platform.system(), platform.machine()], python=platform.python_version(),
                scope="Synthetic skipped tests. Fresh MCP process and empty client cache per pass. "
                      "Count compact JSON bytes passed into compute on misses. The direct path "
                      "uses resident data. Four rotating in-memory timings "
                      "include serialization and formatting, excluding MCP and verification. "
                      "Only shared results are submitted, once per job. No model calls.",
                **results)


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
