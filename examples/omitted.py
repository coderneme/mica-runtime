"""Does an absent top-K entry really mean zero? Compare four scripts on identical rows."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from independent import BIN, HERE, call, check, encode, run_batch, session
from streaks import resume

TOP = (HERE / "skipped.mica").read_text()
SCRIPTS = {
    "top5": TOP,
    "top20": TOP.replace(".signature, 5)", ".signature, 20)"),
    "by_name": '''rows = jsonl.read(run)
test = jsonl.equals(rows, .signature, "publish")
states = jsonl.count_by(test, .status, 3)
return report(run, states)
''',
    "exact": (HERE / "publish.mica").read_text(),
}


def cases():
    # Distinct other names, attempts per skipped test, then target history.
    histories = [(), ("passed",), ("failed",), ("skipped",), ("passed", "failed", "skipped")]
    for n in (0, 1, 3, 4, 5, 6, 10, 19, 20, 21):
        for repeat in (1, 2):
            for history in histories:
                events = [dict(signature=f"base-{n:02}-{repeat}", status="passed")]
                for i in range(n):
                    events.extend([dict(signature=f"case-{i:02}", status="skipped")] * repeat)
                for status in history:
                    times = repeat if status == "skipped" else 1
                    events.extend([dict(signature="publish", status=status)] * times)
                yield events


def reference(events, size, mode):
    field, value, group = ("signature", "publish", "status") if mode == "by_name" else (
        "status", "skipped", "signature")
    counts = Counter(r[group] for r in events if r[field] == value)
    if mode == "exact":
        counts = Counter({"publish": counts["publish"]}) if counts["publish"] else Counter()
    limit = {"top5": 5, "top20": 20, "by_name": 3, "exact": 1}[mode]
    names = sorted(counts, key=lambda name: (-counts[name], name))
    summary = dict(rows=len(events), input_bytes=size, count_by=group,
                   equals=dict(field=field, value=value), matched=sum(counts.values()), groups=len(names),
                   top=[dict(key=k, count=counts[k]) for k in names[:limit]])
    if mode == "exact":
        summary["only_key"] = "publish"
    hidden = names[limit:]
    return summary, (len(hidden), sum(counts[k] for k in hidden))


def measure(home, mode, source, reports, truth):
    inputs = home / "inputs"
    inputs.mkdir()
    jobs, expected = [], []
    for i, events in enumerate(reports):
        job = dict(id=f"job-{i:02}", input=f"run-{i*37%100:02}.jsonl")
        data = b"".join(encode(r) + b"\n" for r in events)
        (inputs / job["input"]).write_bytes(data)
        jobs.append(job)
        expected.append(reference(events, len(data), mode))

    manifest = home / "jobs.json"
    manifest.write_bytes(encode(jobs))
    script = home / "review.mica"
    prefix, output = source.rstrip().rsplit("return report(run, ", 1)
    name = output.removesuffix(")")
    script.write_text(prefix + f"reply = await llm.analyze({name})\nreturn report(run, {name}, reply)\n")
    args = [BIN, "--home", home]
    batch, stats = run_batch([*args, "batch", manifest, "--workers", "4", "--script", script])
    check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
          == (100, 0, 100, 4), "batch")
    _, rows, _ = session(args, [call("show", id=j["id"]) for j in jobs])
    unknown = wrong = waiting = total = extra = waiting_bytes = 0
    target = "skipped" if mode == "by_name" else "publish"
    for job, (want, hidden), n, ticket, row in zip(jobs, expected, truth, batch["items"], rows, strict=True):
        state = "waiting" if want["matched"] else "done"
        check(ticket == dict(id=job["id"], request=row["request"], state=state, created=True), "ticket")
        check(row == dict(**job, request=ticket["request"], state=state, answer=None,
                          summary=want, expires_at_ms=None), "stored summary")
        s = row["summary"]
        shown = {g["key"]: g["count"] for g in s["top"]}
        groups = s["groups"] - len(shown)
        matches = s["matched"] - sum(shown.values())
        check((groups, matches) == hidden, "omitted totals")
        if target not in shown and groups:
            unknown += 1
        else:
            check(shown.get(target, 0) == n, "wrong definite answer")
        wrong += shown.get(target, 0) != n
        size = len(encode(s))
        total += size
        if groups:
            extra += len(encode(dict(s, omitted_groups=groups, omitted_matches=matches))) - size
        if state == "waiting":
            waiting += 1
            waiting_bytes += size
        if mode == "exact":
            check(s["matched"] == n and (state == "waiting") == bool(n), "exact wait")
    result = dict(unknown=unknown, wrong_if_zero=wrong, waiting=waiting, waiting_bytes=waiting_bytes,
                  summary_bytes=total, extra_bytes_if_stored=extra, batch=stats)
    if mode == "exact":
        result["restart"] = resume(args, rows, key="key")
    return result


def benchmark():
    reports = list(cases())
    check(len(set(map(encode, reports))) == len(reports) == 100, "distinct cases")
    truth = [sum(r["signature"] == "publish" and r["status"] == "skipped" for r in report)
             for report in reports]
    results = {}
    for mode, source in SCRIPTS.items():
        with tempfile.TemporaryDirectory() as tmp:
            results[mode] = measure(Path(tmp), mode, source, reports, truth)
    return dict(driver="examples/omitted.py", version=sp.check_output([BIN, "--version"], text=True).strip(),
                binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),
                platform=[platform.system(), platform.machine()], python=platform.python_version(),
                reports=len(reports), rows=sum(map(len, reports)), target_events=sum(truth),
                target_reports=sum(bool(n) for n in truth), results=results,
                scope="100 synthetic jobs per method. Each script waits on a nonzero match. "
                      "Compare with a direct Python count. Unknown means absent from a partial list. "
                      "Count compact summary bytes. Extra fields simulated only on partial lists. "
                      "One batch process per method with four slots, excluding MCP and verification. "
                      "Only the exact case replays local answers. No model calls.")


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
