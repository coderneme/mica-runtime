"""Fresh processes over 1, 10 or 100 independent build inventories. No model."""
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from columns import inventories
from independent import BIN, HERE, call, check, encode, session
from once import PYTHON, SCRIPT, timed

MODES = ("separate", "manifest", "python", "batch")


def measure(home, size, mode):
    jobs, expected, path = inventories(home, size)
    # File order, job ID order and request order need not agree.
    jobs = jobs[1::2] + jobs[::2]
    path.write_bytes(encode(jobs))
    inputs = home / "inputs"
    args = [BIN, "--home", home]
    want = [dict(**job, summary=expected[job["id"]]) for job in jobs]
    check(len(set(map(encode, expected.values()))) == size, "different answers required")

    if mode == "separate":
        runs = []
        for job in jobs:
            raw, sample = timed([*args, "run", SCRIPT], inputs / job["input"])
            check(json.loads(raw) == expected[job["id"]], "per-file result")
            runs.append(sample)
        stats = dict(wall_ms=round(sum(r["wall_ms"] for r in runs), 3),
                     peak_rss_mib=max(r["peak_rss_mib"] for r in runs))
    elif mode == "python":
        raw, stats = timed([*PYTHON, HERE / "count_files.py", path, inputs], path)
        check(json.loads(raw) == [r["summary"] for r in want], "Python order")
    elif mode == "manifest":
        raw, stats = timed([*args, "run", SCRIPT, "--manifest", path], path)
        check(json.loads(raw) == dict(input_scans=size, items=want), "manifest result")
    else:
        raw, save = timed([*args, "batch", path, "--script", SCRIPT, "--workers", "1"], path)
        batch = json.loads(raw)
        check((batch["created"], batch["errors"], batch["input_scans"]) == (size, 0, size),
              "stored jobs")
        _, rows, read = session(args, [call("show", id=j["id"]) for j in jobs])
        for row, ticket, item in zip(rows, batch["items"], want, strict=True):
            check(ticket == dict(id=item["id"], request=row["request"], state="done", created=True),
                  "stored receipt")
            check(row == dict(**item, request=ticket["request"], state="done",
                              answer=None, expires_at_ms=None), "stored result")
        stats = dict(wall_ms=round(save["wall_ms"] + read["wall_ms"], 3),
                     peak_rss_mib=max(save["peak_rss_mib"], read["peak_rss_mib"]),
                     save_ms=save["wall_ms"], read_ms=read["wall_ms"])
    db = home / "jobs.sqlite"
    check(db.exists() == (mode == "batch"), "unexpected persistence")
    stats["db_bytes"] = db.stat().st_size if db.exists() else 0
    return stats, hashlib.sha256(encode(want)).hexdigest()


def benchmark():
    cases = {}
    for n in (1, 10, 100):
        runs = {mode: [] for mode in MODES}
        digests = set()
        for i in range(len(MODES)):
            for mode in MODES[i:] + MODES[:i]:
                with tempfile.TemporaryDirectory() as tmp:
                    stats, digest = measure(Path(tmp), n, mode)
                runs[mode].append(stats)
                digests.add(digest)
        check(len(digests) == 1, "fixture or order changed")
        cases[n] = dict(verified=n, expected_sha256=digests.pop(), runs=runs)
    return dict(driver="examples/many.py", platform=[platform.system(), platform.machine()],
                python=platform.python_version(), version=sp.check_output([BIN, "--version"], text=True).strip(),
                binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(), rows_per_input=9,
                order=MODES, rotation="Rotate left after each round.",
                scope="One scan worker. Times sum sequential process lifetimes through stdout and exit. "
                      "Peak RSS is the largest individual child peak per round. Separate launches run "
                      "once per file. Python -S -B prints an ordered list. Manifest also returns IDs "
                      "and filenames. Batch includes the save and a separate prepared MCP stdio "
                      "readback. Excludes fixture creation, caller work and verification.",
                cases=cases)


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
