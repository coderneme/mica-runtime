"""One hundred distinct byte totals. Compare read-only results and a saved wait."""
from hashlib import sha256
import json
from pathlib import Path
import platform
import tempfile

from independent import BIN, HERE, check, encode, run_batch, verify
from once import PYTHON, timed

SCRIPT = HERE / "size.mica"


def fixtures(home):
    inputs = home / "inputs"
    inputs.mkdir()
    data = (HERE / "files.jsonl").read_bytes()
    jobs, expected = [], {}
    for i in range(100):
        job = dict(id=f"file-{i*37%100:02}", input=f"build-{i:02}.jsonl")
        jobs.append(job)
        # All 100 count reports coincide. Winners alternate. Sum values are unique.
        if i % 2:
            raw = data.replace(b"4096", str(6145+i).encode())
            js, source_map = 8193+i, 8192
        else:
            raw = data.replace(b"8192", str(8193+i).encode())
            js, source_map = 6144, 8193+i
        check(len(raw) == len(data) == 303, "fixture length")
        (inputs / job["input"]).write_bytes(raw)
        top = sorted([dict(key="js", sum=js), dict(key="map", sum=source_map),
                      dict(key="css", sum=1024)], key=lambda g: -g["sum"])
        expected[job["id"]] = dict(rows=6, matched=4, groups=3, top=top, sum_by="extension",
                                   value="bytes", at_least=dict(field="bytes", value=1024),
                                   input_bytes=303)
    path = home / "jobs.json"
    path.write_bytes(encode(jobs))
    return jobs, expected, path


def run(home, mode):
    jobs, expected, path = fixtures(home)
    args = [BIN, "--home", home]
    if mode == "stored":
        script = home / "review.mica"
        script.write_text(SCRIPT.read_text().replace(
            "return report(run, sizes)",
            "reply = await llm.analyze(sizes)\nreturn report(run, sizes, reply)"))
        batch, stats = run_batch([*args, "batch", path, "--workers", "4", "--script", script])
        check((batch["created"], batch["errors"], batch["scan_workers"],
               batch["input_scans"]) == (100, 0, 4, 100), "scan totals")
        stages = dict(batch=stats)
        result = verify(args, jobs, expected, batch, stages,
                        lambda lead: f'{lead["key"]} accounts for {lead["sum"]} bytes')
        stages["db_bytes_after_replay"] = (home / "jobs.sqlite").stat().st_size
        return stages, result

    cmd = ([*PYTHON, HERE / "sum_files.py", home / "inputs"] if mode == "python"
           else [*args, "run", SCRIPT, "--manifest", path])
    raw, stats = timed(cmd, path)
    wanted = [dict(**j, summary=expected[j["id"]]) for j in jobs]
    check(raw == encode(dict(input_scans=100, items=wanted)) + b"\n", "manifest output")
    check(not (home / "jobs.sqlite").exists(), "unexpected job store")
    return stats, sha256(raw).hexdigest()


def measure():
    order = ["python", "manifest", "stored"]
    samples = {k: [] for k in order}
    results = {}
    for i in range(len(order)):
        for mode in order[i:] + order[:i]:
            with tempfile.TemporaryDirectory() as tmp:
                sample, result = run(Path(tmp), mode)
            check(results.setdefault(mode, result) == result, "answer changed between rounds")
            samples[mode].append(sample)
    check(results["python"] == results["manifest"], "different output bytes")
    return dict(driver="examples/size_batch.py", machine=platform.machine(), os=platform.system(),
                python=platform.python_version(), binary_sha256=sha256(BIN.read_bytes()).hexdigest(),
                inputs=100, rows_per_input=6, scan_workers=4, order=order,
                scope="Rotate left each round. CLI startup through normal exit. Client and setup excluded. "
                      "Python and run read 100 files and print identical JSON. Stored batch prints receipts. "
                      "Separate stdio processes check the jobs and replay replies. No model calls.",
                stdout_sha256=results["manifest"], verified=results["stored"], samples=samples)


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
