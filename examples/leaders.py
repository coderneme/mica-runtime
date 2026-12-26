"""Can a saved summary answer both questions after the report is gone?"""
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from independent import BIN, CONTROL, HERE, call, check, encode, fixtures, run_batch, verify
from replay_cost import session

LEADERS = (HERE / "leaders.mica").read_text()
COUNT = (HERE / "triage.mica").read_text()
TIME = (HERE / "summary.mica").read_text()


def reports():
    def failure(key, ms):
        return encode(dict(status="failed", signature=key, duration_ms=ms)) + b"\n"

    # Equal byte lengths keep input_bytes identical within each pair.
    rare = (HERE / "rare-failure.jsonl").read_bytes()
    wide = rare + b"".join(failure(f"check-{i:02}", 5) * 2 for i in range(15))
    slow = b"".join(failure(f"case-{i:02}", 100) for i in range(20))
    a, b = failure("retry-a", 1), failure("retry-b", 1)
    yield rare
    yield rare.replace(b"schema-migration", b"worker-migration")
    yield wide
    yield wide.replace(b"8000", b" 100")
    yield slow + a + a + b
    yield slow + a + b + b

    # Exercise 0..43 failing groups. Include passes, ties and slow outliers.
    for n in range(44):
        data = [encode(dict(status="passed", signature="pass", duration_ms=9000)) + b"\n"]
        for i in range(n):
            ms = 1 + (n * 11 + i * 7) % 29
            if n % 3 == 0 and i == n - 1:
                ms = 8000
            data.append(failure(f"group-{i:02}", ms) * (1 + (i * 3 + n) % 4))
        yield b"".join(data)


def winners(groups):
    if not groups:
        return []
    most = min(groups, key=lambda g: (-g["count"], g["signature"]))
    slow = min(groups, key=lambda g: (-g["duration_ms"], g["signature"]))
    return [most] if most == slow else [most, slow]


def reference(raw, order, limit):
    events = [json.loads(line) for line in raw.splitlines()]
    failed = [e for e in events if e["status"] == "failed"]
    groups = []
    for key in {e["signature"] for e in failed}:
        times = [e["duration_ms"] for e in failed if e["signature"] == key]
        groups.append(dict(signature=key, count=len(times), duration_ms=sum(times)))
    if order == "count_and_duration":
        top = winners(groups)
    else:
        field = "count" if order == "count" else "duration_ms"
        top = sorted(groups, key=lambda g: (-g[field], g["signature"]))[:limit]
    return dict(rows=len(events), matched=len(failed), groups=len(groups), order=order,
                input_bytes=len(raw), failed_only=True, top=top)


def prepare(home, files):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    for name, data in files.items():
        (home / "inputs" / name).write_bytes(data)
    return args


def compare(home, files, expected, plans):
    args = prepare(home, files)
    calls, reads = [], []
    for index, (source, _, _) in enumerate(plans):
        jobs = [dict(id=f"job-{index}-{i:02}", input=name) for i, name in enumerate(files)]
        calls.append(call("batch", jobs=jobs, workers=1, script=source))
        reads.extend(call("show", id=j["id"]) for j in jobs)
    _, batches, _ = session(args, calls)
    for batch in batches:
        check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
              == (50, 0, 50, 1), "unexpected batch")
    # Only the saved summaries are available to the recovering client.
    for name in files:
        (home / "inputs" / name).unlink()
    _, (status, *rows), _ = session(args, [call("status"), *reads])
    summaries = [[] for _ in files]
    for i, row in enumerate(rows):
        index, pos = divmod(i, len(files))
        ticket = batches[index]["items"][pos]
        _, order, limit = plans[index]
        name = calls[index]["arguments"]["jobs"][pos]["input"]
        check(row["id"] == ticket["id"] == reads[i]["arguments"]["id"] and
              row["request"] == ticket["request"] and row["input"] == name, "receipt")
        check(row["summary"] == reference(files[name], order, limit), name)
        summaries[pos].append(row["summary"])
    sizes = [sum(len(encode(s)) for s in pair) for pair in summaries]
    check(status["retained_summary_bytes"] == sum(sizes), "retained sizes")
    check(status["waiting"] == 49 and status["done"] == len(reads) - 49, "state totals")
    # Answer from the visible groups alone. Keep indices of every miss.
    missed = [i for i, pair in enumerate(summaries)
              if winners([g for s in pair for g in s["top"]]) != expected[i]]
    return dict(jobs=len(reads), scans=sum(b["input_scans"] for b in batches),
                input_bytes=sum(s["input_bytes"] for pair in summaries for s in pair),
                retained_bytes=sum(sizes), first_six_bytes=sizes[:6],
                matched_pairs=len(files) - len(missed), missed=missed), summaries


def restart(home):
    jobs, files, _ = fixtures()
    args = prepare(home, files)
    expected = {j["id"]: reference(files[j["input"]], "count_and_duration", 2) for j in jobs}
    _, [batch], timings = session(args, [call("batch", jobs=jobs, script=LEADERS, workers=4)])
    check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
          == (100, 0, 100, 4), "restart setup")
    for name in files:
        (home / "inputs" / name).unlink()
    stages = {}
    checks = verify(args, jobs, expected, batch, stages)
    return dict(checks=checks, workers=batch["scan_workers"], batch=timings, **stages)


def measure():
    files = {f"run-{i:02}.jsonl": raw for i, raw in enumerate(reports())}
    check(len(set(files.values())) == 50, "reports must differ")
    expected = [reference(raw, "count_and_duration", 2)["top"] for raw in files.values()]
    methods = {
        "count5": [(COUNT, "count", 5)],
        "count20": [(COUNT.replace("failed, 5", "failed, 20"), "count", 20)],
        "time20": [(COUNT.replace("ci.top(failed, 5)", "ci.by_time(failed, 20)"), "duration", 20)],
        "separate": [(COUNT.replace("failed, 5", "failed, 1"), "count", 1),
                     (TIME.replace("failures, 3", "failures, 1"), "duration", 1)],
        "leaders": [(LEADERS, "count_and_duration", 2)],
    }
    comparisons = {}
    pairs = {"count5": 0, "count20": 2, "time20": 4}
    for name, plans in methods.items():
        with tempfile.TemporaryDirectory() as folder:
            comparisons[name], summaries = compare(Path(folder), files, expected, plans)
        if name in pairs:
            i = pairs[name]
            check(summaries[i] == summaries[i+1] and expected[i] != expected[i+1], name)
    check(not comparisons["leaders"]["missed"] and not comparisons["separate"]["missed"],
          "lost a winner")

    controls = {}
    for mode in ("stream", "retain"):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            prepare(home, files)
            (home / "manifest.json").write_bytes(encode([dict(input=k) for k in files]))
            results, stats = run_batch([CONTROL, mode, home])
            for raw, row in zip(files.values(), results, strict=True):
                summary = reference(raw, "count", 5)
                check(row == dict(matched=summary["matched"], top=summary["top"]), mode)
            controls[mode] = stats
    with tempfile.TemporaryDirectory() as folder:
        recovery = restart(Path(folder))
    return {
        "driver": "examples/leaders.py", "platform": platform.system() + " " + platform.machine(),
        "binary_sha256": {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in (BIN, CONTROL)},
        "reports": len(files), "waiting_per_method": 49, "workers_per_method": 1,
        "scope": "50 synthetic files. All summaries read back after a clean exit without inputs. Scores count both answers from the visible groups. Includes one empty result. Zero-based misses.",
        "comparison": comparisons, "first_six_winners": expected[:6],
        "controls": controls, "restart": recovery,
        "timing_scope": "Single runs only. Controls count the top five on 50 files. Restart uses a separate 100-file batch. Each stage times one process through normal exit. Excludes setup, client work and models.",
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
