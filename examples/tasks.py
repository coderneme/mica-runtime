"""Reference solutions on fixed fixtures. No model or external tools are called."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
import tempfile

from once import timed
from peak_batch import BIN, HERE


def rank(rows, key, limit, value=None):
    """Independent streaming Python answers for the valid, typed fixtures."""
    totals = Counter()
    matched = 0
    for row in rows:
        totals[row[key]] += row[value] if value else 1
        matched += 1
    keys = sorted(totals, key=lambda name: (-totals[name], name))[:limit]
    metric = "sum" if value else "count"
    return dict(matched=matched, groups=len(totals),
                top=[{"key": k, metric: totals[k]} for k in keys])


# Filter, reduction and a separate Python implementation. Do not derive the
# reference answer by parsing the Mica program. Questions live in tasks.json.
SOLUTIONS = {
    "file-size": (
        'at_least(rows, .bytes, 1024)', 'sum_by(selected, .extension, .bytes, 3)',
        lambda rows: rank((r for r in rows if r["bytes"] >= 1024), "extension", 3, "bytes"),
    ),
    "file-grown": (
        'at_least(rows, .bytes, 1024)', 'sum_by(selected, .extension, .bytes, 1)',
        lambda rows: rank((r for r in rows if r["bytes"] >= 1024), "extension", 1, "bytes"),
    ),
    "file-count": (
        'at_least(rows, .bytes, 1024)', 'count_by(selected, .extension, 3)',
        lambda rows: rank((r for r in rows if r["bytes"] >= 1024), "extension", 3),
    ),
    "file-all": (
        '', 'count_by(rows, .extension, 2)',
        lambda rows: rank(rows, "extension", 2),
    ),
    "file-css": (
        'at_least(rows, .bytes, 1024)', 'count_value(selected, .extension, "css")',
        lambda rows: rank((r for r in rows if r["extension"] == "css" and r["bytes"] >= 1024), "extension", 1),
    ),
    "file-empty": (
        '', 'count_value(rows, .path, "main.css")',
        lambda rows: rank((r for r in rows if r["path"] == "main.css"), "path", 1),
    ),
    "file-paths": (
        'equals(rows, .extension, "js")', 'sum_by(selected, .path, .bytes, 3)',
        lambda rows: rank((r for r in rows if r["extension"] == "js"), "path", 3, "bytes"),
    ),
    "file-filter": (
        'equals(rows, .extension, "css")', 'sum_by(selected, .extension, .bytes, 1)',
        lambda rows: rank((r for r in rows if r["extension"] == "css"), "extension", 1, "bytes"),
    ),
    "file-limit": (
        'at_least(rows, .bytes, 8193)', 'count_by(selected, .extension, 2)',
        lambda rows: rank((r for r in rows if r["bytes"] >= 8193), "extension", 2),
    ),
    "file-exact": (
        'equals(rows, .extension, "js")', 'count_value(selected, .path, "vendor.js")',
        lambda rows: rank((r for r in rows if r["extension"] == "js" and r["path"] == "vendor.js"), "path", 1),
    ),
    "tool-units": (
        'at_least(rows, .units, 1)', 'sum_by(selected, .tool, .units, 3)',
        lambda rows: rank((r for r in rows if r["units"] > 0), "tool", 3, "units"),
    ),
    "tool-net": (
        '', 'sum_by(rows, .tool, .units, 4)',
        lambda rows: rank(rows, "tool", 4, "units"),
    ),
    "tool-adjust": (
        'equals(rows, .stage, "adjust")', 'sum_by(selected, .tool, .units, 2)',
        lambda rows: rank((r for r in rows if r["stage"] == "adjust"), "tool", 2, "units"),
    ),
    "tool-time": (
        'at_least(rows, .duration_ms, 90)', 'sum_by(selected, .tool, .units, 2)',
        lambda rows: rank((r for r in rows if r["duration_ms"] >= 90), "tool", 2, "units"),
    ),
    "tool-stage": (
        '', 'sum_by(rows, .stage, .duration_ms, 3)',
        lambda rows: rank(rows, "stage", 3, "duration_ms"),
    ),
    "tool-tie": (
        '', 'count_by(rows, .tool, 2)',
        lambda rows: rank(rows, "tool", 2),
    ),
    "tool-check": (
        'equals(rows, .stage, "check")', 'count_by(selected, .tool, 3)',
        lambda rows: rank((r for r in rows if r["stage"] == "check"), "tool", 3),
    ),
    "tool-comma": (
        '', 'count_value(rows, .tool, "format, lint")',
        lambda rows: rank((r for r in rows if r["tool"] == "format, lint"), "tool", 1),
    ),
    "tool-long": (
        'at_least(rows, .duration_ms, 50)', 'count_value(selected, .tool, "test")',
        lambda rows: rank((r for r in rows if r["duration_ms"] >= 50 and r["tool"] == "test"), "tool", 1),
    ),
    "tool-zero": (
        'equals(rows, .tool, "test")', 'sum_by(selected, .tool, .units, 1)',
        lambda rows: rank((r for r in rows if r["tool"] == "test"), "tool", 1, "units"),
    ),
    "test-time": (
        'at_least(rows, .duration_ms, 0)', 'sum_by(selected, .status, .duration_ms, 3)',
        lambda rows: rank((r for r in rows if r["duration_ms"] >= 0), "status", 3, "duration_ms"),
    ),
    "test-rare": (
        'equals(rows, .status, "failed")', 'sum_by(selected, .signature, .duration_ms, 2)',
        lambda rows: rank((r for r in rows if r["status"] == "failed"), "signature", 2, "duration_ms"),
    ),
    "test-tie": (
        '', 'sum_by(rows, .signature, .duration_ms, 1)',
        lambda rows: rank(rows, "signature", 1, "duration_ms"),
    ),
    "test-count": (
        'at_least(rows, .duration_ms, 7)', 'count_by(selected, .status, 3)',
        lambda rows: rank((r for r in rows if r["duration_ms"] >= 7), "status", 3),
    ),
    "test-failure": (
        'equals(rows, .status, "failed")', 'count_by(selected, .signature, 2)',
        lambda rows: rank((r for r in rows if r["status"] == "failed"), "signature", 2),
    ),
    "test-publish": (
        'equals(rows, .status, "skipped")', 'count_value(selected, .signature, "publish")',
        lambda rows: rank((r for r in rows if r["status"] == "skipped" and r["signature"] == "publish"), "signature", 1),
    ),
    "test-skipped": (
        'equals(rows, .status, "skipped")', 'count_by(selected, .signature, 5)',
        lambda rows: rank((r for r in rows if r["status"] == "skipped"), "signature", 5),
    ),
    "test-passed": (
        'equals(rows, .signature, "auth")', 'count_value(selected, .status, "passed")',
        lambda rows: rank((r for r in rows if r["signature"] == "auth" and r["status"] == "passed"), "status", 1),
    ),
    "test-missing": (
        'equals(rows, .status, "skipped")', 'count_value(selected, .signature, "cart")',
        lambda rows: rank((r for r in rows if r["status"] == "skipped" and r["signature"] == "cart"), "signature", 1),
    ),
    "test-burst": (
        'at_least(rows, .duration_ms, 80)', 'sum_by(selected, .signature, .duration_ms, 2)',
        lambda rows: rank((r for r in rows if r["duration_ms"] >= 80), "signature", 2, "duration_ms"),
    ),
}


def program(where, operation):
    source = "rows = jsonl.read(run)\n"
    if where:
        source += f"selected = jsonl.{where}\n"
    return source + f"out = jsonl.{operation}\nreturn report(run, out)\n"


def answer(task, data):
    lines = data.splitlines()
    expected = SOLUTIONS[task][2](map(json.loads, lines))
    expected.update(rows=len(lines), input_bytes=len(data))
    return expected


def task_inputs():
    questions = json.loads((HERE / "tasks.json").read_text())["tasks"]
    if len(questions) != 30 or [q["id"] for q in questions] != list(SOLUTIONS):
        raise ValueError("expected exactly one solution per question in order")
    for question in questions:
        task = question["id"]
        source = HERE / question["input"]
        if source.parent != HERE or source.suffix != ".jsonl":
            raise ValueError("expected a local fixture")
        yield task, source


def cases():
    for task, source in task_inputs():
        where, operation, _ = SOLUTIONS[task]
        yield task, source, program(where, operation), answer(task, source.read_bytes())


def measure(inline=False):
    results = []
    starts = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for _ in range(8):
            raw, stats = timed([BIN, "--version"], HERE / "files.jsonl")
            version = raw.decode().strip()
            starts.append(stats)
        script = folder / "answer.mica"
        for task, source, program, expected in cases():
            cmd = [BIN, "--home", folder / task, "run"]
            if inline:
                cmd.extend(["-e", program])
            else:
                script.write_text(program)
                cmd.append(script)
            raw, stats = timed(cmd, source)
            actual = json.loads(raw)
            if any(actual.get(k) != v for k, v in expected.items()):
                raise RuntimeError(f"{task}: {actual} differs from {expected}")
            results.append(dict(id=task, input=source.name, input_sha256=sha256(source.read_bytes()).hexdigest(),
                                script=program, expected=expected, summary=actual, **stats))
    return dict(version=version, driver="examples/tasks.py", platform=platform.system(),
                machine=platform.machine(), python=platform.python_version(),
                binary_sha256=sha256(BIN.read_bytes()).hexdigest(),
                questions_sha256=sha256((HERE / "tasks.json").read_bytes()).hexdigest(),
                reference_passes=len(results), model_calls=0, first_try_accuracy=None, generation_tokens=None,
                version_wall_median_ms=median(s["wall_ms"] for s in starts),
                run_wall_median_ms=median(r["wall_ms"] for r in results),
                max_run_rss_mib=max(r["peak_rss_mib"] for r in results),
                version_controls=starts, results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inline", action="store_true", help="pass each public script with run -e")
    args = parser.parse_args()
    data = measure(args.inline)
    if args.inline:
        data["invocation"] = "run -e"
    print(json.dumps(data, ensure_ascii=False, indent=2))
