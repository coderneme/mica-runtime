"""Single-process peak RSS and wall time. Two simple Rust controls vs Mica.
Only use generated fixtures. No LLM is invoked. Unix, Python >= 3.10.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess as sp
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(os.environ.get("MICA_BIN", ROOT/"target/release/mica")).resolve()
CONTROL = Path(os.environ.get("MICA_CONTROL", ROOT/"target/release/examples/control")).resolve()


def run(*cmd):
    # Wait for this process only, avoiding the high-water mark of earlier runs.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        start = time.monotonic()
        proc = sp.Popen(cmd, stdout=out, stderr=err)
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        elapsed = time.monotonic() - start
        err.seek(0)
        if proc.returncode:
            raise RuntimeError(err.read().decode())
        assert usage.ru_maxrss > 0
        rss = usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
        out.seek(0)
        return json.load(out), {"peak_rss_mib": round(rss, 3), "wall_ms": round(elapsed * 1000, 2)}


def fixtures(root, jobs, rows):
    manifest, ref = [], []
    size = 0
    for j in range(jobs):
        name = f"run-{j:03}.jsonl"
        manifest.append({"id": f"t{j:03}", "input": name})
        counts = defaultdict(lambda: [0, 0])
        failed = 0
        file = root/"inputs"/name
        with file.open("w", encoding="ascii") as out:
            for i in range(rows):
                status = "failed" if (i+j) % 23 == 0 else "passed"
                tag = f"test-{(i*13 + j) % 41:02}"
                ms = (i*17 + j) % 1000
                out.write(f'{{"status":"{status}","signature":"{tag}","duration_ms":{ms}}}\n')
                if status == "failed":
                    failed += 1
                    counts[tag][0] += 1
                    counts[tag][1] += ms
        size += file.stat().st_size
        top = sorted(counts, key=lambda k: (-counts[k][0], k))[:5]
        ref.append({"matched":failed,"top":[{"signature":k,"count":counts[k][0],
                      "duration_ms":counts[k][1]} for k in top]})
    (root/"manifest.json").write_text(json.dumps(manifest))
    return ref, size


def measure(root, args, trial):
    base = [BIN, "--home", root]
    run(*base, "init")
    expected, size = fixtures(root, args.jobs, args.rows)
    result = {}
    # Rotate the order. Timings are warm-cache observations on a single host.
    order = ["stream", "retain", "mica"]
    k = trial % len(order)
    for name in order[k:] + order[:k]:
        if name != "mica":
            data, sample = run(CONTROL, name, root)
            assert data == expected, name
        else:
            data, sample = run(*base, "batch", root/"manifest.json", "--workers", "4")
            assert data["errors"] == 0 and data["created"] == args.jobs and data["worker_limit"] == min(args.jobs,4)
            assert sample["peak_rss_mib"] < 256, sample
            status, _ = run(*base, "status")
            assert status["waiting"] == args.jobs and status["max_waiting_summary_bytes"] <= 8192
            sample.update(status)
            for i, ticket in enumerate(data["items"]):
                item = json.loads(sp.check_output([*base, "show", ticket["id"]]))
                assert item["request"] == ticket["request"] and item["state"] == "waiting"
                got = item["summary"]
                assert got["rows"] == args.rows and {k:got[k] for k in ("matched","top")} == expected[i]
        result[name] = sample
    return result, size


def main():
    if not __debug__:
        raise RuntimeError("enable Python assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", type=int, default=100)
    parser.add_argument("--rows", type=int, default=4096)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if not (1<=args.jobs<=100 and 23<=args.rows<=8192 and 1<=args.rounds<=10):
        parser.error("jobs 1..100, rows 23..8192, rounds 1..10")
    samples = []
    for trial in range(args.rounds):
        with tempfile.TemporaryDirectory() as d:
            sample, size = measure(Path(d), args, trial)
        samples.append(sample)
    medians = {name: {key: statistics.median(s[name][key] for s in samples)
                      for key in ("peak_rss_mib", "wall_ms")} for name in samples[0]}
    result = {"platform":sys.platform,"arch":platform.machine(), "params":vars(args),
              "binary_sha256":hashlib.sha256(BIN.read_bytes()).hexdigest(),
              "input_bytes_per_round":size,"validated_summaries_per_mode":args.jobs * args.rounds,
              "model_calls":0, "medians":medians,"rounds":samples}
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
