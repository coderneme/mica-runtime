"""Run the 30 fixed jq answers on the public --vary or --verify inputs."""
import argparse
from hashlib import sha256
import json
import shutil
import subprocess as sp

from check_answer import evaluation_samples, varied_samples
from peak_batch import HERE
from tasks import answer, task_inputs


def query(rows, update, metric, limit=None):
    # Each named count selects a single key. It needs no sort or slice.
    fold = f"reduce ({rows}) as $r ({{}}; {update})"
    order = f"\n| sort_by(-.value, .key)[:{limit}]" if limit else ""
    return fold + "\n| to_entries" + order + f"\n| map({{key, {metric}: .value}})"


# Fixed jq fragments written from the questions. No Mica source or input values enter the code.
QUERIES = {
    "file-size": query('inputs | select(.bytes >= 1024)', '.[$r.extension] += $r.bytes', 'sum', 3),
    "file-grown": query('inputs | select(.bytes >= 1024)', '.[$r.extension] += $r.bytes', 'sum', 1),
    "file-count": query('inputs | select(.bytes >= 1024)', '.[$r.extension] += 1', 'count', 3),
    "file-all": query('inputs', '.[$r.extension] += 1', 'count', 2),
    "file-css": query('inputs | select(.extension == "css" and .bytes >= 1024)', '.[$r.extension] += 1', 'count'),
    "file-empty": query('inputs | select(.path == "main.css")', '.[$r.path] += 1', 'count'),
    "file-paths": query('inputs | select(.extension == "js")', '.[$r.path] += $r.bytes', 'sum', 3),
    "file-filter": query('inputs | select(.extension == "css")', '.[$r.extension] += $r.bytes', 'sum', 1),
    "file-limit": query('inputs | select(.bytes >= 8193)', '.[$r.extension] += 1', 'count', 2),
    "file-exact": query('inputs | select(.extension == "js" and .path == "vendor.js")', '.[$r.path] += 1', 'count'),
    "tool-units": query('inputs | select(.units > 0)', '.[$r.tool] += $r.units', 'sum', 3),
    "tool-net": query('inputs', '.[$r.tool] += $r.units', 'sum', 4),
    "tool-adjust": query('inputs | select(.stage == "adjust")', '.[$r.tool] += $r.units', 'sum', 2),
    "tool-time": query('inputs | select(.duration_ms >= 90)', '.[$r.tool] += $r.units', 'sum', 2),
    "tool-stage": query('inputs', '.[$r.stage] += $r.duration_ms', 'sum', 3),
    "tool-tie": query('inputs', '.[$r.tool] += 1', 'count', 2),
    "tool-check": query('inputs | select(.stage == "check")', '.[$r.tool] += 1', 'count', 3),
    "tool-comma": query('inputs | select(.tool == "format, lint")', '.[$r.tool] += 1', 'count'),
    "tool-long": query('inputs | select(.tool == "test" and .duration_ms >= 50)', '.[$r.tool] += 1', 'count'),
    "tool-zero": query('inputs | select(.tool == "test")', '.[$r.tool] += $r.units', 'sum', 1),
    "test-time": query('inputs | select(.duration_ms >= 0)', '.[$r.status] += $r.duration_ms', 'sum', 3),
    "test-rare": query('inputs | select(.status == "failed")', '.[$r.signature] += $r.duration_ms', 'sum', 2),
    "test-tie": query('inputs', '.[$r.signature] += $r.duration_ms', 'sum', 1),
    "test-count": query('inputs | select(.duration_ms >= 7)', '.[$r.status] += 1', 'count', 3),
    "test-failure": query('inputs | select(.status == "failed")', '.[$r.signature] += 1', 'count', 2),
    "test-publish": query('inputs | select(.status == "skipped" and .signature == "publish")',
                          '.[$r.signature] += 1', 'count'),
    "test-skipped": query('inputs | select(.status == "skipped")', '.[$r.signature] += 1', 'count', 5),
    "test-passed": query('inputs | select(.signature == "auth" and .status == "passed")', '.[$r.status] += 1', 'count'),
    "test-missing": query('inputs | select(.signature == "cart" and .status == "skipped")',
                          '.[$r.signature] += 1', 'count'),
    "test-burst": query('inputs | select(.duration_ms >= 80)', '.[$r.signature] += $r.duration_ms', 'sum', 2),
}


def report(*, verify=False):
    samples = evaluation_samples if verify else varied_samples
    jq = shutil.which("jq")
    if not jq:
        raise SystemExit("This optional comparison needs jq on PATH.")
    version = sp.check_output([jq, "--version"], text=True).strip()
    records = []
    for task, source in task_inputs():
        code = QUERIES[task]
        record = dict(id=task, input=source.name, query=code, top={})
        for label, data in samples(task, source.read_bytes()):
            actual = json.loads(sp.check_output([jq, "-nc", code], input=data))
            if actual != answer(task, data)["top"]:
                raise ValueError(f"{task} ({label}) differs from Python")
            record["top"][label] = actual
            if label == "varied":
                record["added_row"] = json.loads(data.splitlines()[-1])
        records.append(record)
    return dict(driver="examples/jq_tasks.py", jq=version, model_calls=0,
                questions_sha256=sha256((HERE / "tasks.json").read_bytes()).hexdigest(),
                runs=sum(len(r["top"]) for r in records), results=records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="also check the seven ranking limit cases")
    print(json.dumps(report(verify=parser.parse_args().verify), indent=2))
