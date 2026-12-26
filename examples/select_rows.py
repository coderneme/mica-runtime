"""Check ordered delivery, with an optional local comparison on fixed valid inputs."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile
import time

from filter_cost import in_process
from handoff import cases, line, producers, receive
from once import timed
from peak_batch import BIN, HERE
from project_rows import FIELDS, project

SCRIPTS = {"files": "paths.mica", "usage": "slow-tools.mica"}


def commands(kind, home):
    python, direct, checked = producers(kind)
    source = (HERE / SCRIPTS[kind]).read_text()
    # Collect selected rows before emitting any. The streaming version in
    # handoff.py instead relies on the receiver to discard a partial result.
    return dict(mica=[BIN, "--home", home, "run", "-e", source],
                jq=["jq", "-c", direct], jq_staged=["jq", "-nc", f"[{checked}][]"],
                python=python)


def verify(folder, with_jq=False):
    results = []
    for kind in FIELDS:
        cmd = commands(kind, folder)
        for label, data, expected in cases(kind):
            proc = sp.run(cmd["mica"], input=data, capture_output=True)
            result = receive(proc, expected, diagnostic=b"invalid record at row 2")
            if proc.returncode not in (0, 1) or (proc.returncode and proc.stdout):
                raise ValueError("unexpected exit or partial output")
            if with_jq:
                jq = sp.run(cmd["jq_staged"], input=data, capture_output=True)
                if (receive(jq, expected, diagnostic=b"bad fields") != result
                        or (jq.returncode and jq.stdout)):
                    raise ValueError("staged jq disagreed")
            results.append(dict(source=kind, case=label, **result))
    return results


def encode(src, fields):
    return b"".join(line(row) for row in project(src, fields))


def measure(folder, kind, copies):
    _, data, expected = next(cases(kind))
    data *= copies
    expected *= copies
    source = folder / f"{kind}.jsonl"
    source.write_bytes(data)
    modes = [*commands(kind, folder), "in_process"]
    runs = {mode: [] for mode in modes}
    for i in range(4):
        cmd = commands(kind, folder / f"home-{kind}-{copies}-{i}")
        for mode in modes[i:] + modes[:i]:
            start = time.monotonic_ns()
            if mode == "in_process":
                raw, ms = in_process(source, (FIELDS[kind],), encode)
                stats = dict(wall_ms=ms, stdout_bytes=len(raw))
            else:
                raw, stats = timed(cmd[mode], source)
            receive(sp.CompletedProcess([], 0, raw), expected)
            stats["delivered_ms"] = round((time.monotonic_ns() - start) / 1e6, 3)
            runs[mode].append(stats)
    return dict(source=kind, copies=copies, rows=data.count(b"\n"), input_bytes=len(data),
                input_sha256=sha256(data).hexdigest(), delivered=len(expected), runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", action="store_true",
                        help="time the valid fixtures with local jq and Python on macOS or Linux")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        result = dict(driver="examples/select_rows.py", model_calls=0)
        if args.compare:
            if sys.platform not in ("darwin", "linux"):
                parser.error("child RSS requires macOS or Linux")
            result.update(platform=[platform.system(), platform.machine()],
                          version=sp.check_output([BIN, "--version"], text=True).strip(),
                          binary_sha256=sha256(BIN.read_bytes()).hexdigest(),
                          python=platform.python_version(),
                          jq=sp.check_output(["jq", "--version"], text=True).strip(),
                          scope="Inputs prepared. Rotate left each round. Fresh homes. "
                                "wall_ms covers child launch through exit or a warm Python call. "
                                "delivered_ms includes opening files, buffering and validating all rows. "
                                "RSS is child only. No model, authoring time, external effects or cache flush.",
                          measurements=[measure(folder, k, n) for k in FIELDS for n in (1, 256)])
        else:
            result.update(results=verify(folder, with_jq=True), compared=["mica", "jq_staged"])
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
