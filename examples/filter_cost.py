"""Compare two fresh commands and a call inside the current Python process."""
from hashlib import sha256
import json
from pathlib import Path
import platform
import sys
import tempfile
import time

from contrasts import extend
from count_filtered import summarize
from once import PYTHON, timed
from peak_batch import BIN, HERE

QUERIES = {
    "files.jsonl": ("extension", "js", "bytes", "4096", "path"),
    "usage.jsonl": ("stage", "check", "duration_ms", "50", "tool"),
    "ci.jsonl": ("status", "failed", "duration_ms", "100", "signature"),
}
ROUNDS = 4


def cases():
    fixtures = json.loads((HERE.parent / "evidence/filters.json").read_text())["cases"]
    for case in fixtures:
        name = case["input"]
        args = QUERIES[name]
        data = (HERE / name).read_bytes()
        if name == "ci.jsonl":
            data = extend("test", data)
        for copies in (1, 256):
            # Identical copies preserve all keys, ranks and ties.
            answer = case["both"].copy()
            for field in ("rows", "matched", "input_bytes"):
                answer[field] *= copies
            answer["top"] = [dict(key=r["key"], count=r["count"] * copies) for r in answer["top"]]
            expected = (json.dumps(answer, separators=(",", ":")) + "\n").encode()
            yield name, copies, data * copies, case["script"], args, expected


def in_process(source, args, compute=summarize):
    with source.open("rb") as src, tempfile.TemporaryFile() as dst:
        start = time.monotonic_ns()
        dst.write(compute(src, *args))
        dst.flush()
        elapsed = time.monotonic_ns() - start
        dst.seek(0)
        return dst.read(), round(elapsed / 1e6, 3)


def fresh_pair(runs, index, source, mica, python):
    commands = [("mica", mica), ("python", python)]
    if index % 2:
        commands.reverse()
    outputs = {}
    for mode, command in commands:
        outputs[mode], stats = timed(command, source)
        runs[mode].append(stats)
    return outputs["mica"], outputs["python"]


def measure(folder, name, copies, data, script, args, expected):
    source, path = folder / name, folder / "query.mica"
    source.write_bytes(data)
    path.write_text(script)
    runs = dict(mica=[], python=[], in_process_ms=[])
    for i in range(ROUNDS):
        home = folder / f"home-{name}-{copies}-{i}"
        mica, python = fresh_pair(runs, i, source, [BIN, "--home", home, "run", path],
                                  [*PYTHON, HERE / "count_filtered.py", *args])
        output, ms = in_process(source, args)
        if not mica == python == output == expected:
            raise ValueError(f"unexpected stdout on {name} x{copies}, round {i + 1}")
        runs["in_process_ms"].append(ms)
    return dict(input=name, copies=copies, rows=data.count(b"\n"), input_bytes=len(data),
                input_sha256=sha256(data).hexdigest(), matched=json.loads(expected)["matched"],
                stdout_bytes=len(expected), stdout_sha256=sha256(expected).hexdigest(), runs=runs)


def report(folder):
    if sys.platform not in ("darwin", "linux"):
        raise RuntimeError("RSS units are defined for macOS and Linux only")
    empty = folder / "empty"
    empty.touch()
    controls = dict(mica=[], python=[])
    for i in range(ROUNDS):
        version, blank = fresh_pair(controls, i, empty, [BIN, "--version"], [*PYTHON, "-c", "pass"])
        if blank or not version.startswith(b"mica "):
            raise ValueError("unexpected startup control output")
    return dict(driver="examples/filter_cost.py", version=version.decode().strip(), system=platform.system(),
                arch=platform.machine(), python=platform.python_version(), flags=PYTHON[1:],
                mica_sha256=sha256(BIN.read_bytes()).hexdigest(), rounds=ROUNDS,
                scope="Fresh commands include startup through exit and report child RSS. "
                      "In-process time covers reading, computing and flushing only. "
                      "Regular files, no cache flushing, no model calls.",
                order="Alternate fresh commands, Mica first in round one. In-process call last.",
                controls=controls, results=[measure(folder, *case) for case in cases()])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp)), indent=2))
