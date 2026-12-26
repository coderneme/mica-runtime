"""A synthetic build review. No external reviewer or deployment."""
import argparse
import json
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile
import time

from once import timed
from peak_batch import BIN, HERE

SHORT = 'jsonl.at_least(.bytes, 8192)\njsonl.count_value(.extension, "js")'
REVIEW = HERE / "review.mica"
# The last two builds have identical bytes. Only the host knows the decision.
CASES = [("files", None), ("files-grown", "split"), ("files-grown", "allow")]


def count_large_js(rows, minimum):
    return sum(row["extension"] == "js" and row["bytes"] >= minimum for row in rows)


def decide(hits, reply):
    if not hits:
        return "clear"
    if reply not in ("split", "allow"):
        raise ValueError("review required")
    return reply


def compare(folder, name, reply, *, measure=False):
    source = HERE / f"{name}.jsonl"
    stored = folder / "stored"
    inputs = stored / "inputs"
    inputs.mkdir(parents=True)
    (inputs / source.name).write_bytes(source.read_bytes())
    empty = folder / "empty"
    empty.touch()
    steps = {}
    sample = {}

    def call(step, *args):
        local = step == "run"
        cmd = [BIN, "--home", folder / "local" if local else stored, *args]
        stdin = source if local else empty
        if measure:
            raw, stats = timed(cmd, stdin)
            steps[step] = stats
        else:
            with stdin.open("rb") as src:
                raw = sp.check_output(cmd, stdin=src)
            steps[step] = dict(stdout_bytes=len(raw))
        return json.loads(raw)

    def finish(mode, start, result):
        if result != (reply or "clear"):
            raise ValueError((mode, result))
        if measure:
            sample[mode + "_ms"] = round((time.monotonic_ns() - start) / 1e6, 4)

    # With an immediate answer, both paths can finish without a job.
    start = time.monotonic_ns() if measure else None
    with source.open("rb") as src:
        hits = count_large_js(map(json.loads, src), 8192)
    finish("function", start, decide(hits, reply))

    start = time.monotonic_ns() if measure else None
    report = call("run", "run", "-e", SHORT)
    finish("run", start, decide(report["matched"], reply))

    # Each call starts a fresh CLI process and waits for a normal exit.
    start = time.monotonic_ns() if measure else None
    job = call("submit", "submit", "build", source.name, "--script", REVIEW)
    state = "waiting" if hits else "done"
    if (report["matched"] != hits or job["summary"] != report or job["state"] != state
            or not job["created"] or job["answer"] is not None):
        raise ValueError("unexpected scan or initial state")

    result = "clear"
    if job["state"] == "waiting":
        # Recover the receipt from storage, without carrying a request ID across calls.
        pending, = call("pending", "pending", "--details")["items"]
        if pending["id"] != "build" or pending["summary"] != report or pending["state"] != "waiting":
            raise ValueError("unexpected pending job")
        decision = decide(pending["summary"]["matched"], reply)
        args = ("resolve", pending["id"], pending["request"], decision)
        for step, committed in (("resolve", True), ("replay", False)):
            if call(step, *args) != dict(id="build", state="done", committed=committed):
                raise ValueError(step)
        saved = call("show", "show", "build")
        if saved["state"] != "done" or saved["request"] != pending["request"]:
            raise ValueError("wrong receipt")
        result = saved["answer"]
    finish("stored", start, result)

    sizes = {p.name: p.stat().st_size for p in stored.iterdir() if p.is_file() and p.stat().st_size}
    if (folder / "local" / "jobs.sqlite").exists():
        raise ValueError("unexpected local store")
    outcome = dict(input=source.name, hits=hits, submitted=state, final=result,
                   stdout_bytes={k: s["stdout_bytes"] for k, s in steps.items()}, stored_bytes=sizes)
    if measure:
        sample["retry_child_ms"] = steps["replay"]["wall_ms"] if hits else None
        sample["run_mib"] = steps["run"]["peak_rss_mib"]
        sample["stored_max_mib"] = max(s["peak_rss_mib"] for k, s in steps.items() if k != "run")
    return outcome, sample


def review(*, measure=False):
    results = []
    for name, reply in CASES:
        rounds = []
        first = None
        for _ in range(4 if measure else 1):
            with tempfile.TemporaryDirectory() as folder:
                outcome, sample = compare(Path(folder), name, reply, measure=measure)
            if first is None:
                first = outcome
            elif first != outcome:
                raise ValueError("repetitions disagreed")
            if measure:
                rounds.append(sample)
        results.append(dict(outcome=first, rounds=rounds))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true", help="four local rounds including child RSS")
    measure = parser.parse_args().measure
    if measure and sys.platform not in ("darwin", "linux"):
        parser.error("child RSS requires macOS or Linux")
    result = dict(driver="examples/review.py", model_calls=0, external_actions=0,
                  cases=review(measure=measure))
    if measure:
        result.update(platform=[platform.system(), platform.machine()], python=platform.python_version(),
                      mica=sp.check_output([BIN, "--version"], text=True).strip(),
                      scope="Prepared inputs. Fixed order. Elapsed milliseconds include result checks. "
                            "Stored includes a duplicate reply and final read when waiting. No human delay. "
                            "retry_child_ms is the duplicate command alone. RSS is per child, excluding the host.")
    print(json.dumps(result, indent=2))
