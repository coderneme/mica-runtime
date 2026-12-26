"""One file per process. Compare stdout with a committed job on the same input."""
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile
import time

from count_files import count
from peak_batch import BIN, HERE

SCRIPT = HERE / "files.mica"
PYTHON = [sys.executable, "-S", "-B"]
MODES = ("run", "python", "submit", "initialized")


def timed(cmd, source):
    # Keep creation of the input and output files outside the timed interval.
    with source.open("rb") as src, tempfile.TemporaryFile() as output:
        start = time.monotonic_ns()
        with sp.Popen(cmd, stdin=src, stdout=output) as proc:
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            if proc.returncode:
                raise RuntimeError(f"child exited with {proc.returncode}")
        elapsed = time.monotonic_ns() - start
        output.seek(0)
        raw = output.read()
    rss = usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
    return raw, dict(wall_ms=round(elapsed / 1e6, 3), peak_rss_mib=round(rss, 3),
                     stdout_bytes=len(raw))


def measure(home, mode, data, expected):
    args = [BIN, "--home", home]
    source = home.parent / "files.jsonl"
    setup = None
    if mode in ("submit", "initialized"):
        if mode == "initialized":
            _, setup = timed([*args, "init"], HERE / "files.jsonl")
        source = home / "inputs" / source.name
        source.parent.mkdir(parents=True, exist_ok=True)
        cmd = [*args, "submit", "files", source.name, "--script", SCRIPT]
    elif mode == "run":
        cmd = [*args, "run", SCRIPT]
    else:
        cmd = [*PYTHON, HERE / "count_files.py"]
    source.write_bytes(data)
    raw, metrics = timed(cmd, source)
    row = json.loads(raw)
    if mode in ("submit", "initialized"):
        if row["state"] != "done" or not row["created"]:
            raise RuntimeError("expected one completed job")
        row = row["summary"]
    if mode in ("run", "python") and raw != (json.dumps(expected, separators=(",", ":")) + "\n").encode():
        raise RuntimeError(f"{mode} returned unexpected stdout")
    if row != expected:
        raise RuntimeError(f"{mode} returned a different summary")
    retained = {p.name: p.stat().st_size for p in home.glob("*") if p.is_file()}
    if mode == "run" and (retained != {f".scan-{i}.lock": 0 for i in range(4)}
                          or (home / "inputs").exists()):
        raise RuntimeError("unexpected state after run")
    if setup is not None:
        metrics["init_ms"] = setup["wall_ms"]
    return dict(**metrics, home_bytes=sum(retained.values()), home_files=len(retained))


def compare(copies):
    data = (HERE / "files.jsonl").read_bytes() * copies
    expected = count(data.splitlines(keepends=True))
    if expected["rows"] != 6 * copies or expected["matched"] != 4 * copies:
        raise RuntimeError("unexpected fixture")
    runs = {m: [] for m in MODES}
    for i in range(len(MODES)):
        for mode in MODES[i:] + MODES[:i]:
            with tempfile.TemporaryDirectory() as tmp:
                sample = measure(Path(tmp) / "home", mode, data, expected)
            runs[mode].append(sample)
    return dict(summary=expected, runs=runs)


def benchmark():
    if sys.platform not in ("darwin", "linux"):
        raise SystemExit("RSS measurement requires macOS or Linux")
    controls = {"version": [BIN, "--version"], "check": [BIN, "check", SCRIPT],
                "python_empty": [*PYTHON, "-c", "pass"]}
    samples = {k: [] for k in controls}
    for _ in range(4):
        for key, cmd in controls.items():
            raw, stat = timed(cmd, HERE / "files.jsonl")
            if key == "version":
                version = raw.decode().strip()
            samples[key].append(stat)
    return dict(driver="examples/once.py", platform=[platform.system(), platform.machine()],
                python=platform.python_version(), version=version,
                binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),
                scope="Fresh child from launch to exit including stdout. Each stdin is a regular "
                      "file. Setup and client validation excluded. Home sizes count logical bytes "
                      "of retained files excluding prepared inputs, filesystem metadata and temporary "
                      "files. Initialized uses a pre-created database. Startup controls are separate "
                      "commands. No model calls. No cache flushing.",
                order=MODES, rotation="Rotate left after each round.", controls=samples,
                single=compare(1), repeated=compare(256))


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
