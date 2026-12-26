"""Checks that independent clients share slots and durable waiting semantics."""
from contextlib import ExitStack
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess as sp
import sys
import tempfile
import time
import unittest
from acceptance import MCP, EXE, EXAMPLE


class Scheduling(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.args = [EXE, "--home", self.home]
        self.cli("init")
        shutil.copyfile(EXAMPLE, self.home/"inputs"/"ci.jsonl")
        self.manifest = self.home / "jobs.json"
        self.manifest.write_text(json.dumps([{"id":f"batch{x}","input":"ci.jsonl"} for x in range(10)]))

    def cli(self,*ops,ok=True):
        result=sp.run([*self.args,*ops], capture_output=True,timeout=15)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr.decode())
        return json.loads(result.stdout if ok else result.stderr)

    def hold(self,stack,n):
        for i in range(n):
            f=stack.enter_context((self.home/f".scan-{i}.lock").open("a+b"))
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)

    def test_partial_slots_and_waiters(self):
        task=self.cli("submit","first","ci.jsonl")
        with ExitStack() as stack:
            self.hold(stack,3)
            result=self.cli("batch",self.manifest)
            self.assertEqual((result["created"],result["worker_limit"]),(10,1))
            f=stack.enter_context((self.home/".scan-3.lock").open("a+b"))
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assertEqual(self.cli("status")["waiting"],11)
            self.assertTrue(self.cli("resolve","first",task["request"],"ok")["committed"])
            denied=self.cli("--slot-wait-ms","0","submit","blocked","ci.jsonl",ok=False)
            self.assertIn("capacity busy",denied["error"])
            self.assertIn("not found",self.cli("show","blocked",ok=False)["error"])
            self.assertIn("capacity busy",self.cli("--slot-wait-ms","20","batch",self.manifest,ok=False)["error"])
            session=MCP([*self.args,"--slot-wait-ms","0"])
            try:
                with self.assertRaisesRegex(ValueError,"capacity busy"):
                    session.tool("submit",id="mcp",input="ci.jsonl")
                self.assertEqual(session.tool("status")["done"],1)
            finally:
                session.close()
        self.assertEqual(self.cli("batch",self.manifest)["worker_limit"],4)

    def test_crash_unlocks(self):
        holder = """import fcntl,sys,time
from pathlib import Path
locks=[(Path(sys.argv[1])/f".scan-{i}.lock").open("a+b") for i in range(4)]
for f in locks: fcntl.flock(f,fcntl.LOCK_EX)
print("ready",flush=True)
time.sleep(15)
"""
        with sp.Popen([sys.executable,"-c",holder,self.home],stdout=sp.PIPE) as child:
            try:
                self.assertEqual(child.stdout.readline(), b"ready\n")
                with sp.Popen([*self.args,"--slot-wait-ms","3000","batch",self.manifest],
                              stdout=sp.PIPE,stderr=sp.PIPE) as queued:
                    time.sleep(.08)
                    self.assertIsNone(queued.poll())
                    child.kill()
                    child.wait(timeout=3)
                    out,err=queued.communicate(timeout=5)
                    self.assertEqual(queued.returncode,0,err)
                    r=json.loads(out)
                    self.assertEqual((r["created"],r["worker_limit"]),(10,4))
            finally:
                if child.poll() is None:
                    child.kill()

    def test_deadline_persistence_replay_and_conflict(self):
        first=self.cli("submit","ttl","ci.jsonl","--ttl-seconds","60")
        second=self.cli("submit","ttl","ci.jsonl","--ttl-seconds","60")
        self.assertFalse(second["created"])
        self.assertEqual(first["expires_at_ms"],second["expires_at_ms"])
        self.assertGreater(first["expires_at_ms"],time.time()*1000)
        self.cli("submit","ttl","ci.jsonl","--ttl-seconds","120",ok=False)
        self.cli("submit","zero","ci.jsonl","--ttl-seconds","0",ok=False)
        self.cli("batch",self.manifest,"--ttl-seconds","604801",ok=False)
        self.assertTrue(self.cli("cancel","ttl",first["request"])["committed"])
        never=self.cli("submit","no-limit","ci.jsonl")
        self.assertIsNone(never["expires_at_ms"])
        self.assertEqual(self.cli("status")["cancelled"],1)

    def test_expired_replies_are_not_accepted(self):
        session=MCP(self.args)
        try:
            item=session.tool("submit",id="expire",input="ci.jsonl",ttl_seconds=1)
            with self.assertRaises(ValueError):
                session.tool("submit",id="bad",input="ci.jsonl",ttl_seconds="20")
        finally:
            session.close()
        time.sleep(1.10)
        rejected=self.cli("resolve","expire",item["request"],"late",ok=False)
        self.assertIn("expired",rejected["error"])
        self.assertEqual(self.cli("show","expire")["state"],"expired")
        self.assertEqual(self.cli("pending")["items"],[])
        self.assertEqual(self.cli("pending","--details"), {"items": [], "next_after": None})
        status=self.cli("status")
        self.assertEqual((status["expired"],status["cancelled"],status["done"]),(1,0,0))
        size = len(json.dumps(item["summary"], separators=(",", ":")).encode())
        self.assertEqual(status["waiting_summary_bytes"], 0)
        self.assertEqual(status["retained_summary_bytes"], size)
        self.assertEqual(status["retained_answer_bytes"], 0)

    def test_migration_race(self):
        old=self.home/"old"
        old.mkdir()
        db=sqlite3.connect(old/"jobs.sqlite")
        db.executescript("""CREATE TABLE jobs(id TEXT PRIMARY KEY, input TEXT NOT NULL,
          request TEXT UNIQUE NOT NULL, state TEXT NOT NULL CHECK(state IN ('waiting','done','cancelled')),
          summary TEXT NOT NULL, answer TEXT, created INTEGER NOT NULL DEFAULT (unixepoch()),
          modified INTEGER NOT NULL DEFAULT (unixepoch()));
          CREATE INDEX states ON jobs(state,id);
          INSERT INTO jobs VALUES('prior','ci.jsonl','old-key','waiting','{"matched":4}',NULL,0,0);
          PRAGMA user_version=1;""")
        db.close()
        def read(_):
            return json.loads(sp.check_output([EXE,"--home",old,"show","prior"],timeout=10))
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for item in pool.map(read, range(8)):
                self.assertEqual(item["request"],"old-key")
                self.assertIsNone(item["expires_at_ms"])
                self.assertEqual(item["summary"]["matched"],4)
        self.assertTrue(json.loads(sp.check_output([EXE,"--home",old,"resolve","prior","old-key","ok"]))["committed"])
        db=sqlite3.connect(old/"jobs.sqlite")
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],3)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
        db.close()

    def test_concurrent_duplicate_batches(self):
        def worker(_):
            return self.cli("batch",self.manifest,"--workers","4")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            receipts=list(pool.map(worker,range(6)))
        self.assertTrue(all(x["errors"]==0 for x in receipts))
        self.assertEqual(sum(x["created"] for x in receipts),10)
        self.assertEqual(self.cli("status")["waiting"],10)


if __name__=="__main__":
    unittest.main(verbosity=2)
