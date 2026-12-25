"""Verify a v0.2.0 home can be opened in the current build. Only creates synthetic local jobs."""
from contextlib import closing
import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import subprocess as sp
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def compare(old, new, home):
    def run(binary, *ops, ok=True):
        p = sp.run([binary, "--home", home, *ops], capture_output=True, timeout=20)
        assert p.returncode == (0 if ok else 1), p.stderr.decode()
        return json.loads(p.stdout or p.stderr)

    def check():
        with closing(sqlite3.connect((home / "jobs.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            good = db.execute("PRAGMA integrity_check").fetchall()
            assert good == [("ok",)]
            return [db.execute("PRAGMA user_version").fetchone()[0], good[0][0]]

    before_bin, after_bin = [sp.check_output([b, "--version"], text=True).strip() for b in (old,new)]
    version = re.search(r'^version = "([0-9.]+)"$', (ROOT / "Cargo.toml").read_text(), re.M)[1]
    assert before_bin == "mica 0.2.0" and after_bin == f"mica {version}"
    run(old,"init")
    shutil.copyfile(ROOT/"examples/ci.jsonl", home/"inputs/ci.jsonl")
    ids = ("live","done","cancelled","timed")
    for job in ids:
        ttl = ["--ttl-seconds","600"] if job=="timed" else []
        item = run(old,"submit",job,"ci.jsonl",*ttl)
        if job=="done":
            run(old,"resolve",job,item["request"],"preserve me")
        elif job=="cancelled":
            run(old,"cancel",job,item["request"])
    before = [run(old,"show",job) for job in ids]
    version = check()
    after = [run(new,"show",job) for job in ids]
    assert before == after and before[3]["expires_at_ms"] is not None
    assert [entry["state"] for entry in after] == ["waiting","done","cancelled","waiting"]
    assert "incompatible" in run(old,"status",ok=False)["error"]
    for entry in after:
        job = entry["id"]
        ttl = ["--ttl-seconds","600"] if job=="timed" else []
        item = run(new,"submit",job,"ci.jsonl",*ttl)
        assert not item.pop("created") and item == entry
    assert not run(new,"resolve","done",after[1]["request"],"preserve me")["committed"]
    run(new,"resolve","live",after[0]["request"],"new")
    run(new,"cancel","timed",after[3]["request"])
    assert "no matching" in run(new,"prune-input","ci.jsonl",ok=False)["error"]
    assert (home/"inputs/ci.jsonl").is_file()
    after_version = check()
    assert version[0]==2 and after_version[0]==3
    return {"platform":sys.platform, "arch":platform.machine(), "old":before_bin, "new":after_bin,
            "binary_sha256":hashlib.sha256(new.read_bytes()).hexdigest(),
            "previous_sha256":hashlib.sha256(old.read_bytes()).hexdigest(),
            "previous_format_integrity":version, "current_format_integrity":after_version,
            "states":[entry["state"] for entry in after], "requests_reused":len(after),
            "all_fields_preserved":before==after, "existing_reply_deduplicated":True,
            "deadline_preserved":True, "prune_refused_unknown_digest":True, "older_binary_refused":True}


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(compare(args.previous.resolve(),args.current.resolve(),Path(temp).resolve()),indent=2))
