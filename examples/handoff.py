"""Exercise a local receiver on tiny fixed streams. No external actions or model calls."""
import argparse
import json
from pathlib import Path
import subprocess as sp
import sys
import tempfile

from peak_batch import BIN, HERE
from project_rows import FIELDS

# Expected rows are specified independently, in input order.
EXPECTED = {
    "files": [("app.js", 4096), ("app.css", 1024), ("vendor.js", 2048), ("app.js.map", 8192)],
    "usage": [("build", 130), ("lint", 90), ("build", 70), ("test", 62), ("format, lint", 90)],
}


def cases(kind):
    key, number, minimum = FIELDS[kind]
    raw = (HERE / f"{kind}.jsonl").read_bytes()
    rows = raw.splitlines(keepends=True)
    first = rows[0]
    wanted = [dict(zip((key, number), pair)) for pair in EXPECTED[kind]]
    yield "original", raw, wanted
    yield "reverse", b"".join(reversed(rows)), wanted[::-1]
    yield "repeat", raw + first, wanted + wanted[:1]
    yield "empty", line({key: "a", number: minimum-1}), []
    edge = {key: "a, b", number: minimum}
    yield "edge", line(edge), [edge]
    # A row below the threshold still needs the selected text field.
    for label, bad in [
        ("missing", {number: minimum-1}),
        ("text", {key: "a", number: str(minimum)}),
        ("fraction", {key: "a", number: minimum+0.5}),
        ("boolean", {key: "a", number: True}),
    ]:
        yield label, first + line(bad) + first, None


def line(row):
    return (json.dumps(row, separators=(",", ":")) + "\n").encode()


def receive(result, expected, *, diagnostic=None):
    # Buffer only these fixtures. A failed producer never publishes its prefix.
    if result.returncode:
        if expected is not None or not diagnostic or diagnostic not in result.stderr:
            raise ValueError("unexpected producer error")
        return dict(rejected=True, delivered=0, discarded_lines=len(result.stdout.splitlines()))
    actual = [json.loads(row) for row in result.stdout.splitlines()]
    # Row order matters. Object field order and whitespace do not.
    if expected is None or actual != expected or any(
            type(row[key]) is not type(value)
            for row, want in zip(actual, expected) for key, value in want.items()):
        raise ValueError("unexpected success, fields, types, order or multiplicity")
    return dict(rejected=False, delivered=len(expected))


def producers(kind):
    key, number, minimum = FIELDS[kind]
    python = [sys.executable, "-S", "-B", HERE / "project_rows.py", kind]
    # These names and bounds come from FIELDS, never from an input row.
    select = f"select(.{number} >= {minimum}) | {{{key},{number}}}"
    typed = (f'inputs | if (.{key}|type) == "string" and (.{number}|type) == "number" '
             f'and (.{number}|floor) == .{number} then {select} else error("bad fields") end')
    return python, select, typed


def report(home, with_jq=False):
    records = []
    for kind, (key, number, minimum) in FIELDS.items():
        script = f"jsonl.at_least(.{number}, {minimum})\njsonl.sum_by(.{key}, .{number}, 20)"
        cmd = [BIN, "--home", home, "run", "-e", script]
        python, select, typed = producers(kind)
        summaries = {}
        for label, data, expected in cases(kind):
            record = dict(source=kind, case=label, expected=expected)
            result = sp.run(python, input=data, capture_output=True)
            record["python"] = receive(result, expected, diagnostic=b"expected text and integer fields")
            if with_jq:
                strict = sp.run(["jq", "-nc", typed], input=data, capture_output=True)
                record["jq_checked"] = receive(strict, expected, diagnostic=b"bad fields")
                if expected is not None:
                    direct = sp.run(["jq", "-c", select], input=data, capture_output=True)
                    record["jq"] = receive(direct, expected)
            proc = sp.run(cmd, input=data, capture_output=True)
            if expected is None:
                if proc.returncode != 1 or proc.stdout or b"invalid record at row 2" not in proc.stderr:
                    raise ValueError("expected a rejected row without a summary")
                record["mica"] = dict(rejected=True, discarded_lines=0)
            else:
                proc.check_returncode()
                summaries[label] = proc.stdout
                report_row = json.loads(proc.stdout)
                record["mica"] = dict(rejected=False, matched=report_row["matched"],
                                      groups=report_row["groups"], top=report_row["top"])
                if report_row["matched"] != len(expected):
                    raise ValueError("incorrect number of selected rows")
            records.append(record)
        if summaries["original"] != summaries["reverse"]:
            raise ValueError("ranking changed with input order")
    result = dict(driver="examples/handoff.py", model_calls=0, same_summary_on_reverse=list(FIELDS),
                  results=records)
    if with_jq:
        result["jq_version"] = sp.check_output(["jq", "--version"], text=True).strip()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jq", action="store_true", help="also run fixed local jq comparisons")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp), parser.parse_args().jq), indent=2))
