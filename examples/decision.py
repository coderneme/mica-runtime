"""Check a build rule change, measuring the three decisions inside each host."""
from io import BytesIO
import json
import platform
from statistics import median
import subprocess as sp
import tempfile
from time import monotonic_ns

from peak_batch import BIN, HERE
from review import SHORT, count_large_js


def stages():
    first, grown = ((HERE / f"{name}.jsonl").read_bytes() for name in ("files", "files-grown"))
    return [(first, 8192, 0), (grown, 8192, 1), (grown, 2048, 2)]


def action(count):
    return "clear" if not count else "review" if count == 1 else "split"


def measure():
    data = stages()
    expected = [action(count) for _, _, count in data]
    result = json.loads(sp.check_output([BIN.parent / "examples" / "decision"]))
    if result["decisions"] != expected:
        raise ValueError("Rust host decisions disagree")
    with tempfile.TemporaryDirectory() as home:
        for raw, limit, want in data:
            rule = SHORT.replace("8192", str(limit))
            report = sp.check_output([BIN, "--home", home, "run", "-e", rule], input=raw)
            if json.loads(report)["matched"] != want:
                raise ValueError("CLI count disagrees")

    # Only the records case starts with the rows already parsed.
    decoded = [list(map(json.loads, BytesIO(raw))) for raw, _, _ in data]
    for turn in range(4):
        for ready in (turn % 2 == 0, turn % 2 != 0):
            times = []
            for (raw, limit, want), records in zip(data, decoded, strict=True):
                start = monotonic_ns()
                rows = records if ready else map(json.loads, BytesIO(raw))
                count = count_large_js(rows, limit)
                outcome = action(count)
                times.append(monotonic_ns() - start)
                if count != want or outcome != action(want):
                    raise ValueError("Python host decision disagrees")
            mode = "python_records" if ready else "python_bytes"
            result["ns"].setdefault(mode, []).append(times)

    result.update(driver="examples/decision.py", platform=[platform.system(), platform.machine()],
                  python=platform.python_version(), mica=sp.check_output([BIN, "--version"], text=True).strip(),
                  model_calls=0, external_actions=0, input_bytes=[len(row[0]) for row in data],
                  limits=[row[1] for row in data], hits=[row[2] for row in data],
                  scope="In each host, from resident bytes or records to decision. "
                        "Each round sums first use, reuse and a rule change. No process startup or file I/O. "
                        "Mica encodes records on every call. Report mode also decodes the result.")
    result["median_total_us"] = {k: median(map(sum, times)) / 1000 for k, times in result["ns"].items()}
    return result


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
