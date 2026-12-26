"""Check whether asking for one more group changes the observable answer."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from check_answer import LIMIT_ROWS, check, evaluation_samples
from contrasts import one_more, run
from question import exercise, load_questions
from short_queries import query
from tasks import answer


def report(folder):
    instructions, tasks = load_questions()
    rows = []
    for task, (question, path) in tasks.items():
        original = path.read_bytes()
        variants = dict(evaluation_samples(task, original))
        handout = exercise(instructions, question, path)
        record = dict(id=task, handout_sha256=sha256(handout).hexdigest(),
                      inputs={name: sha256(data).hexdigest() for name, data in variants.items()})
        rows.append(record)
        source = query(task).rstrip()
        # A named count or a sum narrowed to a single key has no requested top K.
        if "count_value(" in source or task in ("file-filter", "tool-zero"):
            continue
        changed = one_more(source) + "\n"
        checked = check(folder, task, path, changed, verify=True)
        first = checked["first_top_difference"]
        record.update(k=int(source[:-1].rsplit(", ", 1)[1]), first_difference=first)
        if first is None:
            if task not in ("test-time", "test-count"):
                raise ValueError(f"unexplained tie on {task}")
            # Only the test fixture domain has this restriction. JSONL itself is open.
            for data in variants.values():
                if not all(r["status"] in ("passed", "failed", "skipped")
                           for r in map(json.loads, data.splitlines())):
                    raise ValueError("status outside the three-status exercise domain")
            record["equivalent"] = "At most three test statuses"
        if task in LIMIT_ROWS:
            data = variants["limit"]
            actual = run(folder, source, data)
            expected = answer(task, data)
            if first != "limit" or any(actual[k] != v for k, v in expected.items()):
                raise ValueError(task)
            record.update(added=checked["added_rows"], top=checked["differences"]["limit"]["top"])
    return dict(driver="examples/answer_limits.py", model_calls=0, tasks=len(rows),
                inputs=sum(len(r["inputs"]) for r in rows), results=rows)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp)), indent=2))
