"""Resume 100 synthetic jobs after 37 replies. No model or network access."""
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile
import time

from independent import BIN, CONTROL, HERE, call, check, encode, fixtures
from leaders import LEADERS, prepare, reference
from replay import MCP
from replay_cost import session
from selection import selected, waiting

MODES = ["snapshot", "recompute", "by_id", "pending"]


def answer(summary):
    frequent, slow = summary["top"][0], summary["top"][-1]
    return (f'{frequent["signature"]} failed {frequent["count"]} times '
            f'({frequent["duration_ms"]} ms). {slow["signature"]} had the highest total '
            f'({slow["duration_ms"]} ms).')


def read_log(data):
    entries = [json.loads(line) for line in data.splitlines()]
    saved = {r["id"]: r["answer"] for r in entries}
    check(len(saved) == len(entries), "duplicate reply")
    return saved


def process(home, mode, *, first=False):
    """All application state comes from the files or a new stdio server."""
    start = time.monotonic()
    log = home / "answers.jsonl"
    client = None
    try:
        if mode == "snapshot":
            raw = (home / "summaries.json").read_bytes()
            prior = b"" if first else log.read_bytes()
            saved = read_log(prior)
            todo = [r for r in json.loads(raw) if r["id"] not in saved]
            file_bytes = len(raw) + len(prior)
            reads = read_bytes = 0
        else:
            raw = (home / "receipts.json").read_bytes()
            file_bytes = len(raw)
            tickets = json.loads(raw)
            client = MCP([BIN, "--home", home])
            initial_id = client.ident
            if first:
                todo = selected(client.tool, tickets[:37])
            elif mode == "pending":
                todo = list(waiting(client.tool, tickets))
            else:
                rows = selected(client.tool, tickets)
                todo = rows if mode == "recompute" else [r for r in rows if r["state"] == "waiting"]
            reads = client.ident - initial_id
            read_bytes = client.request_bytes + client.response_bytes

        if first:
            todo = todo[:37]
        ready = time.monotonic()
        # Materialize the selection to time it separately. Count one local
        # stand-in per summary presented, including any work repeated on restart.
        replies = [(row, answer(row["summary"])) for row in todo]
        fresh = []
        if client is None:
            with log.open("xb" if first else "ab") as f:
                for row, text in replies:
                    f.write(encode(dict(id=row["id"], answer=text)) + b"\n")
                    f.flush()
                    os.fsync(f.fileno())
                    fresh.append(row["id"])
            write_bytes = 0
        else:
            for row, text in replies:
                receipt = client.tool("resolve", id=row["id"], request=row["request"], answer=text)
                check((receipt["id"], receipt["state"]) == (row["id"], "done"), "reply")
                if receipt["committed"]:
                    fresh.append(row["id"])
            write_bytes = client.request_bytes + client.response_bytes - read_bytes
    finally:
        if client is not None:
            client.close()
    end = time.monotonic()
    return dict(called=[r["id"] for r in todo], committed=fresh,
                summary_bytes=sum(len(encode(r["summary"])) for r in todo),
                file_read_bytes=file_bytes, mcp_reads=reads, mcp_read_bytes=read_bytes,
                mcp_reply_bytes=write_bytes, select_ms=round(1000 * (ready - start), 3),
                finish_ms=round(1000 * (end - start), 3))


def measure(home, mode, jobs, files, expected, answers):
    log = home / "answers.jsonl"
    snapshot = mode == "snapshot"
    if snapshot:
        inputs = home / "inputs"
        inputs.mkdir()
        for name, data in files.items():
            (inputs / name).write_bytes(data)
        manifest = home / "manifest.json"
        manifest.write_bytes(encode(jobs))
        sp.check_output([CONTROL, "stream", home, "--leaders"])
        manifest.unlink()
        store = home / "summaries.json"
        check(json.loads(store.read_bytes()) == expected, "snapshot mismatch")
    else:
        args = prepare(home, files)
        _, [batch], _ = session(args, [call("batch", jobs=jobs, script=LEADERS, workers=4)])
        check((batch["created"], batch["errors"], batch["input_scans"], batch["scan_workers"])
              == (100, 0, 100, 4), "batch counters")
        tickets = [dict(id=t["id"], request=t["request"]) for t in batch["items"]]
        check(len(set(t["request"] for t in tickets)) == 100, "request keys")
        (home / "receipts.json").write_bytes(encode(tickets))
        store = home / "jobs.sqlite"
    for name in files:
        (home / "inputs" / name).unlink()

    ids = [j["id"] for j in jobs]
    first = process(home, mode, first=True)
    check(first["called"] == first["committed"] == ids[:37], "first replies")
    before = store.stat().st_size
    journal = log.stat().st_size if snapshot else 0
    # A fresh Python client gets only the strategy and its temporary home.
    result = json.loads(sp.check_output(
        [sys.executable, HERE / "resume.py", "--resume", mode], cwd=home,
        env=dict(os.environ, MICA_BIN=str(BIN))))
    called, fresh = result.pop("called"), result.pop("committed")
    check(sorted(called) == sorted(ids if mode == "recompute" else ids[37:]), "wrong calls")
    check(sorted(fresh) == sorted(ids[37:]), "wrong commits")
    # The four scan workers can finish in different orders. Record file
    # lengths per run rather than assuming identical page layouts.
    sample = dict(select_ms=result.pop("select_ms"), finish_ms=result.pop("finish_ms"),
                  store_at_37=before, store_at_100=store.stat().st_size)
    result.update(simulated_calls=len(called), repeated_calls=len(set(called) & set(ids[:37])),
                  new_commits=len(fresh), duplicate_commits=len(set(fresh) & set(ids[:37])),
                  log_at_37=journal, log_appended=log.stat().st_size - journal if snapshot else 0)

    if snapshot:
        check(read_log(log.read_bytes()) == answers, "saved answers")
    else:
        # Re-deliver the saved text, without generating another reply.
        reads = [call("show", id=k) for k in ids]
        _, rows, _ = session(args, reads)
        for r, t, row in zip(expected, tickets, rows, strict=True):
            check(r["id"] == t["id"] and row == dict(**r, request=t["request"], state="done",
                  answer=answers[r["id"]], expires_at_ms=None), "saved job")
        replay = [call("resolve", **t, answer=r["answer"]) for t, r in zip(tickets, rows)]
        _, receipts, _ = session(args, replay)
        check(receipts == [dict(id=k, state="done", committed=False) for k in ids], "replay")
    return result, sample


def benchmark():
    jobs, files, _ = fixtures()
    expected = [dict(**j, summary=reference(files[j["input"]], "count_and_duration", 2))
                for j in jobs]
    answers = {r["id"]: answer(r["summary"]) for r in expected}
    check(len(set(answers.values())) == 100, "distinct answers")
    orders = [MODES[i:] + MODES[:i] for i in range(len(MODES))]
    methods = {}
    for order in orders:
        for mode in order:
            with tempfile.TemporaryDirectory() as tmp:
                result, sample = measure(Path(tmp), mode, jobs, files, expected, answers)
            record = methods.setdefault(mode, dict(counts=result, runs=[]))
            check(result == record["counts"], "unexpected counters")
            record["runs"].append(sample)
    return dict(driver="examples/resume.py", platform=[platform.system(), platform.machine()],
                binary_sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                               for p in (BIN, CONTROL)},
                jobs=len(jobs), first_commits=37, distinct_answers=len(set(answers.values())),
                answers_sha256=hashlib.sha256(encode(answers)).hexdigest(),
                scope="Single caller, clean restarts. Select includes client file reads and any "
                      "MCP startup. Finish includes selection, simulated calls, replies and close. "
                      "Both exclude Python startup, setup and verification. MCP bytes count tool "
                      "requests and responses. File sizes are logical bytes, not physical I/O.",
                orders=orders, methods=methods)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        print(json.dumps(benchmark(), indent=2))
    elif len(sys.argv) == 3 and sys.argv[1] == "--resume" and sys.argv[2] in MODES:
        print(json.dumps(process(Path.cwd(), sys.argv[2])))
    else:
        raise SystemExit("usage: python3 examples/resume.py")
