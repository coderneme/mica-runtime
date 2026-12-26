"""Compare 100 distinct synthetic reports and verify each reply after a clean restart."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from peak_batch import BIN, HERE, run_batch
from replay_cost import session

CONTROL = Path(os.environ.get("MICA_CONTROL", HERE.parent / "target/release/examples/control")).resolve()


def check(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def fixtures():
    base = [json.loads(line) for name in ("ci.jsonl", "rare-failure.jsonl")
            for line in (HERE / name).read_text().splitlines()]
    names = sorted({r["signature"] for r in base if r["status"] == "failed"})
    jobs, files, summaries = [], {}, {}
    for i in range(100):
        # Manifest position, filename and job ID have different orderings.
        key, path = f"job-{i * 37 % 100:02}", f"run-{(i * 17 + 13) % 100:02}.jsonl"
        extra = dict(status="failed", signature=names[i % len(names)], duration_ms=100 + i)
        rows = base + [extra] * (4 + i % 3)
        files[path] = b"".join(encode(row) + b"\n" for row in rows)
        jobs.append(dict(id=key, input=path))

        failures = [r for r in rows if r["status"] == "failed"]
        counts = Counter(r["signature"] for r in failures)
        top = sorted(counts, key=lambda k: (-counts[k], k))[:5]
        summaries[key] = {
            "rows": len(rows), "input_bytes": len(files[path]), "order": "count",
            "failed_only": True, "matched": len(failures), "groups": len(counts),
            "top": [dict(signature=k, count=counts[k],
                         duration_ms=sum(r["duration_ms"] for r in failures if r["signature"] == k))
                    for k in top],
        }
    check(len(set(files.values())) == len(summaries) == 100, "fixtures must be distinct")
    return jobs, files, summaries


def call(name, **args):
    return {"name": "mica_" + name, "arguments": args}


def describe_failure(lead):
    return "{signature} failed {count} times, {duration_ms} ms total".format(**lead)


def verify(args, jobs, summaries, batch, timings, describe=describe_failure):
    # Use the actual saved summaries to produce simple deterministic replies.
    reads = [call("show", id=j["id"]) for j in jobs]
    version, initial, timings["read"] = session(args, reads)
    replies, answers = [], {}
    for job, ticket, row in zip(jobs, batch["items"], initial, strict=True):
        key, request = job["id"], ticket["request"]
        check(ticket == dict(id=key, request=request, state="waiting", created=True), key)
        check(row == dict(**job, request=request, state="waiting", answer=None,
                          expires_at_ms=None, summary=summaries[key]), key)
        lead = row["summary"]["top"][0]
        answers[key] = describe(lead)
        replies.append(call("resolve", id=key, request=request, answer=answers[key]))
    check(len(set(answers.values())) == 100, "answers must all differ")

    _, first, timings["commit_37"] = session(args, replies[:37])
    saved = {j["id"] for j in jobs[:37]}
    check(first == [dict(id=j["id"], state="done", committed=True) for j in jobs[:37]],
          "first 37 commits")
    # A new process checks the exact remaining IDs, then replays in reverse order.
    calls = [call("status"), call("pending"), *reversed(replies)]
    _, (before, pending, *results), timings["replay_100"] = session(args, calls)
    waiting = [{"id": t["id"], "request": t["request"]} for t in batch["items"][37:]]
    check((before["done"], before["waiting"]) == (37, 63), "restart totals")
    check(pending["items"] == sorted(waiting, key=lambda t: t["id"]), "restart tickets")
    for job, result in zip(reversed(jobs), results, strict=True):
        key = job["id"]
        check(result == dict(id=key, state="done", committed=key not in saved), key)

    _, (after, *final), timings["verify_100"] = session(args, [call("status"), *reads])
    check((after["done"], after["waiting"]) == (100, 0), "completion totals")
    for prior, row in zip(initial, final, strict=True):
        check(row == dict(prior, state="done", answer=answers[prior["id"]]), prior["id"])
    summary_bytes = sum(len(encode(s)) for s in summaries.values())
    answer_bytes = sum(len(a.encode()) for a in answers.values())
    check((after["retained_summary_bytes"], after["retained_answer_bytes"]) ==
          (summary_bytes, answer_bytes), "retained bytes")
    fresh = {r["id"] for r in results if r["committed"]}
    return dict(version=version, verified=len(final), distinct_answers=len(set(answers.values())),
                preserved=before["done"], new_commits=len(fresh), duplicate_commits=len(saved & fresh),
                summary_bytes=summary_bytes, answer_bytes=answer_bytes,
                receipts_sha256=hashlib.sha256(encode(batch["items"])).hexdigest())


def run(home, mode, jobs, files, summaries):
    args = [BIN, "--home", home]
    workers = {"one": 1, "four": 4}.get(mode)
    if workers:
        sp.check_output([*args, "init"])
    else:
        (home / "inputs").mkdir()
    for name, data in files.items():
        (home / "inputs" / name).write_bytes(data)
    manifest = home / "manifest.json"
    manifest.write_bytes(encode(jobs))
    cmd = [*args, "batch", manifest, "--workers", str(workers)] if workers else [CONTROL, mode, home]
    result, stats = run_batch(cmd)
    stats["peak_rss_mib"] = stats.pop("batch_peak_rss_mib")
    timings = {"batch": stats}
    if not workers:
        reference = [{k: summaries[j["id"]][k] for k in ("matched", "top")} for j in jobs]
        check(result == reference, f"incorrect {mode} output")
        return timings, None
    check((result["created"], result["errors"], result["input_scans"],
           result["worker_limit"], result["scan_workers"]) == (100, 0, 100, workers, workers),
          "batch counters")
    check(len({t["request"] for t in result["items"]}) == 100, "request IDs")
    outcome = verify(args, jobs, summaries, result, timings)
    return timings, outcome


def measure():
    jobs, files, summaries = fixtures()
    modes = ["stream", "retain", "one", "four"]
    metrics = {m: {} for m in modes}
    verified = None
    for i in range(4):
        # Rotate the order so each mode runs once in each position.
        for mode in modes[i:] + modes[:i]:
            with tempfile.TemporaryDirectory() as directory:
                timings, result = run(Path(directory), mode, jobs, files, summaries)
            if result:
                check(verified is None or result == verified, "results changed between batches")
                verified = result
            for stage, values in timings.items():
                samples = metrics[mode].setdefault(stage, {})
                for field, value in values.items():
                    samples.setdefault(field, []).append(value)
    peak = max(max(stage["peak_rss_mib"]) for mode in ("one", "four")
               for stage in metrics[mode].values())
    return {
        "driver": "examples/independent.py", "platform": platform.system() + " " + platform.machine(),
        "sha256": {b.name: hashlib.sha256(b.read_bytes()).hexdigest() for b in (BIN, CONTROL)},
        "order": modes, "rounds": 4, "rotation": "Rotate left one place after each round.",
        "scope": "One process per stage, including startup and exit. MCP uses prepared stdio through EOF. Excludes setup, Python and model time. No model calls.",
        "inputs": len(files), "rows": sum(s["rows"] for s in summaries.values()),
        "input_bytes": sum(map(len, files.values())), "checks_per_mica_batch": verified,
        "max_mica_process_rss_mib": peak, "samples": metrics,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
