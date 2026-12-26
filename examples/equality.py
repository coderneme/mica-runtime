"""Compare counts on identical reports, then replay only the jobs with skips."""
import hashlib
import io
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from count_status import count
from independent import BIN, HERE, call, check, encode, run_batch, session
from leaders import reference
from once import PYTHON, timed
from streaks import reports, resume

MODES = ["equals", "ci", "python"]
SOURCE = (HERE / "skipped.mica").read_text()
REVIEW = SOURCE.replace("return report(run, tests)",
                        "reply = await llm.analyze(tests)\nreturn report(run, tests, reply)")


def prepare(home, blobs):
    inputs = home / "inputs"
    inputs.mkdir()
    jobs, failed, skipped, ci = [], [], [], []
    for i, raw in enumerate(blobs):
        job = dict(id=f"job-{i:02}", input=f"run-{i * 37 % 100:02}.jsonl")
        jobs.append(job)
        (inputs / job["input"]).write_bytes(raw)
        failed.append(count(io.BytesIO(raw), "failed"))
        skipped.append(count(io.BytesIO(raw), "skipped"))
        ci.append(reference(raw, "count", 5))
        check(failed[-1]["top"] == [dict(key=g["signature"], count=g["count"])
                                    for g in ci[-1]["top"]], "independent counts disagree")
    manifest = home / "jobs.json"
    manifest.write_bytes(encode(jobs))
    return jobs, manifest, failed, skipped, ci


def compare(home, blobs):
    jobs, path, failed, skipped, ci = prepare(home, blobs)
    multi = len(jobs) > 1
    source = path if multi else home / "inputs" / jobs[0]["input"]
    (home / "equals.mica").write_text(SOURCE.replace("skipped", "failed"))
    (home / "ci.mica").write_text("rows = ci.read(run)\nfailed = ci.failed(rows)\n"
                                  "tests = ci.top(failed, 5)\nreturn report(run, tests)\n")

    def output(rows):
        if not multi:
            return rows[0]
        return dict(input_scans=len(jobs), items=[dict(**job, summary=s)
                    for job, s in zip(jobs, rows, strict=True)])

    runs = {name: [] for name in MODES}
    for i in range(len(MODES)):
        for mode in MODES[i:] + MODES[:i]:
            if mode == "python":
                args = [*PYTHON, HERE / "count_status.py", "failed"]
                if multi:
                    args.extend([path, home / "inputs"])
            else:
                args = [BIN, "--home", home, "run", home / (mode + ".mica")]
                if multi:
                    args.extend(["--manifest", path])
            raw, sample = timed(args, source)
            if mode == "ci":
                check(json.loads(raw) == output(ci), mode)
            else:
                check(raw == encode(output(failed)) + b"\n", mode)
            runs[mode].append(sample)
    check(not (home / "jobs.sqlite").exists(), "unexpected stored job")
    result = dict(files=len(jobs), rows=sum(s["rows"] for s in failed),
                  input_bytes=sum(map(len, blobs)), runs=runs)
    if multi:
        result["selection"] = review(home, jobs, path, failed, skipped)
    return result


def review(home, jobs, path, failed, skipped):
    # Only matching reports should ask for a reply. Each process exits normally.
    script = home / "review.mica"
    script.write_text(REVIEW)
    args = [BIN, "--home", home]
    batch, stats = run_batch([*args, "batch", path, "--workers", "4", "--script", script])
    check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
          == (100, 0, 100, 4), "batch totals")
    _, rows, _ = session(args, [call("show", id=j["id"]) for j in jobs])
    for j, ticket, s, r in zip(jobs, batch["items"], skipped, rows, strict=True):
        state = "waiting" if s["matched"] else "done"
        check(ticket == dict(id=j["id"], request=r["request"], state=state, created=True), "ticket")
        check(r == dict(**j, state=state, request=ticket["request"], summary=s,
                        answer=None, expires_at_ms=None), "stored result")
    f = {i for i, s in enumerate(failed) if s["matched"]}
    w = {i for i, r in enumerate(rows) if r["state"] == "waiting"}
    return dict(only_failures=len(f-w), only_skips=len(w-f), both=len(f&w),
                neither=len(rows)-len(f|w), waiting=len(w), batch=stats,
                restart=resume(args, rows, key="key"))


def benchmark():
    blobs = [b"".join(encode(r) + b"\n" for r in rows) for rows in reports()]
    check(len(set(blobs)) == len(blobs) == 100, "distinct reports")
    result = dict(driver="examples/equality.py", platform=[platform.system(), platform.machine()],
                  version=sp.check_output([BIN, "--version"], text=True).strip(),
                  python=platform.python_version(), binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),
                  order=MODES, rotation="Rotate left each round.",
                  scope="Count failures on stdin or on 100 files. One process through stdout and "
                        "normal exit. One scan slot. Python uses -S -B. CI also sums duration. "
                        "Separate stored run selects skips with four slots. Setup, verification, "
                        "the caller and model costs excluded. No model calls.")
    for name, inputs in [("single", [(HERE / "ci.jsonl").read_bytes()]), ("many", blobs)]:
        with tempfile.TemporaryDirectory() as tmp:
            result[name] = compare(Path(tmp), inputs)
    return result


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
