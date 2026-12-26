"""Check short JSONL queries against the Python answers on every fixed variant."""
import json
from pathlib import Path
import tempfile

from check_answer import check
from tasks import SOLUTIONS, cases


def query(task):
    """Render the two known reference calls. Only the first comma marks the stream."""
    where, operation, _ = SOLUTIONS[task]
    lines = []
    for call in (where, operation):
        if call:
            name, args = call.split("(", 1)
            stream, fields = args.split(", ", 1)
            if stream not in ("rows", "selected"):
                raise ValueError(task)
            lines.append(f"jsonl.{name}({fields}\n")
    return "".join(lines)


def report(folder):
    results = []
    for task, source, full, _ in cases():
        short = query(task)
        checks = check(folder, task, source, short, vary=True)["differences"]
        if any(checks.values()):
            raise ValueError((task, checks))
        results.append(dict(id=task, input=source.name, script=short, verified=list(checks),
                            full_bytes=len(full.encode()), short_bytes=len(short.encode())))
    return dict(driver="examples/short_queries.py", model_calls=0, generation_tokens=None,
                first_try_accuracy=None, checks=sum(len(r["verified"]) for r in results),
                full_bytes=sum(r["full_bytes"] for r in results),
                short_bytes=sum(r["short_bytes"] for r in results), results=results)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp)), indent=2))
