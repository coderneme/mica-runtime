"""Does the last executed attempt still fail? Compare 100 ordered synthetic reports."""
import argparse
import hashlib
from itertools import product, takewhile
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from independent import BIN, HERE, call, check, encode, run_batch
from leaders import reference
from replay_cost import session


def reports():
    # Every two-row history for each test, plus failure / pass / failure.
    histories = list(product(("passed", "failed", "skipped"), repeat=2))
    histories.append(("failed", "passed", "failed"))
    for pair in product(histories, repeat=2):
        yield [dict(signature=name, status=states[i], duration_ms=10 + i)
               for i in range(3) for name, states in zip(("auth", "cart"), pair)
               if i < len(states)]


def last_failures(rows):
    # Independent client baseline. Overwrite the last outcome of each test.
    last = {r["signature"]: r["status"] for r in rows if r["status"] != "skipped"}
    return {name for name, status in last.items() if status == "failed"}


def streaks(rows, size):
    # Check counts and elapsed times backwards from the end of the full input.
    top = []
    for key in last_failures(rows):
        attempts = (r for r in reversed(rows) if r["signature"] == key and r["status"] != "skipped")
        tail = list(takewhile(lambda r: r["status"] == "failed", attempts))
        top.append(dict(signature=key, count=len(tail), duration_ms=sum(r["duration_ms"] for r in tail)))
    top.sort(key=lambda r: (-r["count"], r["signature"]))
    return dict(rows=len(rows), input_bytes=size, order="failure_streak", failed_only=False,
                matched=sum(g["count"] for g in top), groups=len(top), top=top[:5])


def resume(args, rows, key="signature"):
    replies = []
    for r in rows:
        if r["state"] == "waiting":
            names = ", ".join(g[key] for g in r["summary"]["top"])
            replies.append(call("resolve", id=r["id"], request=r["request"],
                                answer=f'Check {names} in {r["input"]}'))

    distinct = len({r["arguments"]["answer"] for r in replies})
    check(distinct == len(replies), "expected a different reply for every waiting job")

    def receipt(req, committed):
        return dict(id=req["arguments"]["id"], state="done", committed=committed)

    _, saved, _ = session(args, replies[:37])
    check(saved == [receipt(r, True) for r in replies[:37]], "first replies")
    _, (pending, *results), _ = session(args, [call("pending"), *reversed(replies)])
    check(pending["items"] == [dict(id=r["arguments"]["id"], request=r["arguments"]["request"])
                               for r in replies[37:]], "remaining IDs")
    expected = [receipt(r, i >= 37) for i, r in enumerate(replies)]
    check(results == expected[::-1], "replayed replies")
    _, final, _ = session(args, [call("show", id=r["id"]) for r in rows])
    answers = {r["arguments"]["id"]: r["arguments"]["answer"] for r in replies}
    check(final == [dict(r, state="done", answer=answers.get(r["id"])) for r in rows], "readback")
    return dict(preserved=len(saved), replayed=len(results), distinct_replies=distinct,
                verified=len(final), new_commits=sum(r["committed"] for r in results),
                duplicate_commits=sum(r["committed"] for r in results[-len(saved):]))


def measure(home, binary, current, cases):
    inputs = home / "inputs"
    inputs.mkdir()
    jobs, summaries = [], []
    for i, rows in enumerate(cases):
        raw = b"".join(encode(r) + b"\n" for r in rows)
        job = dict(id=f"run-{i:02}", input=f"report-{i:02}.jsonl")
        jobs.append(job)
        (inputs / job["input"]).write_bytes(raw)
        summaries.append(streaks(rows, len(raw)) if current else reference(raw, "count", 5))

    manifest = home / "jobs.json"
    manifest.write_bytes(encode(jobs))
    command = [binary, "--home", home, "batch", manifest, "--workers", "4"]
    if current:
        command.extend(["--script", HERE / "streaks.mica"])
    batch, stats = run_batch(command)
    check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
          == (100, 0, 100, 4), "batch counters")
    manifest.unlink()
    for j in jobs:
        (inputs / j["input"]).unlink()

    # Always reopen with the new binary, including the optional previous-version store.
    args = [BIN, "--home", home]
    _, rows, read = session(args, [call("show", id=j["id"]) for j in jobs])
    matches = waits = unnecessary = missed = waiting_bytes = 0
    for source, job, ticket, want, row in zip(cases, jobs, batch["items"], summaries, rows, strict=True):
        state = "waiting" if want["matched"] else "done"
        check(ticket == dict(id=job["id"], request=row["request"], state=state, created=True), "receipt")
        check(row == dict(**job, request=row["request"], state=state, summary=want, answer=None,
                          expires_at_ms=None), "summary")
        actual = {g["signature"] for g in row["summary"]["top"]}
        failed = last_failures(source)
        matches += actual == failed
        waits += state == "waiting"
        unnecessary += state == "waiting" and not failed
        missed += state == "done" and bool(failed)
        if state == "waiting":
            waiting_bytes += len(encode(row["summary"]))
    check(not current or matches == len(cases), "last failure set")
    result = dict(exact_sets=matches, waiting=waits, waits_without_current_failures=unnecessary,
                  missed_waits=missed, waiting_summary_bytes=waiting_bytes,
                  retained_summary_bytes=sum(len(encode(r)) for r in summaries),
                  records_sha256=hashlib.sha256(encode(rows)).hexdigest(),
                  batch=stats, read=read)
    if current:
        result["restart"] = resume(args, rows)
    return result


def compare(baseline):
    cases = list(reports())
    check(len(set(map(encode, cases))) == 100, "expected 100 distinct reports")
    methods = [("default", BIN), ("streaks", BIN)]
    if baseline:
        methods.insert(0, ("previous_default", baseline))
    results = {}
    for mode, binary in methods:
        with tempfile.TemporaryDirectory() as folder:
            result = measure(Path(folder), binary, mode == "streaks", cases)
        result["version"] = sp.check_output([binary, "--version"], text=True).split()[-1]
        result["binary_sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
        results[mode] = result
    if baseline:
        check(results["previous_default"]["records_sha256"] == results["default"]["records_sha256"],
              "previous default records changed")
    return dict(driver="examples/streaks.py", platform=[platform.system(), platform.machine()],
                reports=len(cases), rows=sum(map(len, cases)),
                client_waits=sum(bool(last_failures(rows)) for rows in cases),
                scope="Ordered synthetic attempts. Each method runs separately. Two names fit in the "
                      "top five. Waits are local states, no model calls. Fresh processes include startup.",
                methods=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="previous binary for default compatibility")
    options = parser.parse_args()
    print(json.dumps(compare(options.baseline.resolve() if options.baseline else None), indent=2))
