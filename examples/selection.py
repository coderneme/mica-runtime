"""Read selected batch receipts from a mixed home over MCP stdio."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile

from independent import BIN, call, check, encode, fixtures
from replay_cost import session


def _requests(receipts):
    wanted = {t["id"]: t["request"] for t in receipts}
    check(len(wanted) == len(receipts), "duplicate job ID")
    return wanted


def _waiting(tool, wanted):
    after, last = "", max(wanted, default="")
    while after < last:
        page = tool("pending", details=True, **({"after": after} if after else {}))
        cursor = page["next_after"]
        if cursor is not None:
            check(page["items"] and cursor == page["items"][-1]["id"] and cursor > after,
                  "invalid cursor")
        # The cursor is a job ID. The caller can settle the last row of a
        # page before we ask for the next one.
        for row in page["items"]:
            key = row["id"]
            if key in wanted:
                check(row["request"] == wanted[key], "receipt mismatch")
                check(row["state"] == "waiting", "unexpected pending state")
                yield row
        if cursor is None:
            return
        after = cursor


def waiting(tool, receipts):
    """Yield only matching pending jobs, in ID order. A read does not claim a job."""
    return _waiting(tool, _requests(receipts))


def selected(tool, receipts, *, paged=False):
    """Return every requested job, including terminal jobs, in receipt order."""
    wanted = _requests(receipts)
    found = {r["id"]: r for r in _waiting(tool, wanted)} if paged else {}

    rows = []
    for key, request in wanted.items():
        row = found.get(key)
        if row is None:
            row = tool("show", id=key)
            check((row["id"], row["request"]) == (key, request), "receipt mismatch")
        rows.append(row)
    return rows


def prepare(binary, home):
    args = [binary, "--home", home]
    jobs, files, summaries = fixtures()
    sp.check_output([*args, "init"])
    for name, raw in files.items():
        (home / "inputs" / name).write_bytes(raw)
    _, [batch], _ = session(args, [call("batch", jobs=jobs, workers=4)])
    check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
          == (100, 0, 100, 4), "batch counters")
    receipts = batch["items"]
    rows = []
    for job, ticket in zip(jobs, receipts, strict=True):
        key, request = job["id"], ticket["request"]
        check(ticket == dict(id=key, request=request, state="waiting", created=True), key)
        rows.append(dict(**job, request=request, summary=summaries[key], state="waiting",
                         answer=None, expires_at_ms=None))
    a, b = rows[1], rows[6]
    a.update(state="done", answer="saved reply for " + a["id"])
    b.update(state="cancelled")
    _, settled, _ = session(args, [
        call("resolve", id=a["id"], request=a["request"], answer=a["answer"]),
        call("cancel", id=b["id"], request=b["request"]),
    ])
    check(settled == [dict(id=r["id"], state=r["state"], committed=True) for r in (a, b)],
          "state transitions")
    return args, receipts, rows


def measure(home, binaries):
    args, receipts, expected = prepare(binaries[0], home)
    # Discover actual cursors before timing. This fixture stays unchanged.
    pages, reference = [], []

    def record(name, **kwargs):
        request = call(name, **kwargs)
        _, [result], _ = session(args, [request])
        pages.append(request)
        reference.append(result)
        return result

    check(selected(record, receipts, paged=True) == expected, "paged recovery")
    waiting = [r for r in reference if "items" in r]
    check([r for p in waiting for r in p["items"]] ==
          sorted((r for r in expected if r["state"] == "waiting"), key=lambda r: r["id"]),
          "waiting set")
    check(all(len(encode(p["items"])) <= 24 * 1024 for p in waiting), "page size")
    sizes = (1, 10, 50, 80, 100)
    requests = {str(n): [call("show", id=t["id"]) for t in receipts[:n]] for n in sizes}
    requests["pages"] = pages

    def verify(mode, results):
        if mode == "pages":
            check(results == reference, "pages, cursors or fallback replies changed")
        for count in (sizes[1:] if mode == "pages" else [int(mode)]):
            stream = iter(zip(requests[mode], results, strict=True))

            def replay(name, **kwargs):
                request, result = next(stream)
                check(call(name, **kwargs) == request, "unexpected request")
                return result

            # The four nontrivial subsets all reach the last page and include
            # both terminal jobs. They use exactly the same five requests.
            rows = selected(replay, receipts[:count], paged=mode == "pages")
            check(rows == expected[:count] and next(stream, None) is None, mode)

    versions = {b: sp.check_output([b, "--version"], text=True).split()[-1] for b in binaries}
    check(len(set(versions.values())) == len(binaries), "use distinct builds")
    modes = list(requests)
    samples = {key: {"calls": len(req), "versions": {}} for key, req in requests.items()}
    for i in range(len(modes)):
        for mode in modes[i:] + modes[:i]:
            for binary in binaries if i % 2 == 0 else reversed(binaries):
                version, replies, stats = session([binary, "--home", home], requests[mode], wire=True)
                check(version == versions[binary], "unexpected version")
                verify(mode, replies)
                samples[mode]["versions"].setdefault(version, []).append(stats)
    return {
        "driver": "examples/selection.py", "platform": platform.system() + " " + platform.machine(),
        "binary_sha256": {v: hashlib.sha256(b.read_bytes()).hexdigest() for b, v in versions.items()},
        "receipts_sha256": hashlib.sha256(encode(receipts)).hexdigest(),
        "jobs": len(receipts), "waiting": sum(len(p["items"]) for p in waiting),
        "page_sizes": [len(p["items"]) for p in waiting],
        "fallback_ids": [r["id"] for r in reference if "state" in r],
        "paged_checks": list(sizes[1:]), "rounds": len(modes), "samples": samples,
        "order": "Rotate methods left each round and reverse binary order on alternate rounds.",
        "scope": "One prepared MCP stdio session per sample, startup through EOF with initialization. Excludes setup, cursor discovery, Python, client latency, verification and tool discovery. No model calls.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="Optional local v0.8.0 binary")
    options = parser.parse_args()
    builds = [options.baseline.resolve(), BIN] if options.baseline else [BIN]
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(measure(Path(directory), builds), indent=2))
