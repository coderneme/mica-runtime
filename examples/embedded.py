"""Compare existing hosts on identical, resident JSONL. Build --example embedded first."""
from hashlib import sha256
from io import BytesIO
import json
import platform
from statistics import median
import subprocess as sp
import tempfile
import time

from handoff import cases, line
from peak_batch import BIN, HERE
from project_rows import FIELDS
from select_rows import SCRIPTS, encode

EXAMPLE = BIN.parent / "examples" / "embedded"


def report():
    # This child measures its own calls. No process startup or IPC enters either timer.
    records = sp.check_output([EXAMPLE]).splitlines()
    inputs = [(k, copies) for k in FIELDS for copies in (1, 256)]
    results = []
    with tempfile.TemporaryDirectory() as home:
        for (kind, copies), record in zip(inputs, records, strict=True):
            item = json.loads(record)
            if (item["input"], item["copies"]) != (kind, copies):
                raise ValueError("wrong input order")
            _, data, expected = next(cases(kind))
            data *= copies
            want = b"".join(line(row) for row in expected) * copies
            cmd = [BIN, "--home", home, "run", HERE / SCRIPTS[kind]]
            if item.pop("output").encode() != want or sp.check_output(cmd, input=data) != want:
                raise ValueError("embedded, CLI or fixture mismatch")
            times = item["ns"]
            times["python"] = []
            for _ in range(4):
                src = BytesIO(data)
                start = time.monotonic_ns()
                actual = encode(src, FIELDS[kind])
                elapsed = time.monotonic_ns() - start
                if actual != want:
                    raise ValueError("wrong Python result")
                times["python"].append(elapsed)
            results.append(dict(**item, input_bytes=len(data), output_bytes=len(want),
                                output_sha256=sha256(want).hexdigest(),
                                median_us={k: median(v)/1000 for k, v in times.items()}))
    return dict(driver="examples/embedded.py", platform=[platform.system(), platform.machine()],
                python=platform.python_version(), version=sp.check_output([BIN, "--version"], text=True).strip(),
                example_sha256=sha256(EXAMPLE.read_bytes()).hexdigest(), model_calls=0,
                scope="Resident input bytes to encoded JSONL, four runs each. Rust rotates compile plus run, "
                      "reused program and a typed function. Python calls the existing function separately. "
                      "No disk, startup, subprocess transfer or host checks in the intervals.", results=results)


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
