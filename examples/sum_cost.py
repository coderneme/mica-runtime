"""Compare the same three sums as Mica, jq and Python commands and a Python call."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile

from filter_cost import in_process
from jq_tasks import QUERIES
from once import PYTHON, timed
from peak_batch import BIN, HERE
from short_queries import query
from sum_three import rank
from tasks import answer, task_inputs

ARGS = {
    "file-size": ("extension", "bytes", "1024"),
    "tool-units": ("tool", "units", "1"),
    "test-time": ("status", "duration_ms", "0"),
}
TOOLS = ("mica", "jq", "python")


def encode(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def cases():
    inputs = dict(task_inputs())
    for task, (key, value, lower) in ARGS.items():
        raw = inputs[task].read_bytes()
        yield task, "original", raw
        yield task, "repeated", raw * 256
        # At the inclusive bound, four equal sums compete for three places.
        yield task, "tie", b"".join(encode({key: k, value: int(lower)})
                                    for k in ("z", "b", "a, b", "a"))
        yield task, "below", encode({key: "a", value: int(lower) - 1})


def rotations():
    for i in range(len(TOOLS)):
        yield i, TOOLS[i:] + TOOLS[:i]


def commands(home, task):
    return dict(mica=[BIN, "--home", home, "run", "--top-only", "-e", query(task)],
                jq=["jq", "-nc", QUERIES[task]],
                python=[*PYTHON, HERE / "sum_three.py", *ARGS[task]])


def measure(folder, task, variant, data):
    ref = answer(task, data)
    expected = encode(ref["top"])
    row = dict(id=task, variant=variant, input_sha256=sha256(data).hexdigest(),
               stdout_bytes=len(expected), **ref)
    if variant in ("tie", "below"):
        # Untimed edge cases use the same fixed filters and Python function.
        cmd = commands(folder / "check", task)
        for mode in ("mica", "jq"):
            if sp.check_output(cmd[mode], input=data) != expected:
                raise ValueError((task, variant, mode))
        if rank(BytesIO(data), *ARGS[task]) != expected:
            raise ValueError((task, variant, "python"))
        return row

    source = folder / "input.jsonl"
    source.write_bytes(data)
    runs = {mode: [] for mode in TOOLS}
    runs["in_process_ms"] = []
    for i, order in rotations():
        cmd = commands(folder / f"{task}-{variant}-{i}", task)
        for mode in order:
            output, stats = timed(cmd[mode], source)
            if output != expected:
                raise ValueError((task, variant, mode, i))
            runs[mode].append(stats)
        output, ms = in_process(source, ARGS[task], rank)
        if output != expected:
            raise ValueError((task, variant, "in process", i))
        runs["in_process_ms"].append(ms)
    return dict(row, runs=runs)


def report(folder):
    if sys.platform not in ("darwin", "linux"):
        raise RuntimeError("RSS units are defined for macOS and Linux only")
    empty = folder / "empty"
    empty.touch()
    controls = {mode: [] for mode in TOOLS}
    cmd = dict(mica=[BIN, "--version"], jq=["jq", "--version"], python=[*PYTHON, "-c", "pass"])
    versions = {}
    for _, order in rotations():
        for mode in order:
            raw, stats = timed(cmd[mode], empty)
            versions[mode] = raw.decode().strip()
            controls[mode].append(stats)
    if versions["python"] or not versions["mica"].startswith("mica ") or not versions["jq"].startswith("jq-"):
        raise ValueError("unexpected startup output")
    versions["python"] = platform.python_version()
    return dict(driver="examples/sum_cost.py", system=platform.system(), arch=platform.machine(),
                versions=versions, python_flags=PYTHON[1:], binary_sha256=sha256(BIN.read_bytes()).hexdigest(),
                scope="Valid JSONL, identical compact arrays including newline. Pre-opened regular files. "
                      "Commands include startup through exit. The Python call reads, computes, encodes "
                      "and flushes in the current process. Its time excludes imports and startup.",
                order=[order for _, order in rotations()], controls=controls,
                results=[measure(folder, *case) for case in cases()], model_calls=0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp)), indent=2))
