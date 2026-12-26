"""Compare the first five counts with a local jq. Only the fixed examples run."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile

from count_filtered import summarize
from filter_cost import cases
from once import timed
from peak_batch import BIN


SELECT = {
    "files.jsonl": 'select(.extension == "js" and .bytes >= 4096) | .path',
    "usage.jsonl": 'select(.stage == "check" and .duration_ms >= 50) | .tool',
    "ci.jsonl": 'select(.status == "failed" and .duration_ms >= 100) | .signature',
}
EXTRA_KEYS = {
    "files.jsonl": ["z.js", "q.js", "k.js", "e.js", "c.js"],
    "usage.jsonl": ["zip", "typecheck", "scan"],
    "ci.jsonl": ["timeout", "retry", "oom", "checkout"],
}


def query(name, groups=False):
    ranked = f"reduce (inputs | {SELECT[name]}) as $key\n" + """  ({}; .[$key] += 1)
| to_entries
| sort_by(-.value, .key)"""
    counts = "map({key, count: .value})"
    if groups:
        return ranked + "\n| {groups: length, top: (.[:5] | " + counts + ")}"
    return ranked + "[:5]\n| " + counts


def variants():
    for name, copies, data, script, args, _ in cases():
        if copies == 256:
            yield name, "repeated", data, script, args
            continue
        yield name, "original", data, script, args
        text, word, number, lower, key = args

        def row(label, value):
            obj = {text: word, number: value, key: label}
            return json.dumps(obj, separators=(",", ":")).encode() + b"\n"

        # Omit the last-ranked key, then restore it. The first five must stay put.
        keys = EXTRA_KEYS[name]
        for label, names in (("five", keys[1:]), ("cutoff", keys)):
            yield name, label, data + b"".join(row(k, int(lower)) for k in names), script, args
        yield name, "no_match", row(keys[0], int(lower) - 1), script, args


def answers(data, args):
    def encode(value):
        return (json.dumps(value, separators=(",", ":")) + "\n").encode()

    full = summarize(BytesIO(data), *args)
    summary = json.loads(full)
    return {"mica": full, "jq": encode(summary["top"]),
            "jq_groups": encode(dict(groups=summary["groups"], top=summary["top"]))}


def commands(home, name, script):
    return {"mica": [BIN, "--home", home, "run", "-e", script],
            "jq": ["jq", "-nc", query(name)]}


def verify(folder, name, variant, data, script, expected):
    checks = commands(folder, name, script)
    checks["jq_groups"] = ["jq", "-nc", query(name, groups=True)]
    for mode, cmd in checks.items():
        if sp.check_output(cmd, input=data) != expected[mode]:
            raise ValueError(f"{mode} output mismatch on {name} {variant}")
    summary = json.loads(expected["mica"])
    return dict(input=name, variant=variant, input_sha256=sha256(data).hexdigest(),
                rows=summary["rows"], matched=summary["matched"], groups=summary["groups"],
                top=summary["top"], stdout_bytes={k: len(v) for k, v in expected.items()})


def measure(folder, name, data, script, expected):
    src = folder / name
    src.write_bytes(data)
    runs = {"mica": [], "jq": []}
    for i in range(4):
        pair = commands(folder / f"run-{i}", name, script)
        for mode in (pair if i % 2 == 0 else reversed(pair)):
            output, stats = timed(pair[mode], src)
            if output != expected[mode]:
                raise ValueError(f"{mode} output mismatch in round {i + 1} on {name}")
            runs[mode].append(stats)
    return runs


def metadata():
    if sys.platform not in ("darwin", "linux"):
        raise RuntimeError("RSS units are defined for macOS and Linux only")
    return dict(driver="examples/jq_rank.py", system=platform.system(), arch=platform.machine(),
                mica=sp.check_output([BIN, "--version"], text=True).strip(),
                mica_sha256=sha256(BIN.read_bytes()).hexdigest(),
                jq=sp.check_output(["jq", "--version"], text=True).strip(),
                scope="Valid rows. Mica prints a full summary. jq prints only the ranked array. "
                      "jq_groups also reports the group count and is checked without timing. "
                      "New commands alternate order, Mica first in round one. "
                      "Launch through normal exit, regular files. No cache flushing or model calls.",
                queries={name: query(name) for name in SELECT},
                with_groups={name: query(name, groups=True) for name in SELECT})


def report():
    result = dict(**metadata(), results=[])
    for name, variant, data, script, args in variants():
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            expected = answers(data, args)
            row = verify(folder / "check", name, variant, data, script, expected)
            if variant in ("original", "repeated"):
                row["runs"] = measure(folder, name, data, script, expected)
            result["results"].append(row)
    return result


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
