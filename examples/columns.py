"""Compare 100 build inventories, then verify individual replies after a clean exit."""
import hashlib
import json
from pathlib import Path
import platform
import sys
import tempfile

from count_files import summarize
from independent import BIN, HERE, check, encode, run_batch, verify


def inventories(home, size):
    inputs = home / "inputs"
    inputs.mkdir()
    base = (HERE / "files.jsonl").read_bytes()
    jobs, expected = [], {}
    for i in range(size):
        job = dict(id=f"job-{i * 37 % 100:02}", input=f"files-{i:02}.jsonl")
        jobs.append(job)
        extra = dict(extension=f"part-{i:02}", bytes=1024 + i)
        path = inputs / job["input"]
        path.write_bytes(base + (encode(extra) + b"\n") * 3)
        expected[job["id"]] = summarize(path)
    manifest = home / "manifest.json"
    manifest.write_bytes(encode(jobs))
    return jobs, expected, manifest


def prepare(home):
    jobs, expected, manifest = inventories(home, 100)
    source = (HERE / "files.mica").read_text().replace(
        "return report(run, counts)",
        "reply = await llm.analyze(counts)\nreturn report(run, counts, reply)")
    script = home / "review.mica"
    script.write_text(source)
    return jobs, expected, manifest, script


def label(lead):
    return f'{lead["key"]} has {lead["count"]} large files'


def run(home, mode):
    jobs, expected, manifest, script = prepare(home)
    check(len(set(map(encode, expected.values()))) == 100, "distinct summaries")
    if mode == "python":
        rows, stats = run_batch([sys.executable, "-S", "-B", HERE / "count_files.py",
                                 manifest, home / "inputs"])
        check(rows == list(expected.values()), "reference order")
        return dict(batch=stats), None
    workers = {"one": 1, "four": 4}[mode]
    args = [BIN, "--home", home]
    batch, stats = run_batch([*args, "batch", manifest, "--script", script,
                              "--workers", str(workers)])
    check((batch["created"], batch["errors"], batch["scan_workers"],
           batch["input_scans"]) == (100, 0, workers, 100), "scan totals")
    timings = dict(batch=stats)
    # Only the driver's temporary copies are removed. Check the stored summaries.
    for job in jobs:
        (home / "inputs" / job["input"]).unlink()
    result = verify(args, jobs, expected, batch, timings, label)
    result["db_bytes_after_replay"] = (home / "jobs.sqlite").stat().st_size
    return timings, result


def benchmark():
    modes = ["python", "one", "four"]
    runs = {m: [] for m in modes}
    verified = None
    for i in range(len(modes)):
        for mode in modes[i:] + modes[:i]:
            with tempfile.TemporaryDirectory() as tmp:
                timings, outcome = run(Path(tmp), mode)
            runs[mode].append(timings)
            if outcome is not None:
                check(verified is None or verified == outcome, "outcomes changed")
                verified = outcome
    return dict(driver="examples/columns.py", platform=[platform.system(), platform.machine()],
                python=platform.python_version(), binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),
                inputs=100, rows_per_input=9, order=modes, rotation="Rotate left after each round.",
                scope="Fresh processes from startup to exit. Python -S -B streams to stdout. "
                      "Mica also creates a database and commits 100 waiting jobs, returning receipts. "
                      "Read and replay times separate. Setup, client checks and external tools excluded. "
                      "RSS is per process. No model calls.",
                verified=verified, runs=runs)


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
