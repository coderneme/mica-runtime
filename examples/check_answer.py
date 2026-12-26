"""Check one Mica answer from stdin on the fixed inputs for a task."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from contrasts import alternative, extend, run
from peak_batch import BIN
from tasks import answer, task_inputs


# Append one row to the existing extension for every task in that family.
BOUNDARY = {
    "file": dict(extension="css", bytes=1024, path="print.css"),
    "test": dict(status="passed", signature="unit", duration_ms=8),
}


def samples(task, original):
    yield "original", original
    extended = extend(task, original)
    yield "extended", extended
    row = BOUNDARY.get(task.split("-", 1)[0])
    if row:
        yield "boundary", extended + json.dumps(row, separators=(",", ":")).encode() + b"\n"


def varied_samples(task, original):
    """Keep the existing cases. Add a row only when every reference ranking is identical."""
    fixed = list(samples(task, original))
    yield from fixed
    top = answer(task, original)["top"]
    if any(answer(task, data)["top"] != top for _, data in fixed[1:]):
        return

    # Choose from the same family in question order, independently of the submitted script.
    family = task.partition("-")[0]
    paths = dict.fromkeys(path for name, path in task_inputs() if name.partition("-")[0] == family)
    for path in paths:
        for row in path.read_bytes().splitlines():
            data = original.removesuffix(b"\n") + b"\n" + row + b"\n"
            if answer(task, data)["top"] != top:
                yield "varied", data
                return
    raise ValueError(f"no row changed the reference ranking for {task}")


# Append to the original input. Neither the answer nor the proposed script chooses these rows.
LARGE = [dict(path="demo." + ext, extension=ext, bytes=8193) for ext in ("wasm", "png", "ts")]
LIMIT_ROWS = {
    "file-size": LARGE[:1],
    "file-count": LARGE[:1],
    "file-paths": [dict(path=p, extension="js", bytes=1024) for p in ("tools.js", "docs.js")],
    "file-limit": LARGE,
    "tool-adjust": [dict(tool="lint", stage="adjust", units=-1, duration_ms=0)],
    "tool-check": [dict(tool="docs", stage="check", units=1, duration_ms=20)],
    "test-burst": [dict(status="failed", signature="bundle", duration_ms=80)],
}


def evaluation_samples(task, original):
    yield from varied_samples(task, original)
    if task in LIMIT_ROWS:
        extra = (json.dumps(r, separators=(",", ":")).encode() for r in LIMIT_ROWS[task])
        yield "limit", b"\n".join([original.removesuffix(b"\n"), *extra, b""])


def check(folder, task, source, script, *, vary=False, verify=False):
    original = source.read_bytes()
    report = dict(task=task, input=source.name, first_top_difference=None, differences={})
    inputs = evaluation_samples if verify else varied_samples if vary else samples
    for name, data in inputs(task, original):
        expected = answer(task, data)
        actual = run(folder, script, data)
        diff = {
            key: dict(expected=value, actual=actual[key])
            for key, value in expected.items() if actual[key] != value
        }
        report["differences"][name] = diff
        if "top" in diff and report["first_top_difference"] is None:
            report["first_top_difference"] = name
            # Store only what the caller must append to reproduce the first mismatch.
            added = data.splitlines()[len(original.splitlines()):]
            report["added_rows"] = [json.loads(line) for line in added]
    return report


def pairs(folder, inputs):
    first = {name: [] for name in ("original", "extended", "boundary", "none")}
    examples = {}
    runs = 0
    for task, source in inputs.items():
        _, other = alternative(task)
        report = check(folder, task, source, other)
        runs += len(report["differences"])
        name = report["first_top_difference"]
        first[name or "none"].append(task)
        if name == "boundary":
            examples[task] = report["differences"][name]["top"]
    return dict(driver="examples/check_answer.py", tasks=len(inputs), runs=runs, model_calls=0,
                boundary_rows=BOUNDARY, first_top_difference=first, boundary_answers=examples)


def main():
    inputs = dict(task_inputs())
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("task", nargs="?", choices=inputs, metavar="TASK", help="ID in examples/tasks.json")
    mode.add_argument("--vary", choices=inputs, metavar="TASK", help="ensure two distinct reference rankings")
    mode.add_argument("--verify", choices=inputs, metavar="TASK", help="include the public ranking limit cases")
    mode.add_argument("--pairs", action="store_true", help="compare the 30 fixed alternatives")
    args = parser.parse_args()
    if not BIN.is_file():
        parser.error("build Mica first with cargo build --release --locked --bin mica")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        if args.pairs:
            print(json.dumps(pairs(folder, inputs), indent=2))
            return 0
        # One byte beyond the script limit lets Mica reject an oversized answer.
        try:
            script = sys.stdin.buffer.read(4097).decode("utf-8")
            task = args.verify or args.vary or args.task
            report = check(folder, task, inputs[task], script, vary=bool(args.vary), verify=bool(args.verify))
        except UnicodeDecodeError:
            parser.error("expected a UTF-8 Mica script")
        except subprocess.CalledProcessError:
            return 2  # Mica already wrote its diagnostic to stderr.
        print(json.dumps(report))
        return int(report["first_top_difference"] is not None)


if __name__ == "__main__":
    sys.exit(main())
