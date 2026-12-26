"""An offline review decision. The input stays with the host."""
from inspect import getsource
import json
from pathlib import Path
import subprocess as sp
import tempfile

from count_filtered import summarize
from peak_batch import BIN, HERE

QUESTION = """Count test calls in the check stage that took at least 50 ms AND cost at least 1 unit.
Both conditions must hold on the same row. Valid JSONL, text tool and stage, integer duration_ms and units.
"""
MICA = """Return just a Mica script. One call per line. Use filters on distinct fields in any order.
jsonl.equals(.field, "text")
jsonl.at_least(.field, minimum)
Finish with jsonl.count_value(.field, "text"). The host reads matched.
"""
PYTHON = "Return just a Python function count(rows) over an iterator of parsed dictionaries.\n"


def count(rows):
    return sum(r["tool"] == "test" and r["stage"] == "check" and
               r["duration_ms"] >= 50 and r["units"] >= 1 for r in rows)


def inputs():
    raw = (HERE / "usage.jsonl").read_bytes()
    moved = raw.replace(b'"units":0,"duration_ms":62', b'"units":5,"duration_ms":62')
    moved = moved.replace(b'"units":5,"duration_ms":40', b'"units":0,"duration_ms":40')
    return raw, moved


def decide(n):
    return "review" if n else "clear"


def trial(home):
    def run(script, raw):
        return sp.check_output([BIN, "--home", home, "run", "-e", script], input=raw)

    # The previous one-bound helper sees identical summaries for both logs.
    def separate(raw):
        return [summarize(raw.splitlines(keepends=True), "stage", "check", field, n, "tool")
                for field, n in [("duration_ms", 50), ("units", 1)]]

    original, moved = inputs()
    reports = separate(original)
    if reports != separate(moved):
        raise ValueError("the pair must agree on both separate reports")
    counts = [next(t["count"] for t in json.loads(r)["top"] if t["key"] == "test") for r in reports]
    script = (HERE / "paid-check.mica").read_text()
    # A correct alternative on these valid inputs hands two fields to a second script.
    first = 'jsonl.equals(.stage, "check")\njsonl.at_least(.duration_ms, 50)\njsonl.select(.tool: text, .units: int)'
    second = 'jsonl.at_least(.units, 1)\njsonl.count_value(.tool, "test")'
    rows = []
    for label, raw, want in (("original", original, 0), ("moved", moved, 1)):
        hits = count(map(json.loads, raw.splitlines()))
        middle = run(first, raw)
        staged = json.loads(run(second, middle))["matched"] if middle else 0
        together = json.loads(run(script, raw))["matched"]
        if (hits, staged, together) != (want, want, want):
            raise ValueError(label)
        rows.append(dict(case=label, input_bytes=len(raw), separate_test_counts=counts,
                         staged_bytes=len(middle), matched=together, decision=decide(together)))

    # A rejected final row must not turn an earlier hit into a decision.
    tail = b'{"stage":"compile","tool":"build","duration_ms":1}\n'
    bad = sp.run([BIN, "--home", home, "run", "-e", script], input=moved + tail, capture_output=True)
    if bad.returncode != 1 or bad.stdout or b"row 9: missing integer field .units" not in bad.stderr:
        raise ValueError("expected a rejection without output")

    manual = {}
    for tool, guide, reply in [("mica", MICA, script), ("python", PYTHON, getsource(count))]:
        # The host has the log. It returns one action to the caller with a newline.
        result = len((rows[0]["decision"] + "\n").encode())
        follow = len(QUESTION.encode()) + len(reply.encode()) + result
        manual[tool] = dict(instructions=len(guide.encode()), answer=len(reply.encode()),
                            host_reply=result, fresh=follow + len(guide.encode()), reused=follow)
    return dict(driver="examples/paid_check.py", cases=rows, rejected_row=9, rejected_stdout_bytes=len(bad.stdout),
                question_bytes=len(QUESTION.encode()), input_sent_bytes=0, manual_bytes=manual,
                model_calls=0, first_try_accuracy=None, generation_tokens=None, retries=None, model_cost=None)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        print(json.dumps(trial(Path(d)), indent=2))
