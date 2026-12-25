"""Reproduce SQLITE_FULL in a private temporary home. Never fill the host disk."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess as sp
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(os.environ.get("MICA_BIN", ROOT / "target/release/mica")).resolve()
sys.path.insert(0, str(ROOT / "examples"))
from replay import MCP


def integrity(home):
    with closing(sqlite3.connect((home / "jobs.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("PRAGMA integrity_check").fetchall()
        assert rows == [("ok",)], rows
        return "ok"


def trial(home):
    args = [BIN, "--home", home]

    def cli(*cmd):
        return json.loads(sp.check_output([*args, *cmd], timeout=20))

    cli("init")
    fixture = home / "inputs" / "ci.jsonl"
    shutil.copyfile(ROOT / "examples/ci.jsonl", fixture)
    manifest = home / "jobs.json"
    manifest.write_text(json.dumps([{"id": f"case-{i:03}", "input": fixture.name} for i in range(100)]))
    jobs = cli("batch", manifest, "--workers", "4")
    assert jobs["created"] == 100 and jobs["errors"] == 0 and jobs["worker_limit"] == 4
    tickets = jobs["items"]
    expected = {t["id"]: ("saved" if i < 37 else "x" * 4096) for i, t in enumerate(tickets)}

    def answer(client, ticket):
        job = ticket["id"]
        return client.tool("resolve", id=job, request=ticket["request"], answer=expected[job])["committed"]

    first = MCP(args)
    try:
        for t in tickets[:37]:
            assert answer(first, t)
        before = first.tool("status")
        assert before["done"] == 37 and before["waiting"] == 63
        cap = before["storage"]["db_pages"]
        assert before["storage"]["db_free_pages"] == 0
        pressure = cli("quota", "--db-pages", str(cap))
        assert pressure["db_limit_pages"] == cap
        assert first.tool("status")["storage"]["db_limit_pages"] == cap
        try:
            answer(first, tickets[37])
        except ValueError as exc:
            message = str(exc)
            assert "full" in message.lower() and "code 13" in message.lower(), message
        else:
            raise AssertionError("expected a real SQLite page allocation failure")
        failed = first.tool("show", id=tickets[37]["id"])
        assert failed["state"] == "waiting" and failed["answer"] is None
        assert first.tool("status")["storage"]["db_pages"] == cap
    finally:
        first.close(crash=True)
    fixture.unlink()
    after_crash = integrity(home)
    second = MCP(args)
    try:
        recovered = second.tool("status")
        assert recovered["done"] == 37 and recovered["waiting"] == 63
        assert recovered["storage"]["db_limit_pages"] == cap
        for t in tickets[:37]:
            assert second.tool("show", id=t["id"])["answer"] == expected[t["id"]]
        restored = cli("quota", "--db-pages", str(before["storage"]["db_limit_pages"]))
        assert restored["db_limit_pages"] > cap
        actual = [t["id"] for t in tickets if answer(second, t)]
        assert actual == [t["id"] for t in tickets[37:]]
        assert not any(answer(second, t) for t in tickets)
        for key, text in expected.items():
            assert second.tool("show", id=key)["answer"] == text
        final = second.tool("status")
        assert final["done"] == 100 and final["waiting"] == 0
    finally:
        second.close()
    return {
        "version": final["version"], "platform": sys.platform, "arch": platform.machine(),
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "scope": "SQLite page limit in a temporary home, with host disk space available",
        "jobs": jobs["created"], "workers": jobs["worker_limit"], "model_calls": 0,
        "storage_at_limit": pressure, "failed_reply_bytes": len(expected[tickets[37]["id"]]),
        "sqlite_error": message, "state_after_failed_write": failed["state"],
        "process_exit": "SIGKILL", "input_removed_before_restart": True,
        "integrity_after_restart": after_crash, "preserved_answers": recovered["done"],
        "pending_after_restart": recovered["waiting"], "committed_on_replay": len(actual),
        "duplicate_commits": len(set(actual) & {t["id"] for t in tickets[:37]}),
        "final_verified_answers": len(expected), "final_storage": final["storage"],
        "integrity_final": integrity(home)
    }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable Python assertions")
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(trial(Path(directory).resolve()), indent=2))
