"""Submit, restart and resubmit a 100-job manifest using only local CI data."""
import hashlib
import json
import platform
import shutil
import subprocess as sp
import tempfile
from pathlib import Path

from peak_batch import BIN, HERE, run_batch


def measure(binary):
    jobs = [{"id": f"ci-{i:03}", "input": "ci.jsonl"} for i in range(100)]
    tickets = {}
    stages = {}
    for seed, names in [(0, ("first", "replay")), (37, ("mixed",))]:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            args = [binary, "--home", home]
            sp.check_output([*args, "init"])
            shutil.copyfile(HERE / "ci.jsonl", home / "inputs/ci.jsonl")
            path = home / "jobs.json"
            cmd = [*args, "batch", path, "--workers", "1"]
            if seed:
                path.write_text(json.dumps(jobs[:seed]))
                setup = json.loads(sp.check_output(cmd))
                if setup["created"] != seed or setup["errors"]:
                    raise RuntimeError("could not prepare the mixed batch")
            path.write_text(json.dumps(jobs))
            for name in names:
                batch, timing = run_batch(cmd)
                created = len(jobs) - seed
                if (batch["created"], batch["errors"], batch["input_scans"],
                        batch["scan_workers"]) != (created, 0, 1, 1):
                    raise RuntimeError(f"unexpected {name} counters")
                for i, (job, item) in enumerate(zip(jobs, batch["items"], strict=True)):
                    key = tickets.setdefault(job["id"], item["request"])
                    if item != dict(id=job["id"], request=key, state="waiting", created=i >= seed):
                        raise RuntimeError(f"unexpected receipt for {job['id']}")
                pending = json.loads(sp.check_output([*args, "pending"]))["items"]
                if pending != [{"id": k, "request": v} for k, v in tickets.items()]:
                    raise RuntimeError("saved requests changed after restart")
                stages[name] = {"created": created, "input_scans": batch["input_scans"], **timing}
                seed = len(jobs)
    if len(set(tickets.values())) != len(jobs):
        raise RuntimeError("duplicate request IDs")
    return {
        "version": sp.check_output([binary, "--version"], text=True).split()[-1],
        "platform": platform.system() + " " + platform.machine(),
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "jobs": len(jobs), "scan_workers": 1,
        "scope": "One CLI batch from startup to exit. Excludes setup and pending checks.",
        "stages": stages,
    }


if __name__ == "__main__":
    print(json.dumps(measure(BIN), indent=2))
