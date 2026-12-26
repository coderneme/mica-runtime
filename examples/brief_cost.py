"""Count UTF-8 bytes for two hand-written exchanges. Only run fixed local examples."""
from io import BytesIO
import json
from pathlib import Path
import subprocess as sp
import tempfile

from brief import GUIDE, TOOLS, body, header
from check_answer import evaluation_samples
from once import PYTHON
from peak_batch import BIN
from question import GUIDE as ORIGINAL, exercise, load_questions
from short_queries import query
from sum_cost import ARGS, cases, encode
from sum_three import rank
from tasks import answer

HELPER = """Return only [key field name, amount field name, integer minimum] as JSON.
The host sums amounts at or above the minimum by key and returns the top three."""
TASKS = ("file-size", "tool-units")


def scripts(task):
    # Only these two fixed triples enter the source. Never use prompt or row text.
    key, amount, minimum = ARGS[task]
    jq = (f"map(select(.{amount} >= {minimum})) | group_by(.{key})\n"
          f"| map({{key: .[0].{key}, sum: map(.{amount}) | add}}) | sort_by(-.sum, .key)[:3]\n")
    python = f'''import json, sys
s = {{}}
for r in map(json.loads, sys.stdin):
    k, n = r["{key}"], r["{amount}"]
    if n >= {minimum}:
        s[k] = s.get(k, 0) + n
print(json.dumps([dict(key=k, sum=s[k]) for k in sorted(s, key=lambda k: (-s[k], k))[:3]]))
'''
    return dict(mica=query(task), jq=jq, python=python,
                function=encode([key, amount, int(minimum)]).decode())


def receive(raw, expected):
    rows = json.loads(raw)
    if rows != expected or any(type(r["sum"]) is not int for r in rows):
        raise ValueError("wrong ranking, fields or types")


def repair(cmd, data, expected):
    good = cmd[-1]
    bad = good.replace(", .bytes, 3)", ", .byte, 3)")
    proc = sp.run([*cmd[:-1], bad], input=data, capture_output=True)
    if proc.returncode != 1 or proc.stdout or b"missing sum field .byte" not in proc.stderr:
        raise ValueError("expected the documented missing field error")
    receive(sp.check_output(cmd, input=data), expected)
    # As in the scoring rules, only send the category back. Keep stderr local.
    return dict(first=bad, first_bytes=len(bad.encode()), stderr_bytes=len(proc.stderr),
                feedback="invalid\n", correction_bytes=len(good.encode()))


def report(home, *, with_jq=False):
    instructions, questions = load_questions()
    tools = dict(TOOLS, function=HELPER)
    rows = []
    for task in TASKS:
        prompt, path = questions[task]
        data = path.read_bytes()
        inputs = dict(evaluation_samples(task, data))
        inputs.update((tag, raw) for k, tag, raw in cases() if k == task and tag in ("tie", "below"))
        source = scripts(task)
        cmds = dict(mica=[BIN, "--home", home, "run", "--top-only", "-e", source["mica"]],
                    python=[*PYTHON, "-c", source["python"]])
        if with_jq:
            cmds["jq"] = ["jq", "-sc", source["jq"]]
        for raw in inputs.values():
            expected = answer(task, raw)["top"]
            for cmd in cmds.values():
                receive(sp.check_output(cmd, input=raw), expected)
            receive(rank(BytesIO(raw), *json.loads(source["function"])), expected)

        question = body(prompt, data)
        # All verified results share one compact host encoding, regardless of whitespace.
        top = answer(task, data)["top"]
        result_bytes = len(encode(top))
        row = dict(id=task, checks=list(inputs), question_bytes=len(question)-len(data),
                   input_bytes=len(data), result_bytes=result_bytes,
                   original_handout_bytes=len(exercise(instructions, prompt, path)), exchanges={})
        for tool in [*cmds, "function"]:
            intro = len(header(tools[tool]))
            reply = len(source[tool].encode())
            follow = len(question) + reply + result_bytes
            row["exchanges"][tool] = dict(header=intro, answer=reply, fresh=intro+follow, follow_up=follow)
        if task == "file-size":
            row["repair"] = repair(cmds["mica"], data, top)
        rows.append(row)
    return dict(driver="examples/brief_cost.py", model_calls=0, generation_tokens=None,
                first_try_accuracy=None, original_guide_bytes=len(ORIGINAL.encode()),
                short_guide_bytes=len(GUIDE.encode()), tasks=rows)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp), with_jq=True), indent=2))
