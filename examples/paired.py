"""Compare the same two CI answers across ordinary saves and clean restarts."""
import hashlib
from itertools import permutations
import json
from pathlib import Path
import platform
import tempfile

from independent import BIN, CONTROL, HERE, call, check, encode, fixtures, run_batch
from leaders import reference
from replay_cost import session

MODES = ("stream", "retain", "mica")


def timed(command):
    result, stats = run_batch(command)
    stats["peak_rss_mib"] = stats.pop("batch_peak_rss_mib")
    return result, stats


def measure(home, mode, jobs, files, expected):
    inputs = home / "inputs"
    manifest = home / "manifest.json"
    inputs.mkdir()

    def prepare():
        manifest.write_bytes(encode(jobs))
        for name, data in files.items():
            (inputs / name).write_bytes(data)

    prepare()
    args = [BIN, "--home", home]
    if mode == "mica":
        command = [*args, "batch", manifest, "--script", HERE / "leaders.mica", "--workers", "1"]
        store = home / "jobs.sqlite"
    else:
        command = [CONTROL, mode, home, "--leaders"]
        store = home / "summaries.json"

    saved, stats = timed(command)
    run = dict(save=stats, store_bytes=store.stat().st_size)
    # Only the generated inputs in this temporary directory are removed.
    manifest.unlink()
    for name in files:
        (inputs / name).unlink()

    if mode != "mica":
        check(saved == {"saved": 100}, mode)
        rows, run["read"] = timed([CONTROL, "read", home, "--leaders"])
        check(rows == expected and run["store_bytes"] == len(encode(expected)), mode)
        return run

    keys = {item["id"]: item["request"] for item in saved["items"]}
    check(len(set(keys.values())) == 100 and all(len(k) == 64 for k in keys.values()), "keys")
    tickets = [dict(id=j["id"], request=keys[j["id"]], state="waiting", created=True)
               for j in jobs]
    check(saved == dict(created=100, errors=0, worker_limit=1, scan_workers=1,
                        input_scans=100, items=tickets), "batch")
    # Prepare both requests before timing. Check the predicted cursor on return.
    rows = [dict(**r, request=keys[r["id"]], state="waiting", answer=None, expires_at_ms=None)
            for r in sorted(expected, key=lambda r: r["id"])]
    cursor = rows[49]["id"]
    calls = [call("pending", details=True, limit=50),
             call("pending", details=True, limit=50, after=cursor)]
    run["version"], pages, run["read"] = session(args, calls, wire=True)
    check(pages == [dict(items=rows[:50], next_after=cursor),
                    dict(items=rows[50:], next_after=None)], "restored evidence")

    # Separate from readback: an unchanged batch still scans all 100 files.
    prepare()
    replay, run["retry"] = timed(command)
    check(replay == dict(saved, created=0, items=[dict(t, created=False) for t in tickets]),
          "retried batch")
    return run


def benchmark(copies, orders):
    jobs, original, _ = fixtures()
    files = {name: data * copies for name, data in original.items()}
    expected = [dict(**job, summary=reference(files[job["input"]], "count_and_duration", 2))
                for job in jobs]
    summaries = [row["summary"] for row in expected]
    check(len(set(map(encode, summaries))) == 100, "distinct summaries")
    canonical = json.dumps(expected, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    methods = {mode: {"runs": []} for mode in MODES}
    for i, order in enumerate([MODES, *orders]):
        for mode in order:
            with tempfile.TemporaryDirectory() as tmp:
                run = measure(Path(tmp), mode, jobs, files, expected)
            if i == 0:
                methods[mode]["first"] = run
            else:
                methods[mode]["runs"].append(run)
    return dict(copies=copies, jobs=len(jobs), input_bytes=sum(map(len, files.values())),
                rows=sum(s["rows"] for s in summaries),
                different_leaders=sum(len(s["top"]) == 2 for s in summaries),
                summary_bytes=sum(len(encode(s)) for s in summaries),
                snapshot_bytes=len(encode(expected)),
                expected_sha256=hashlib.sha256(canonical.encode()).hexdigest(), methods=methods)


if __name__ == "__main__":
    orders = list(permutations(MODES))
    result = dict(driver="examples/paired.py", platform=[platform.system(), platform.machine()],
                  binary_sha256={path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                 for path in (BIN, CONTROL)},
                  first_order=MODES, subsequent_orders=orders,
                  scope="Fresh home per method. First per shape, no cache reset. "
                        "Each stage times one child from launch to exit, including output. "
                        "Excludes fixture setup and client checks. Store size after save. "
                        "Retry is separate from readback. No replies or model calls.",
                  shapes={name: benchmark(n, orders) for name, n in (("small", 1), ("repeated", 16))})
    print(json.dumps(result, indent=2))
