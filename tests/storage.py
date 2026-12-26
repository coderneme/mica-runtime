"""Exercise home policies and conservative input reclamation across real processes."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path
import resource
import signal
import sqlite3
import shutil
import subprocess as sp
import sys
import tempfile
import unittest
from acceptance import EXE, EXAMPLE, MCP, ROOT


class Storage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.args = [EXE, "--home", self.home]
        self.cli("init")
        self.inputs = self.home / "inputs"
        self.source = self.inputs / "ci.jsonl"
        shutil.copyfile(EXAMPLE, self.source)
        self.size = self.source.stat().st_size

    def cli(self, *args, code=0):
        p = sp.run([*self.args, *args], capture_output=True, timeout=15)
        self.assertEqual(p.returncode, code, p.stderr.decode())
        return json.loads(p.stdout or p.stderr)

    def session(self):
        server = MCP(self.args)
        self.addCleanup(server.close)
        return server

    def junit(self, name):
        cmd = [sys.executable, ROOT / "scripts/import_junit.py", "--home", self.home, name]
        return sp.run(cmd, input=(ROOT / "examples/junit.xml").read_bytes(),
                      capture_output=True, timeout=10)

    def test_exact_limit_and_recovery_over_budget(self):
        server = self.session()
        self.cli("quota", "--input-bytes", str(self.size))
        job = server.tool("submit", id="prior", input="ci.jsonl")
        # An outside copy can exceed the scan budget. Keep existing work available.
        extra = self.inputs / "other"
        extra.write_bytes(b"a")
        usage = server.tool("status")["storage"]
        self.assertEqual(usage["input_bytes"], self.size + 1)
        self.assertTrue(usage["input_over_budget"])
        with self.assertRaisesRegex(ValueError, "input budget"):
            server.tool("submit", id="new", input="ci.jsonl")
        manifest = self.home / "batch.json"
        manifest.write_text('[{"id":"new","input":"ci.jsonl"}]')
        self.assertIn("input budget", self.cli("batch", manifest, code=1)["error"])
        self.assertEqual(server.tool("pending")["items"][0]["id"], "prior")
        self.assertTrue(server.tool("resolve", id="prior", request=job["request"], answer="ok")["committed"])
        self.assertEqual(self.cli("show", "prior")["answer"], "ok")
        extra.unlink()
        self.assertEqual(self.cli("batch", manifest)["created"], 1)

    def test_invalid_configuration_is_atomic(self):
        initial = self.cli("quota")
        self.assertEqual((initial["input_limit_bytes"], initial["db_limit_pages"]), (268435456, 8192))
        for bad in ("0", "1", "8193"):
            self.cli("quota", "--input-bytes", "1", "--db-pages", bad, code=1)
        self.cli("quota", "--input-bytes", str(2**40 + 1), code=1)
        self.assertEqual(self.cli("quota"), initial)
        self.assertEqual(self.cli("quota", "--input-bytes", "0")["input_limit_bytes"], 0)
        self.assertTrue(self.cli("status")["storage"]["input_over_budget"])
        manifest = self.home / "list.json"
        manifest.write_text('[{"id":"first","input":"ci.jsonl"}]')
        error = self.cli("run", ROOT / "examples/summary.mica", "--manifest", manifest, code=1)
        self.assertIn("input budget", error["error"])

    def test_import_budget_exact_and_partial_cleanup(self):
        self.assertEqual(self.junit("first.jsonl").returncode, 0)
        generated = self.inputs / "first.jsonl"
        required = generated.stat().st_size
        generated.unlink()
        self.cli("quota", "--input-bytes", str(self.size + required - 1))
        failed = self.junit("refused.jsonl")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"input budget", failed.stderr)
        self.assertEqual(list(self.inputs.iterdir()), [self.source])
        self.cli("quota", "--input-bytes", str(self.size + required))
        self.assertEqual(self.junit("accepted.jsonl").returncode, 0)
        self.assertFalse(self.cli("quota")["input_over_budget"])

    def test_concurrent_importers_share_a_budget(self):
        self.assertEqual(self.junit("first.jsonl").returncode, 0)
        staged = self.inputs / "first.jsonl"
        limit = self.size + staged.stat().st_size
        staged.unlink()
        self.cli("quota", "--input-bytes", str(limit))
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.junit, [f"import-{i}.jsonl" for i in range(6)]))
        self.assertEqual(sum(p.returncode == 0 for p in results), 1)
        for p in results:
            if p.returncode:
                self.assertRegex(p.stderr, b"input budget|inputs busy")
        usage = self.cli("quota")
        self.assertEqual((usage["input_bytes"], usage["input_files"]), (limit, 2))

    def test_prune_checks_waiters_bytes_and_replay(self):
        job = self.cli("submit", "keep", "ci.jsonl")
        other = self.cli("submit", "cancel-me", "ci.jsonl")
        self.cli("resolve", "keep", job["request"], "persisted")
        self.assertIn("waiting", self.cli("prune-input", "ci.jsonl", code=1)["error"])
        self.cli("cancel", "cancel-me", other["request"])
        preview = self.cli("prune-input", "ci.jsonl")
        self.assertFalse(preview["removed"])
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.assertEqual(preview["sha256"], digest)
        self.cli("prune-input", "ci.jsonl", "--apply", "bad", code=1)
        self.source.write_bytes(EXAMPLE.read_bytes() * 2)
        self.cli("prune-input", "ci.jsonl", "--apply", digest, code=1)
        self.assertEqual(self.source.stat().st_size, 2 * self.size)
        shutil.copyfile(EXAMPLE, self.source)
        self.cli("quota", "--input-bytes", "0")
        self.assertTrue(self.cli("prune-input", "ci.jsonl", "--apply", digest)["removed"])
        self.assertFalse(self.source.exists())
        self.assertEqual(self.cli("quota")["input_bytes"], 0)
        self.assertEqual(self.cli("show", "keep")["answer"], "persisted")
        self.assertFalse(self.cli("resolve", "keep", job["request"], "persisted")["committed"])
        self.assertEqual(self.cli("show", "cancel-me")["state"], "cancelled")

    def test_prune_rejects_untracked_or_linked_input(self):
        self.cli("prune-input", "ci.jsonl", code=1)
        self.cli("submit", "done", "ci.jsonl", "--script", ROOT / "examples/summary.mica")
        digest = self.cli("prune-input", "ci.jsonl")["sha256"]
        target = self.home / "preserve.jsonl"
        self.source.rename(target)
        self.source.symlink_to(target)
        self.assertEqual(self.cli("quota")["other_input_entries"], 1)
        for name in ["ci.jsonl", "../preserve.jsonl", str(target)]:
            self.cli("prune-input", name, "--apply", digest, code=1)
        self.source.unlink()
        os.link(target, self.source)
        self.cli("prune-input", "ci.jsonl", "--apply", digest, code=1)
        self.assertEqual(target.read_bytes(), EXAMPLE.read_bytes())
        self.assertTrue(self.source.exists())

    def test_maintenance_exclusion_and_live_replies(self):
        job = self.cli("submit", "existing", "ci.jsonl")
        with (self.home / ".inputs.lock").open("r+b") as guard:
            fcntl.flock(guard, fcntl.LOCK_SH)
            self.assertIn("inputs busy", self.cli("quota", "--db-pages", "10", code=1)["error"])
            self.assertIn("inputs busy", self.cli("prune-input", "ci.jsonl", code=1)["error"])
            self.assertIn(b"inputs busy", self.junit("test.jsonl").stderr)
            fcntl.flock(guard, fcntl.LOCK_EX)
            self.assertIn("inputs busy", self.cli("submit", "blocked", "ci.jsonl", code=1)["error"])
            self.assertTrue(self.cli("resolve", "existing", job["request"], "ok")["committed"])
            self.assertEqual(self.cli("status")["done"], 1)

    def test_admin_operations_are_cli_only(self):
        session = self.session()
        names = {t["name"] for t in session.rpc("tools/list", {})["tools"]}
        self.assertEqual(names, {"mica_submit","mica_batch","mica_show","mica_cancel","mica_pending","mica_resolve","mica_status"})
        self.assertEqual(session.tool("status")["storage"]["input_bytes"], self.size)
        self.assertEqual(self.cli("quota")["tracked_bytes"], self.size + self.cli("status")["db_bytes"])

    def test_inflight_journal_is_counted_without_reading_uncommitted_data(self):
        old = self.cli("submit", "known", "ci.jsonl")
        self.cli("resolve", "known", old["request"], "saved")
        db = sqlite3.connect(self.home / "jobs.sqlite")
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE jobs SET answer='pending write' WHERE id='known'")
            journal = (self.home / "jobs.sqlite-journal").stat().st_size
            usage = self.cli("status")["storage"]
            self.assertGreater(journal, 0)
            self.assertEqual(usage["sidecar_bytes"], journal)
            self.assertEqual(usage["tracked_bytes"], usage["db_bytes"] + self.size + journal)
            self.assertEqual(self.cli("show", "known")["answer"], "saved")
        finally:
            db.rollback()
            db.close()
        self.assertEqual(self.cli("quota")["sidecar_bytes"], 0)

    def test_os_file_size_limit_rolls_back_failed_growth(self):
        # Affect only this child. No filesystem is filled and the parent's
        # resource limits and signal handling stay untouched.
        old = self.cli("submit", "old", "ci.jsonl")
        self.cli("resolve", "old", old["request"], "preserved")
        job = self.cli("submit", "later", "ci.jsonl")
        before = self.cli("quota")["db_bytes"]

        def cap_child():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (before, before))

        answer = ["resolve", "later", job["request"], "x" * 4096]
        fail = sp.run([*self.args, *answer], capture_output=True, preexec_fn=cap_child, timeout=10)
        self.assertEqual(fail.returncode, 1, fail.stderr)
        self.assertRegex(json.loads(fail.stderr)["error"].lower(), "disk|i/o|full|file too large")
        self.assertEqual(self.cli("quota")["db_bytes"], before)
        self.assertEqual(self.cli("show", "old")["answer"], "preserved")
        self.assertEqual(self.cli("show", "later")["state"], "waiting")
        db = sqlite3.connect(self.home / "jobs.sqlite")
        try:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        finally:
            db.close()
        self.assertTrue(self.cli(*answer)["committed"])
        self.assertFalse(self.cli(*answer)["committed"])

    def test_full_batch_preserves_successes_then_can_retry(self):
        jobs = [{"id": f"t{i:03}", "input": "ci.jsonl"} for i in range(100)]
        manifest = self.home / "batch.json"
        manifest.write_text(json.dumps(jobs))
        cap = self.cli("quota")["db_pages"]
        self.cli("quota", "--db-pages", str(cap))
        first = self.cli("batch", manifest, code=2)
        self.assertGreater(first["created"], 0)
        self.assertGreater(first["errors"], 0)
        self.assertEqual(first["created"] + first["errors"], len(jobs))
        self.assertTrue(all("full" in x["error"].lower() for x in first["items"] if "error" in x))
        self.assertEqual(self.cli("status")["waiting"], first["created"])
        self.cli("quota", "--db-pages", "8192")
        retry = self.cli("batch", manifest)
        self.assertEqual((retry["created"], retry["errors"]), (first["errors"], 0))
        self.assertEqual(self.cli("status")["waiting"], 100)
        for a, b in zip(first["items"], retry["items"]):
            self.assertEqual(b["created"], "error" in a)
            if "request" in a:
                self.assertEqual(a["request"], b["request"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
