"""Run 100 distinct jobs via eight independent Mica clients on one local store."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic
from benchmark import BIN, fixtures, run

CLIENTS = 8
JOBS = 100


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    with TemporaryDirectory() as td:
        home = Path(td)
        base = [BIN, "--home", home]
        run(*base, "init")
        expected, input_size = fixtures(home, JOBS, 4096)
        jobs = json.loads((home/"manifest.json").read_text())
        barrier = Barrier(CLIENTS)
        def one(idx):
            manifest = home/f"client{idx}.json"
            partition = jobs[idx::CLIENTS]
            manifest.write_text(json.dumps(partition))
            barrier.wait(timeout=15)
            got, metrics = run(*base,"batch",manifest,"--workers","4")
            assert got["errors"] == 0 and got["created"] == len(partition)
            assert 1 <= got["worker_limit"] <= 4
            assert [x["id"] for x in got["items"]] == [j["id"] for j in partition]
            return {"client": idx, "created":got["created"],"workers_granted":got["worker_limit"],**metrics}
        started=monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=CLIENTS) as pool:
            receipts = list(pool.map(one,range(CLIENTS)))
        wall_ms=round(1000*(monotonic()-started),2)
        status,_=run(*base,"status")
        assert status["waiting"] == JOBS and status["scan_capacity"] == 4
        for job, ref in zip(jobs,expected):
            obj=json.loads(sp.check_output([*base,"show",job["id"]],timeout=10))
            assert obj["state"]=="waiting"
            assert {k:obj["summary"][k] for k in ref}==ref
        peak_bound = round(sum(x["peak_rss_mib"] for x in receipts),3)
        print(json.dumps({"clients":CLIENTS,"tasks":JOBS,"platform":sys.platform,
            "arch":platform.machine(),"binary_sha256":hashlib.sha256(BIN.read_bytes()).hexdigest(),
            "rows_per_task":4096,"input_bytes":input_size,"validated_summaries":len(expected),
            "sum_of_client_peak_rss_mib":peak_bound, "batch_wall_ms":wall_ms,
            "scope":"Conservative sum of per-client peak RSS, not a sampled simultaneous peak. Excludes test driver.",
            "status":status, "client_runs":receipts},indent=2))


if __name__=="__main__":
    main()
