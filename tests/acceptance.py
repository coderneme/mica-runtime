"""Offline end-to-end checks against the real CLI, socket and stdio MCP transport."""
import concurrent.futures
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXE = Path(os.environ.get("MICA_BIN", ROOT / "target/release/mica")).resolve()
EXAMPLE = ROOT / "examples/ci.jsonl"


sys.path.insert(0, str(ROOT / "examples"))
from replay import MCP, frame


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.args = [EXE, "--home", self.home]
        self.cli("init")
        self.inputs = self.home / "inputs"
        self.fixture = self.inputs / "ci.jsonl"
        shutil.copyfile(EXAMPLE, self.fixture)

    def cli(self, *args, code=0):
        p = sp.run([*self.args, *args], capture_output=True, timeout=15)
        self.assertEqual(p.returncode, code, p.stderr.decode())
        return json.loads(p.stdout or p.stderr)

    def test_paths_size_and_types(self):
        (self.inputs / "link.jsonl").symlink_to(self.fixture)
        (self.inputs / "invalid.jsonl").write_text("bad JSON\n")
        (self.inputs / "big.jsonl").write_bytes(b"x" * 16385)
        (self.inputs / "empty.jsonl").write_bytes(b"")
        for name in ("../ci.jsonl", "/tmp/a.jsonl", "link.jsonl", "big.jsonl",
                     "empty.jsonl", "invalid.jsonl", "not.txt"):
            self.assertIn("error", self.cli("submit", "demo", name, code=1))
        self.assertEqual(self.cli("status")["waiting"], 0)

    def test_sync_and_no_failures(self):
        result = self.cli("submit", "s", "ci.jsonl", "--script", ROOT / "examples/summary.mica")
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["summary"]["top"][0]["signature"], "db-unavailable")
        self.fixture.write_text('{"status":"passed","signature":"unit","duration_ms":1}\n')
        self.assertEqual(self.cli("submit", "passed", "ci.jsonl")["state"], "done")

    def test_retained_bytes(self):
        session = MCP(self.args)
        self.addCleanup(session.close)

        def check(waiting, summaries, answers=0):
            status = session.tool("status")
            self.assertEqual(status, self.cli("status"))
            self.assertEqual(status["waiting_summary_bytes"], sum(waiting))
            self.assertEqual(status["max_waiting_summary_bytes"], max(waiting, default=0))
            self.assertEqual(status["retained_summary_bytes"], sum(summaries))
            self.assertEqual(status["retained_answer_bytes"], answers)

        def size(item):
            return len(json.dumps(item["summary"], ensure_ascii=False, separators=(",", ":")).encode())

        check([], [])
        first = self.cli("submit", "first", "ci.jsonl")
        self.fixture.write_text('{"status":"failed","signature":"库存","duration_ms":12}\n')
        second = session.tool("submit", id="second", input="ci.jsonl")
        local = self.cli("submit", "local", "ci.jsonl", "--script", ROOT / "examples/summary.mica")
        sizes = list(map(size, [first, second, local]))
        check(sizes[:2], sizes)
        self.cli("cancel", "first", first["request"])
        check([sizes[1]], sizes)
        answer = '检查 "库存"\n完成'
        for expected in (True, False):
            result = session.tool("resolve", id="second", request=second["request"], answer=answer)
            self.assertEqual(result["committed"], expected)
            check([], sizes, len(answer.encode()))

    def test_duration_filter(self):
        fixture = ROOT / "examples/latency.jsonl"
        shutil.copyfile(fixture, self.inputs / fixture.name)
        script = ROOT / "examples/latency.mica"
        source = script.read_text()
        job = self.cli("submit", "slow", fixture.name, "--script", script)
        self.assertTrue(job.pop("created"))
        self.assertEqual(job["state"], "waiting")
        summary = job["summary"]
        self.assertEqual(summary["min_duration_ms"], 80)
        self.assertEqual(summary["top"], [
            {"signature": "cart", "count": 2, "duration_ms": 170},
            {"signature": "auth", "count": 1, "duration_ms": 90},
        ])
        session = MCP(self.args)
        self.addCleanup(session.close)
        retry = session.tool("submit", id="slow", input=fixture.name, script=source)
        self.assertFalse(retry.pop("created"))
        self.assertEqual(retry, job)
        # A different threshold changes the program even with the same matching rows.
        with self.assertRaisesRegex(ValueError, "different input or program"):
            session.tool("submit", id="slow", input=fixture.name, script=source.replace("80", "79"))
        quiet = session.tool("submit", id="quiet", input=fixture.name, script=source.replace("80", "91"))
        self.assertEqual((quiet["state"], quiet["summary"]["matched"]), ("done", 0))
        self.assertEqual(quiet["summary"]["min_duration_ms"], 91)
        (self.inputs / fixture.name).unlink()
        self.assertEqual(session.tool("pending", details=True)["items"], [job])
        self.assertTrue(session.tool("resolve", id="slow", request=job["request"], answer="cart")["committed"])
        self.assertFalse(self.cli("resolve", "slow", job["request"], "cart")["committed"])
        self.assertEqual(self.cli("show", "slow")["summary"], summary)

    def test_failure_rate(self):
        script = ROOT / "examples/rate.mica"
        wait = script.read_text().replace("return report(run, rates)",
            "reply = await llm.analyze(rates)\nreturn report(run, rates, reply)")
        session = MCP(self.args)
        self.addCleanup(session.close)
        for passed, leader in [("auth", "cart"), ("cart", "auth")]:
            name = passed + "-passed.jsonl"
            shutil.copyfile(ROOT / "examples" / name, self.inputs / name)
            local = self.cli("submit", passed, name, "--script", script)
            self.assertEqual(local["state"], "done")
            summary = local["summary"]
            self.assertEqual(summary["order"], "failure_rate")
            self.assertEqual((summary["rows"], summary["matched"], summary["groups"]), (8, 4, 2))
            self.assertEqual(summary["top"], [
                {"signature": leader, "count": 2, "attempts": 2, "duration_ms": 80},
                {"signature": passed, "count": 2, "attempts": 4, "duration_ms": 80},
            ])
            job = session.tool("submit", id=passed + "-wait", input=name, script=wait)
            self.assertEqual(job["state"], "waiting")
            self.assertEqual(job["summary"], summary)
            self.assertFalse(session.tool("submit", id=job["id"], input=name, script=wait)["created"])
            (self.inputs / name).unlink()
            self.assertEqual(self.cli("show", job["id"])["summary"], summary)
        self.fixture.write_text('{"status":"passed","signature":"ok","duration_ms":1}\n')
        clean = session.tool("submit", id="clean", input=self.fixture.name, script=wait)
        self.assertEqual((clean["state"], clean["summary"]["top"]), ("done", []))
        self.assertEqual([j["id"] for j in session.tool("pending", details=True)["items"]],
                         ["auth-wait", "cart-wait"])

    def test_run_stdout(self):
        home = self.home / "short"
        example = ROOT / "examples/files.jsonl"
        script = ROOT / "examples/files.mica"
        shutil.copyfile(example, self.inputs / example.name)
        expected = self.cli("submit", "files", example.name, "--script", script)["summary"]
        data = example.read_bytes()
        command = [EXE, "run", script, "--home", home]
        for payload in (data, data.rstrip(b"\n")):
            result = sp.run(command, input=payload, capture_output=True, check=True)
            self.assertEqual(result.stderr, b"")
            self.assertEqual(len(result.stdout.splitlines()), 1)
            self.assertEqual(json.loads(result.stdout), dict(expected, input_bytes=len(payload)))
            self.assertEqual({p.name: p.stat().st_size for p in home.iterdir()},
                             {f".scan-{i}.lock": 0 for i in range(4)})

        # Reuse an active home without changing a pending job or adding an input.
        waiting = self.cli("submit", "review", self.fixture.name)
        db = self.home / "jobs.sqlite"
        before = db.read_bytes()
        source = ROOT / "examples/summary.mica"
        value = sp.check_output([*self.args, "run", source], input=self.fixture.read_bytes())
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(self.cli("show", "review")["request"], waiting["request"])
        self.assertEqual(self.cli("status")["waiting"], 1)
        stored = self.cli("submit", "rank", self.fixture.name, "--script", source)
        self.assertEqual(json.loads(value), stored["summary"])

    def test_manifest_ownership(self):
        root = self.home / "short"
        inputs = root / "inputs"
        inputs.mkdir(parents=True)
        script = ROOT / "examples/files.mica"
        data = (ROOT / "examples/files.jsonl").read_bytes()
        (inputs / "a.jsonl").write_bytes(data)
        (inputs / "b.jsonl").write_bytes(data.replace(b'"js"', b'"rust"'))
        jobs = [dict(id="z", input="b.jsonl"), dict(id="a", input="a.jsonl"),
                dict(id="m", input="b.jsonl")]
        path = root / "jobs.json"
        path.write_text(json.dumps(jobs))
        expected = []
        for job in jobs:
            raw = sp.check_output([*self.args, "run", script], input=(inputs / job["input"]).read_bytes())
            expected.append(dict(**job, summary=json.loads(raw)))
        result = sp.check_output([EXE, "--home", root, "run", script, "--manifest", path])
        inline = sp.check_output([EXE, "--home", root, "run", "-e", script.read_text(), "--manifest", path])
        self.assertEqual(inline, result)
        self.assertEqual(json.loads(result), dict(input_scans=2, items=expected))
        self.assertFalse((root / "jobs.sqlite").exists())
        self.assertEqual([r["summary"]["top"][0]["key"] for r in expected], ["rust", "js", "rust"])

        # A label in a transient report is local to this invocation.
        pending = self.cli("submit", "z", self.fixture.name)
        for name in ("a.jsonl", "b.jsonl"):
            shutil.copyfile(inputs / name, self.inputs / name)
        db = self.home / "jobs.sqlite"
        before = db.read_bytes()
        self.assertEqual(self.cli("run", script, "--manifest", path), json.loads(result))
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(self.cli("pending")["items"], [dict(id="z", request=pending["request"])])

    def test_manifest_all_or_nothing(self):
        path = self.home / "list.json"
        script = ROOT / "examples/summary.mica"
        good = dict(id="one", input=self.fixture.name)
        bad = dict(id="two", input="z.jsonl")
        (self.inputs / bad["input"]).write_text('{"status":"passed"}\n')
        for source, jobs, text in (
            (script, [good, bad], "job two"),
            (script, [good, good], "duplicate"),
            (script, [], "expected 1..100 jobs"),
            (ROOT / "examples/triage.mica", [good], "submit"),
        ):
            path.write_text(json.dumps(jobs))
            result = sp.run([*self.args, "run", source, "--manifest", path], capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (1, b""))
            self.assertIn(text, json.loads(result.stderr)["error"])
        self.assertEqual(self.cli("status")["done"], 0)

    def test_run_requires_local_result(self):
        home = self.home / "short"
        cmd = [EXE, "--home", home, "run"]
        # The plan alone must reject await, even if no rows would match.
        for name, data in (("triage", b""), ("streaks", self.fixture.read_bytes())):
            result = sp.run([*cmd, ROOT / f"examples/{name}.mica"], input=data, capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (1, b""))
            self.assertIn("submit", json.loads(result.stderr)["error"])
            self.assertFalse(home.exists())
        data = (ROOT / "examples/files.jsonl").read_bytes()
        result = sp.run([*cmd, ROOT / "examples/files.mica"], input=data + b'{"bytes":1}\n',
                        capture_output=True)
        self.assertEqual((result.returncode, result.stdout), (1, b""))
        self.assertIn("row 7", json.loads(result.stderr)["error"])
        self.assertFalse((home / "jobs.sqlite").exists())

    def test_inline_script(self):
        home = self.home / "unused"
        args = [EXE, "--home", home]
        path = ROOT / "examples/size.mica"
        text = path.read_text() + "# 字节"
        exact = text + " " * (4096 - len(text.encode()))
        expected = sp.check_output([*args, "check", path])
        self.assertEqual(sp.check_output([*args, "check", "--code", exact]), expected)
        for cmd in ("check", "run"):
            for options in ([], [path, "-e", text], ["-e", text, "--code", text]):
                p = sp.run([*args, cmd, *options], input=b"", capture_output=True)
                self.assertEqual((p.returncode, p.stdout), (2, b""))
            p = sp.run([*args, cmd, "-e", exact + " "], input=b"", capture_output=True)
            self.assertEqual((p.returncode, p.stdout), (1, b""))
            self.assertIn("4096 bytes", json.loads(p.stderr)["error"])
        waiting = (ROOT / "examples/triage.mica").read_text()
        self.assertTrue(json.loads(sp.check_output([*args, "check", "-e", waiting]))["wait"])
        p = sp.run([*args, "run", "-e", waiting], input=b"", capture_output=True)
        self.assertEqual((p.returncode, p.stdout), (1, b""))
        self.assertIn("submit", json.loads(p.stderr)["error"])
        self.assertFalse(home.exists())

    def test_top_only(self):
        home = self.home / "standalone"
        cmd = [EXE, "--home", home, "run", "--top-only"]
        examples = ROOT / "examples"
        for args, status in [([examples / "size.mica", "--manifest", "jobs.json"], 2),
                             ([examples / "triage.mica"], 1)]:
            p = sp.run([*cmd, *args], input=b"", capture_output=True)
            self.assertEqual((p.returncode, p.stdout), (status, b""))
            self.assertFalse(home.exists())

        # Embedded punctuation and a 64-bit integer survive an exact projection.
        group = '中文, "top":[]'
        row = dict(key=group, units=2**63 - 1)
        raw = json.dumps(row).encode() + b"\n"
        src = "jsonl.sum_by(.key, .units, 1)"
        result = sp.check_output([*cmd, "-e", src], input=raw)
        expected = [dict(key=group, sum=row["units"])]
        self.assertEqual(result, (json.dumps(expected, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        failure = sp.run([*cmd, "-e", src], input=raw + b'{"key":"x"}\n', capture_output=True)
        self.assertEqual((failure.returncode, failure.stdout), (1, b""))
        self.assertIn("row 2: missing sum field .units", json.loads(failure.stderr)["error"])

        script = examples / "summary.mica"
        ci = self.fixture.read_bytes()
        full = json.loads(sp.check_output([*self.args, "run", script], input=ci))
        self.assertEqual(json.loads(sp.check_output([*cmd, script], input=ci)), full["top"])
        self.assertFalse((home / "jobs.sqlite").exists())

    def test_select(self):
        script = ROOT / "examples/paths.mica"
        plan = self.cli("check", script)
        self.assertEqual(plan, dict(at_least=dict(field="bytes", value=1024),
                                    select=[dict(field="path", kind="text"), dict(field="bytes", kind="int")]))
        args = [*self.args, "run", script]
        row = b'{"path":"a","bytes":1024}\n'
        self.assertEqual(sp.check_output(args, input=row * 2), row * 2)
        self.assertEqual(sp.check_output(args, input=row.replace(b"1024", b"0")), b"")
        for flags, fragment in [([], "row 2"), (["--top-only"], "stdin"), (["--manifest", "jobs.json"], "stdin")]:
            r = sp.run([*args, *flags], input=row + b'{"bytes":0}\n', capture_output=True)
            self.assertEqual((r.returncode, r.stdout), (1, b""))
            self.assertIn(fragment, json.loads(r.stderr)["error"])
        error = self.cli("submit", "rows", self.fixture.name, "--script", script, code=1)
        self.assertIn("stdin", error["error"])
        self.assertEqual(self.cli("status")["done"], 0)

    def test_short_queries(self):
        from independent import call, session

        short = ROOT / "examples/size-short.mica"
        full = ROOT / "examples/size.mica"
        data = (ROOT / "examples/files.jsonl").read_bytes()
        (self.inputs / "files.jsonl").write_bytes(data)
        self.assertEqual(self.cli("check", short), self.cli("check", full))
        expected = sp.check_output([*self.args, "run", full], input=data)
        for source in ([short], ["-e", short.read_text().strip()]):
            self.assertEqual(sp.check_output([*self.args, "run", *source], input=data), expected)
        submit = call("submit", id="sizes", input="files.jsonl", script=short.read_text())
        _, (job,), _ = session(self.args, [submit])
        self.assertTrue(job["created"])
        self.assertEqual(job["state"], "done")
        self.assertEqual(job["summary"], json.loads(expected))
        _, (retry,), _ = session(self.args, [submit])
        self.assertFalse(retry["created"])
        # Matching plans do not change the identity of a stored script.
        err = self.cli("submit", "sizes", "files.jsonl", "--script", full, code=1)
        self.assertIn("different input or program", err["error"])

    def test_argument_diagnostics(self):
        from independent import call

        valid = (ROOT / "examples/size.mica").read_text()
        shutil.copyfile(ROOT / "examples/files.jsonl", self.inputs / "files.jsonl")
        script = self.home / "size.mica"
        scratch = self.home / "local"
        client = MCP(self.args)
        self.addCleanup(client.close)
        for original, replacement, message in [
            (".extension", "extension", "line 3, argument 2 (group key) needs a leading dot"),
            (".bytes, 3", "bytes, 3", "line 3, argument 3 (value to sum) needs a leading dot"),
            (", 3)", ", -2)", "line 3, argument 4 (limit) must be an integer from 1 to 20"),
            ("1024", "1.5", "line 2, argument 3 (lower bound) must be a signed 64-bit integer"),
        ]:
            source = valid.replace(original, replacement)
            script.write_text(source)
            for command in ("check", "run"):
                proc = sp.run([EXE, "--home", scratch, command, script], input=b"", capture_output=True)
                self.assertEqual((proc.returncode, proc.stdout), (1, b""))
                self.assertEqual(json.loads(proc.stderr), {"error": message})
                inline = sp.run([EXE, "--home", scratch, command, "-e", source], input=b"", capture_output=True)
                self.assertEqual((inline.returncode, inline.stdout, inline.stderr), (1, b"", proc.stderr))
                self.assertFalse(scratch.exists())
            request = call("submit", id="sizes", input="files.jsonl", script=source)
            self.assertEqual(client.rpc("tools/call", request), dict(
                isError=True, content=[dict(type="text", text=message)]))
        # A syntactically valid selector can still be absent from the supplied rows.
        short = (ROOT / "examples/size-short.mica").read_text().replace(".bytes, 3", ".byte, 3")
        self.assertEqual(self.cli("check", "-e", short)["value"], "byte")
        raw = (self.inputs / "files.jsonl").read_bytes()
        proc = sp.run([*self.args, "run", "-e", short], input=raw, capture_output=True)
        self.assertEqual((proc.returncode, proc.stdout), (1, b""))
        message = "invalid record at row 1: missing sum field .byte at line 1 column 47"
        self.assertEqual(json.loads(proc.stderr), {"error": message})
        request = call("submit", id="sizes", input="files.jsonl", script=short)
        self.assertEqual(client.rpc("tools/call", request), dict(
            isError=True, content=[dict(type="text", text=message)]))
        # The same job ID is still available after correcting the source.
        saved = client.tool("submit", id="sizes", input="files.jsonl", script=valid)
        self.assertTrue(saved["created"])
        self.assertEqual(saved["state"], "done")
        self.assertEqual(saved["summary"]["top"][0], dict(key="map", sum=8192))

    def test_combined_filters(self):
        from independent import call, session

        example = ROOT / "examples/slow-checks.mica"
        data = (ROOT / "examples/usage.jsonl").read_bytes()
        (self.inputs / "usage.jsonl").write_bytes(data)
        result = json.loads(sp.check_output([*self.args, "run", example], input=data))
        self.assertEqual(result["matched"], 3)
        script = example.read_text().replace(
            "return report(run, tools)",
            "reply = await llm.analyze(tools)\nreturn report(run, tools, reply)")
        submit = call("submit", id="tools", input="usage.jsonl", script=script)
        empty = call("submit", id="none", input="usage.jsonl", script=script.replace("50)", "100)"))
        _, (job, none), _ = session(self.args, [submit, empty])
        self.assertEqual((job["state"], none["state"]), ("waiting", "done"))
        self.assertEqual(none["summary"]["matched"], 0)
        self.assertEqual(job["summary"], result)

        # Same plan, different source. A retry still needs the original script.
        reverse = self.home / "reverse.mica"
        reverse.write_text(script.replace(
            'checks = jsonl.equals(rows, .stage, "check")\nslow = jsonl.at_least(checks, .duration_ms, 50)',
            'long = jsonl.at_least(rows, .duration_ms, 50)\nslow = jsonl.equals(long, .stage, "check")'))
        err = self.cli("submit", "tools", "usage.jsonl", "--script", reverse, code=1)
        self.assertIn("different input or program", err["error"])
        reply = call("resolve", id="tools", request=job["request"], answer="Reviewed")
        _, (retry, first), _ = session(self.args, [submit, reply])
        self.assertFalse(retry["created"])
        self.assertTrue(first["committed"])
        _, (again,), _ = session(self.args, [reply])
        self.assertFalse(again["committed"])
        self.assertEqual(self.cli("show", "tools")["summary"], result)

    def test_sum_resume(self):
        from independent import call, session
        from reuse import describe

        path = ROOT / "examples/size.mica"
        src = path.read_text()
        data = (ROOT / "examples/files.jsonl").read_bytes()
        self.assertEqual(self.cli("check", path), dict(
            sum_by="extension", value="bytes", limit=3, wait=False,
            at_least=dict(field="bytes", value=1024)))
        first = json.loads(sp.check_output([*self.args, "run", path], input=data))
        self.assertEqual(first["top"][0], dict(key="map", sum=8192))
        for name, raw in [("one", data), ("two", data.replace(b"4096", b"8192"))]:
            (self.inputs / f"{name}.jsonl").write_bytes(raw)
        script = src.replace(".bytes, 3)", ".bytes, 1)").replace(
            "return report(run, sizes)",
            "reply = await llm.analyze(sizes)\nreturn report(run, sizes, reply)")
        zero = 'r = jsonl.read(run)\ns = jsonl.equals(r, .tool, "test")\n' \
               't = jsonl.sum_by(s, .tool, .units, 2)\na = await llm.analyze(t)\nreturn report(run, t, a)'
        shutil.copyfile(ROOT / "examples/usage.jsonl", self.inputs / "usage.jsonl")
        submissions = [call("submit", id=name, input=name+".jsonl", script=script)
                       for name in ("one", "two")]
        submissions += [call("submit", id="zero", input="usage.jsonl", script=zero),
                        call("submit", id="empty", input="usage.jsonl", script=zero.replace('"test"', '"other"'))]
        _, jobs, _ = session(self.args, submissions)
        self.assertEqual([j["state"] for j in jobs], ["waiting", "waiting", "waiting", "done"])
        self.assertEqual(jobs[0]["summary"]["top"], first["top"][:1])
        self.assertEqual(describe(jobs[0]["summary"]), "Check map (showing 1 of 3 groups)")
        self.assertEqual(jobs[1]["summary"]["top"], [dict(key="js", sum=10240)])
        self.assertEqual(jobs[2]["summary"]["matched"], 3)
        self.assertEqual(jobs[2]["summary"]["top"], [dict(key="test", sum=0)])
        self.assertEqual(jobs[3]["summary"]["top"], [])
        replies = [call("resolve", id=j["id"], request=j["request"], answer="Reviewed " + j["id"])
                   for j in jobs[:3]]
        for expected in (True, False):
            _, results, _ = session(self.args, replies)
            self.assertEqual([r["committed"] for r in results], [expected]*3)
        for job in jobs:
            saved = self.cli("show", job["id"])
            self.assertEqual(saved["state"], "done")
            self.assertEqual(saved["summary"], job["summary"])

    def test_named_sum_resume(self):
        from independent import call, session
        from named_sum import fixtures

        path = ROOT / "examples/test-units.mica"
        source = path.read_text().replace("return report(run, usage)",
                                         "a = await llm.analyze(usage)\nreturn report(run, usage, a)")
        log = ROOT / "examples/usage.jsonl"
        result = sp.check_output([*self.args, "run", "--top-only", path], input=log.read_bytes())
        self.assertEqual(result, b'[{"key":"test","sum":5}]\n')
        calls = []
        for name, _, rows in fixtures():
            if name in ("net-zero", "absent"):
                data = "".join(json.dumps(row) + "\n" for row in rows)
                (self.inputs / f"{name}.jsonl").write_text(data)
                calls.append(call("submit", id=name, input=f"{name}.jsonl", script=source))
        _, (zero, absent), _ = session(self.args, calls)
        self.assertEqual((zero["state"], zero["summary"]["top"]),
                         ("waiting", [dict(key="test", sum=0)]))
        self.assertEqual((absent["state"], absent["summary"]["top"]), ("done", []))
        self.assertEqual(absent["summary"]["only_key"], "test")
        reply = call("resolve", id=zero["id"], request=zero["request"], answer="Net zero")
        for first in (True, False):
            _, (result, saved), _ = session(self.args, [reply, call("show", id=zero["id"])])
            self.assertEqual(result["committed"], first)
            self.assertEqual(saved["summary"], zero["summary"])
            self.assertEqual((saved["state"], saved["answer"]), ("done", "Net zero"))

    def test_named_count(self):
        from reuse import describe

        path = ROOT / "examples/publish.mica"
        top = ROOT / "examples/skipped.mica"
        raw = (ROOT / "examples/six.jsonl").read_bytes()
        (self.inputs / "first.jsonl").write_bytes(raw)
        (self.inputs / "second.jsonl").write_bytes(raw.replace(b"publish", b"preview"))
        self.assertEqual(self.cli("check", path), dict(
            count_by="signature", only_key="publish", limit=1, wait=False,
            equals=dict(field="status", value="skipped")))
        s = json.loads(sp.check_output([*self.args, "run", top], input=raw * 2))
        self.assertEqual(describe(s), "Check auth, build, cart, docs, login "
                         "(showing 5 of 6 groups and 10 of 12 matches)")
        src = path.read_text().replace("return report(run, hits)",
                                       "reply = await llm.analyze(hits)\nreturn report(run, hits, reply)")
        jobs = [dict(id="yes", input="first.jsonl"), dict(id="no", input="second.jsonl")]
        client = MCP(self.args)
        try:
            tickets = client.tool("batch", jobs=jobs, workers=1, script=src)["items"]
            self.assertEqual([t["state"] for t in tickets], ["waiting", "done"])
        finally:
            client.close()
        for job, ticket, data in zip(jobs, tickets, (raw, raw.replace(b"publish", b"preview")), strict=True):
            stored = self.cli("show", job["id"])
            self.assertEqual(stored["request"], ticket["request"])
            result = sp.check_output([*self.args, "run", path], input=data)
            self.assertEqual(stored["summary"], json.loads(result))
        self.assertEqual(self.cli("pending")["items"], [dict(id="yes", request=tickets[0]["request"])])
        for first in (True, False):
            out = self.cli("resolve", "yes", tickets[0]["request"], "Check publish")
            self.assertEqual(out["committed"], first)

    def test_text_selection(self):
        path = ROOT / "examples/skipped.mica"
        src = path.read_text()
        run = json.loads(sp.check_output([*self.args, "run", path], input=self.fixture.read_bytes()))
        self.assertEqual(run, dict(rows=6, matched=1, groups=1, input_bytes=self.fixture.stat().st_size,
                                   equals=dict(field="status", value="skipped"), count_by="signature",
                                   top=[dict(key="e2e", count=1)]))
        other = src.replace('.status, "skipped"', '.extension, "js"').replace(".signature", ".path")
        shutil.copyfile(ROOT / "examples/files.jsonl", self.inputs / "files.jsonl")
        wait = src.replace("return report(run, tests)",
                           "reply = await llm.analyze(tests)\nreturn report(run, tests, reply)")
        client = MCP(self.args)
        try:
            files = client.tool("submit", id="js", input="files.jsonl", script=other)
            self.assertEqual(files["summary"]["top"], [dict(key=p, count=1) for p in ("app.js", "vendor.js")])
            empty = client.tool("submit", id="none", input="ci.jsonl",
                                script=wait.replace('"skipped"', '"missing"'))
            self.assertEqual((empty["state"], empty["summary"]["top"]), ("done", []))
            job = client.tool("submit", id="missed", input="ci.jsonl", script=wait)
            self.assertEqual((job["state"], job["summary"]), ("waiting", run))
        finally:
            client.close()
        self.assertEqual(self.cli("show", "missed")["summary"], run)
        for first in (True, False):
            result = self.cli("resolve", "missed", job["request"], "review e2e")
            self.assertEqual(result["committed"], first)

    def test_record_columns(self):
        script = ROOT / "examples/files.mica"
        name = "files.jsonl"
        src = script.read_text()
        shutil.copyfile(ROOT / "examples" / name, self.inputs / name)
        local = self.cli("submit", "files", name, "--script", script)
        self.assertEqual(local["state"], "done")
        self.assertEqual(local["summary"], dict(
            rows=6, matched=4, groups=3, input_bytes=(self.inputs / name).stat().st_size,
            count_by="extension", at_least=dict(field="bytes", value=1024),
            top=[dict(key="js", count=2), dict(key="css", count=1), dict(key="map", count=1)]))
        client = MCP(self.args)
        self.addCleanup(client.close)
        # Same operators, another input schema. No CI-specific ranking.
        other = src.replace(".extension", ".status").replace(".bytes", ".duration_ms").replace("1024", "7")
        ci = client.tool("submit", id="states", input="ci.jsonl", script=other)
        self.assertEqual(ci["summary"]["top"], [dict(key="failed", count=4), dict(key="passed", count=1)])
        wait = src.replace("return report(run, counts)",
                           "reply = await llm.analyze(counts)\nreturn report(run, counts, reply)")
        empty = client.tool("submit", id="empty", input=name, script=wait.replace("1024", "8193"))
        self.assertEqual((empty["state"], empty["summary"]["matched"]), ("done", 0))
        job = client.tool("submit", id="review", input=name, script=wait)
        self.assertEqual((job["state"], job["summary"]), ("waiting", local["summary"]))
        self.assertFalse(client.tool("submit", id="review", input=name, script=wait)["created"])
        (self.inputs / name).unlink()
        pending = self.cli("pending", "--details")
        self.assertEqual(pending["items"], [self.cli("show", "review")])
        for first in (True, False):
            self.assertEqual(self.cli("resolve", "review", job["request"], "js")["committed"], first)
        self.assertEqual(self.cli("show", "review")["answer"], "js")

    def test_failure_streaks(self):
        path = ROOT / "examples/streaks.mica"
        self.assertEqual(self.cli("check", path), dict(
            failed_only=False, order="failure_streak", limit=5, wait=True))
        lines = (ROOT / "examples/auth-passed.jsonl").read_bytes().splitlines(keepends=True)
        self.fixture.write_bytes(b"".join(lines))
        first = self.cli("submit", "original", "ci.jsonl", "--script", path)
        swapped = self.inputs / "swapped.jsonl"
        lines[2], lines[3] = lines[3], lines[2]
        swapped.write_bytes(b"".join(lines))

        client = MCP(self.args)
        self.addCleanup(client.close)
        for legacy in ("triage", "leaders", "rate"):
            script = (ROOT / f"examples/{legacy}.mica").read_text()
            pair = [client.tool("submit", id=f"{legacy}-{i}", input=p.name, script=script)
                    for i, p in enumerate([self.fixture, swapped])]
            self.assertEqual(pair[0]["summary"], pair[1]["summary"])
        second = client.tool("submit", id="swapped", input=swapped.name, script=path.read_text())
        cart = dict(signature="cart", count=2, duration_ms=80)
        auth = dict(signature="auth", count=1, duration_ms=50)
        self.assertEqual(first["summary"]["top"], [cart])
        self.assertEqual(second["summary"]["top"], [cart, auth])
        self.assertEqual((first["state"], second["state"]), ("waiting", "waiting"))

        # Finish the last open streak. A later skip cannot re-open it.
        clean = self.inputs / "clean.jsonl"
        clean.write_bytes(self.fixture.read_bytes() +
                          b'{"status":"passed","signature":"cart","duration_ms":1}\n' + lines[-1])
        row = client.tool("submit", id="clean", input=clean.name, script=path.read_text(), ttl_seconds=600)
        self.assertEqual((row["summary"]["matched"], row["summary"]["top"]), (0, []))
        self.assertEqual((row["state"], row["answer"], row["expires_at_ms"]), ("done", None, None))
        for p in (self.fixture, swapped, clean):
            p.unlink()
        self.assertEqual(self.cli("show", "clean")["summary"], row["summary"])
        self.assertEqual(self.cli("show", "swapped")["summary"], second["summary"])

    def test_count_and_duration(self):
        script = ROOT / "examples/leaders.mica"
        self.assertEqual(self.cli("check", script), dict(
            failed_only=True, order="count_and_duration", limit=2, wait=True))
        self.fixture.write_bytes((ROOT / "examples/rare-failure.jsonl").read_bytes())
        job = self.cli("submit", "both", "ci.jsonl", "--script", script)
        self.assertTrue(job.pop("created"))
        self.assertEqual(job["summary"]["top"], [
            dict(signature="cache-timeout", count=2, duration_ms=413),
            dict(signature="schema-migration", count=1, duration_ms=8000),
        ])
        self.assertEqual((job["state"], job["summary"]["groups"]), ("waiting", 6))
        client = MCP(self.args)
        self.addCleanup(client.close)
        again = client.tool("submit", id="both", input="ci.jsonl", script=script.read_text())
        self.assertEqual(again, dict(job, created=False))
        self.fixture.write_text('{"status":"passed","signature":"healthy","duration_ms":3}\n')
        clean = client.tool("submit", id="clean", input="ci.jsonl", script=script.read_text())
        self.assertEqual((clean["state"], clean["summary"]["top"]), ("done", []))
        self.assertEqual(client.tool("pending", details=True)["items"], [job])
        answer = dict(id="both", request=job["request"], answer="review both")
        self.assertTrue(client.tool("resolve", **answer)["committed"])
        self.assertFalse(client.tool("resolve", **answer)["committed"])
        self.assertEqual(self.cli("show", "both"), dict(job, state="done", answer="review both"))

    def test_peak_summary(self):
        template = (ROOT / "examples/peak.mica").read_text()
        cases = {}
        client = MCP(self.args)
        try:
            for name in ("steady", "burst"):
                src = ROOT / "examples" / (name + ".jsonl")
                shutil.copyfile(src, self.inputs / src.name)
                with src.open() as rows:
                    failed = (r for r in map(json.loads, rows) if r["status"] == "failed")
                    slowest = min(failed, key=lambda r: (-r["duration_ms"], r["signature"]))
                for op in ("top", "by_time", "by_max_time"):
                    key = name + "-" + op
                    script = template.replace("ci.by_max_time", "ci." + op)
                    result = client.tool("submit", id=key, input=src.name, script=script)
                    self.assertTrue(result.pop("created"))
                    self.assertEqual(result["state"], "done")
                    cases[key] = result
                best = cases[name + "-by_max_time"]["summary"]["top"][0]
                self.assertEqual((best["signature"], best["max_duration_ms"]),
                                 (slowest["signature"], slowest["duration_ms"]))
        finally:
            client.close()
        for key, result in cases.items():
            self.assertEqual(self.cli("show", key), result)
        evidence = json.loads((ROOT / "evidence/peak.json").read_text())["fixtures"]
        for name in ("steady", "burst"):
            measured = evidence[name + ".jsonl"]
            peak = cases[name + "-by_max_time"]["summary"]
            total = cases[name + "-by_time"]["summary"]
            self.assertEqual(peak["top"], [measured["first"]])
            self.assertEqual(len(json.dumps(peak, separators=(",", ":")).encode()), measured["summary_bytes"])
            self.assertEqual(len(json.dumps(total, separators=(",", ":")).encode()), 149)
        for op in ("top", "by_time"):
            self.assertEqual(cases["steady-" + op]["summary"], cases["burst-" + op]["summary"])
            self.assertNotIn("max_duration_ms", cases["steady-" + op]["summary"]["top"][0])

    def test_batch_shares_scans_not_decisions(self):
        other = self.inputs / "other.jsonl"
        shutil.copyfile(self.fixture, other)
        manifest = self.home / "jobs.json"

        def submit(names, start=0):
            jobs = [{"id": f"t{i}", "input": f} for i, f in enumerate(names, start)]
            manifest.write_text(json.dumps(jobs))
            result = self.cli("batch", manifest, "--ttl-seconds", "600")
            self.assertEqual([r["id"] for r in result["items"]], [j["id"] for j in jobs])
            self.assertEqual(result["errors"], 0)
            return result

        # Same bytes under two names still require two independent scans.
        names = [other.name, self.fixture.name] * 2
        batch = submit(names)
        self.assertEqual((batch["input_scans"], batch["scan_workers"]), (2, 2))
        self.assertEqual((batch["created"], batch["worker_limit"]), (4, 4))
        keys = [r["request"] for r in batch["items"]]
        self.assertEqual(len(set(keys)), 4)
        single = self.cli("submit", "t0", other.name, "--ttl-seconds", "600")
        self.assertFalse(single["created"])
        self.assertEqual(single["request"], keys[0])
        self.cli("resolve", "t0", keys[0], "keep this answer")
        self.cli("cancel", "t1", keys[1])
        retry = submit(names)
        self.assertEqual(retry["created"], 0)
        self.assertEqual([r["state"] for r in retry["items"]], ["done", "cancelled", "waiting", "waiting"])
        self.assertEqual(self.cli("show", "t0")["answer"], "keep this answer")
        self.assertEqual(self.cli("show", "t0")["expires_at_ms"], single["expires_at_ms"])
        # The next batch must see the current contents of the same filename.
        shutil.copyfile(ROOT / "examples/steady.jsonl", other)
        new = submit([other.name, other.name], start=4)
        self.assertEqual((new["input_scans"], new["scan_workers"]), (1, 1))
        self.assertEqual(self.cli("show", "t4")["summary"]["rows"], 3)
        self.assertEqual(self.cli("show", "t2")["summary"]["rows"], 6)

    def test_replay_mutation_cancel(self):
        task = self.cli("submit", "id", "ci.jsonl")
        self.assertFalse(self.cli("submit", "id", "ci.jsonl")["created"])
        self.fixture.write_bytes(self.fixture.read_bytes() * 2)
        self.cli("submit", "id", "ci.jsonl", code=1)
        self.cli("resolve", "id", "wrong-request", "ok", code=1)
        self.cli("resolve", "id", task["request"], "x"*4097, code=1)
        self.assertTrue(self.cli("cancel", "id", task["request"])["committed"])
        self.assertFalse(self.cli("cancel", "id", task["request"])["committed"])
        self.cli("resolve", "id", task["request"], "too late", code=1)

    def test_atomic_race(self):
        task = self.cli("submit", "race", "ci.jsonl")
        def resolve(_):
            return self.cli("resolve", "race", task["request"], "same")["committed"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(resolve, range(8))), 1)
        self.cli("resolve", "race", task["request"], "changed", code=1)
        self.assertEqual(self.cli("show", "race")["answer"], "same")

    def test_batch_partial_and_retry(self):
        path = self.home / "manifest.json"
        jobs = [{"id": "a", "input": "ci.jsonl"}, {"id": "b", "input": "missing.jsonl"}]
        path.write_text(json.dumps(jobs))
        self.cli("batch", path, "--workers", "5", code=1)
        self.assertEqual(self.cli("batch", path, code=2)["errors"], 1)
        shutil.copyfile(self.fixture, self.inputs / "missing.jsonl")
        self.assertEqual(self.cli("batch", path)["created"], 1)
        path.write_text(json.dumps([jobs[0],jobs[0]]))
        self.cli("batch", path, code=1)

    def test_mcp_tool_contract(self):
        session = MCP(self.args)
        self.addCleanup(session.close)
        listing = session.rpc("tools/list", {})["tools"]
        expected = {
            "mica_submit": (["id", "input"], ["script", "ttl_seconds"]),
            "mica_show": (["id"], []),
            "mica_pending": ([], ["after", "limit", "details"]),
            "mica_resolve": (["id", "request", "answer"], []),
            "mica_cancel": (["id", "request"], []),
            "mica_status": ([], []),
            "mica_batch": (["jobs"], ["script", "ttl_seconds", "workers"]),
        }
        self.assertEqual([t["name"] for t in listing], list(expected))
        for tool in listing:
            required, optional = expected[tool["name"]]
            schema = tool["inputSchema"]
            self.assertEqual(schema["required"], required)
            self.assertIs(schema["additionalProperties"], False)
            fields = {k: v["type"] for k, v in schema["properties"].items()}
            types = {"ttl_seconds": "integer", "limit": "integer", "details": "boolean",
                     "jobs": "array", "workers": "integer"}
            self.assertEqual(fields, {k: types.get(k, "string") for k in required + optional})
            if tool["name"] == "mica_batch":
                jobs = schema["properties"]["jobs"]
                self.assertEqual((jobs["minItems"], jobs["maxItems"]), (1, 100))
                self.assertEqual(jobs["items"]["required"], ["id", "input"])
                self.assertIs(jobs["items"]["additionalProperties"], False)
                workers = schema["properties"]["workers"]
                self.assertEqual((workers["minimum"], workers["default"], workers["maximum"]), (1, 4, 4))
        script = (ROOT / "examples/triage.mica").read_text()
        job = session.tool("submit", id="b", input="ci.jsonl", script=script, ttl_seconds=600)
        self.assertEqual(session.tool("pending", after="a")["items"],
                         [{"id": "b", "request": job["request"]}])
        self.assertEqual(session.tool("pending", after="b")["items"], [])
        self.assertIsNotNone(session.tool("show", id="b")["expires_at_ms"])
        self.assertEqual(session.rpc("tools/list", {})["tools"], listing)

    def test_mcp_batch(self):
        jobs = [{"id": k, "input": "ci.jsonl"} for k in ("c", "a", "b")]
        client = MCP(self.args)
        self.addCleanup(client.close)
        for fields in (
            {}, {"jobs": []}, {"jobs": jobs[:1] * 2}, {"jobs": [dict(jobs[0], extra=True)]},
            {"jobs": [{"id": "incomplete"}]}, {"jobs": jobs, "workers": 0},
            {"jobs": jobs, "workers": "2"}, {"jobs": jobs, "ttl_seconds": 0},
        ):
            with self.assertRaises(ValueError):
                client.tool("batch", **fields)
        self.assertEqual(client.tool("pending")["items"], [])

        source = (ROOT / "examples/triage.mica").read_text()
        first = client.tool("batch", jobs=jobs, ttl_seconds=600, script=source)
        self.assertEqual((first["created"], first["errors"], first["input_scans"]), (3, 0, 1))
        self.assertEqual((first["worker_limit"], first["scan_workers"]), (3, 1))
        self.assertEqual([t["id"] for t in first["items"]], ["c", "a", "b"])
        self.assertTrue(all("summary" not in t for t in first["items"]))
        saved = client.tool("show", id="c")
        self.assertIsNotNone(saved["expires_at_ms"])
        self.assertTrue(client.tool("resolve", id="c", request=saved["request"], answer="keep")["committed"])

        # A conflict on one existing ID must not discard a valid new job.
        mixed = [jobs[0], {"id": "d", "input": "ci.jsonl"}]
        result = client.tool("batch", jobs=mixed, workers=1)
        self.assertEqual((result["errors"], result["created"]), (1, 1))
        self.assertIn("different input or program", result["items"][0]["error"])
        self.assertTrue(result["items"][1]["created"])
        self.assertEqual(client.tool("show", id="c"), dict(saved, state="done", answer="keep"))

        path = self.home / "jobs.json"
        path.write_text(json.dumps(jobs))
        cli = self.cli("batch", path, "--workers", "1", "--ttl-seconds", "600")
        retry = client.tool("batch", jobs=jobs, workers=1, ttl_seconds=600)
        self.assertEqual(retry, cli)
        self.assertEqual(retry["created"], 0)
        self.assertEqual([item["state"] for item in retry["items"]], ["done", "waiting", "waiting"])
        self.assertEqual([item["request"] for item in retry["items"]],
                         [item["request"] for item in first["items"]])
        self.assertEqual(client.tool("show", id="c")["expires_at_ms"], saved["expires_at_ms"])

        self.fixture.write_bytes(EXAMPLE.read_bytes() * 2)
        changed = client.tool("batch", jobs=[jobs[0], {"id": "new", "input": "ci.jsonl"}],
                              ttl_seconds=600)
        self.assertEqual((changed["errors"], changed["created"], changed["input_scans"]), (1, 1, 1))
        self.assertIn("different input or program", changed["items"][0]["error"])
        self.assertEqual(client.tool("show", id="new")["summary"]["rows"], 12)
        self.assertEqual(client.tool("show", id="c")["summary"]["rows"], 6)

    def test_analysis_per_pass(self):
        from equality import REVIEW
        from reuse import describe, reviews
        from selection import waiting

        other = "other.jsonl"
        shutil.copyfile(self.fixture, self.inputs / other)
        jobs = [dict(id="b", input=other), dict(id="a", input=self.fixture.name)]
        calls = []

        def analyze(data):
            calls.append(data)
            return describe(json.loads(data))

        client = MCP(self.args)
        self.addCleanup(client.close)
        receipts = client.tool("batch", jobs=jobs, script=REVIEW, workers=1)["items"]

        def page(name, **kwargs):
            return client.tool(name, limit=1, **kwargs)

        rows = list(reviews(waiting(page, receipts), analyze))
        self.assertEqual(len(calls), 1)
        self.assertEqual([(r["id"], text) for r, text in rows],
                         [("a", "Check e2e in ci.jsonl"), ("b", "Check e2e in other.jsonl")])
        self.assertNotEqual(rows[0][0]["request"], rows[1][0]["request"])
        # A new pass has no cached result. Keep the two commits independent.
        for row, text in reviews(waiting(page, receipts), analyze):
            receipt = client.tool("resolve", id=row["id"], request=row["request"], answer=text)
            self.assertTrue(receipt["committed"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(list(reviews(waiting(page, receipts), analyze)), [])
        self.assertEqual(len(calls), 2)
        for row, text in rows:
            self.assertEqual(self.cli("show", row["id"])["answer"], text)

    def test_selected_receipts(self):
        from selection import selected, waiting

        client = MCP(self.args)
        self.addCleanup(client.close)
        jobs = [dict(id=k, input="ci.jsonl") for k in ("c", "a", "d", "b", "e")]
        receipts = client.tool("batch", jobs=jobs)["items"]
        # Read only c, a and b, in that order. The original receipts still
        # describe a and b as waiting, and d/e belong to the other work.
        wanted = [receipts[i] for i in (0, 1, 3)]
        client.tool("resolve", id="a", request=wanted[1]["request"], answer="kept")
        client.tool("cancel", id="b", request=wanted[2]["request"])
        direct = selected(client.tool, wanted)
        self.assertEqual([(r["id"], r["state"]) for r in direct],
                         [("c", "waiting"), ("a", "done"), ("b", "cancelled")])
        self.assertEqual(direct[1]["answer"], "kept")
        self.assertEqual(selected(client.tool, wanted, paged=True), direct)
        wrong = [dict(wanted[0], request=wanted[1]["request"])]
        with self.assertRaisesRegex(RuntimeError, "receipt mismatch"):
            selected(client.tool, wrong, paged=True)
        self.assertEqual(list(waiting(client.tool, wanted)), [direct[0]])
        with self.assertRaisesRegex(RuntimeError, "receipt mismatch"):
            list(waiting(client.tool, wrong))

        # Leave e outside our batch. Settle each page's only item before
        # following its cursor. A second pass should do no work.
        def one_at_a_time(name, **args):
            self.assertEqual(name, "pending")
            return client.tool(name, limit=1, **args)

        mine = receipts[:4]
        completed = []
        for row in waiting(one_at_a_time, mine):
            result = client.tool("resolve", id=row["id"], request=row["request"], answer="ok")
            self.assertTrue(result["committed"])
            completed.append(row["id"])
        self.assertEqual(completed, ["c", "d"])
        self.assertEqual(list(waiting(one_at_a_time, mine)), [])
        self.assertEqual(client.tool("show", id="e")["state"], "waiting")

    def test_pending_detail_cursor(self):
        jobs = [{"id": k, "input": "ci.jsonl"} for k in "edcba"]
        path = self.home / "jobs.json"
        path.write_text(json.dumps(jobs))
        self.cli("batch", path, "--ttl-seconds", "600")
        self.fixture.unlink()  # Recovery needs only the saved rows.
        client = MCP(self.args)
        self.addCleanup(client.close)
        saved = [client.tool("show", id=k) for k in "abcde"]
        brief = {"items": [{"id": v["id"], "request": v["request"]} for v in saved]}
        self.assertEqual(self.cli("pending"), brief)
        self.assertEqual(client.tool("pending", details=False), brief)
        self.assertEqual(client.tool("pending", limit=2), {"items": brief["items"][:2]})
        first = {"items": saved[:2], "next_after": "b"}
        self.assertEqual(self.cli("pending", "--details", "--limit", "2"), first)
        self.assertEqual(client.tool("pending", details=True, limit=2), first)
        # A cursor remains valid after its own job leaves the waiting set.
        client.tool("resolve", id="b", request=saved[1]["request"], answer="saved")
        client.tool("cancel", id="c", request=saved[2]["request"])
        last = {"items": saved[3:], "next_after": None}
        self.assertEqual(client.tool("pending", after="b", limit=2, details=True), last)
        self.assertEqual(self.cli("pending", "--after", "b", "--limit", "2", "--details"), last)
        self.assertEqual(client.tool("pending", details=True, after="e"),
                         {"items": [], "next_after": None})

    def test_pending_detail_bytes(self):
        rows = [{"status": "failed", "signature": f'checkout "{i}" · 库存校验', "duration_ms": i}
                for i in range(20)]
        self.fixture.write_text("".join(json.dumps(row) + "\n" for row in rows))
        script = self.home / "long.mica"
        source = (ROOT / "examples/triage.mica").read_text()
        script.write_text(source.replace("ci.top(failed, 5)", "ci.by_max_time(failed, 20)"))
        # Tune only ID lengths. The first eleven items fill the byte budget
        # exactly, and the next eleven (starting at index 1) exceed it by one.
        padding = [64] + [63] * 10 + [65] + [0] * 12
        ids = [f"ci-{i:03}" + "x" * n for i, n in enumerate(padding)]
        path = self.home / "jobs.json"
        path.write_text(json.dumps([{"id": k, "input": "ci.jsonl"} for k in ids]))
        self.cli("batch", path, "--script", script)
        client = MCP(self.args)
        self.addCleanup(client.close)
        expected = [client.tool("show", id=k) for k in ids]

        def size(items):
            return len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode())

        self.assertEqual(size(expected[:11]), 24576)
        self.assertEqual(size(expected[1:12]), 24577)
        exact = {"items": expected[:11], "next_after": ids[10]}
        over = {"items": expected[1:11], "next_after": ids[10]}
        self.assertEqual(client.tool("pending", details=True), exact)
        self.assertEqual(self.cli("pending", "--details", "--after", ids[0]), over)
        self.assertEqual(client.tool("pending", details=True, after=ids[0]), over)
        seen, after = [], ""
        while len(seen) < len(ids):
            page = client.tool("pending", details=True, after=after)
            self.assertEqual(page, self.cli("pending", "--details", "--after", after))
            items = page["items"]
            self.assertTrue(items)
            self.assertLessEqual(size(items), 24576)
            seen.extend(items)
            if len(seen) < len(ids):
                self.assertGreater(size(items + [expected[len(seen)]]), 24576)
                self.assertEqual(page["next_after"], items[-1]["id"])
                after = page["next_after"]
            else:
                self.assertIsNone(page["next_after"])
        self.assertEqual(seen, expected)

    def test_mcp_tools_and_invalid_source(self):
        session = MCP(self.args)
        try:
            with self.assertRaises(ValueError):
                session.tool("submit", id="a", input="ci.jsonl", script="x = ci.read(run)\ny = await llm.analyze(x)")
            with self.assertRaises(ValueError):
                session.tool("status", extra="forbidden")
            task = session.tool("submit", id="a", input="ci.jsonl")
            self.assertEqual(task["summary"]["matched"], 4)
            self.assertEqual(session.tool("pending")["items"][0]["id"], "a")
            self.assertTrue(session.tool("cancel", id="a", request=task["request"])["committed"])
        finally:
            session.close()

    def test_100_across_forced_restart(self):
        path = self.home / "batch.json"
        path.write_text(json.dumps([{"id": f"t{i:03}", "input": "ci.jsonl"} for i in range(100)]))
        result = self.cli("batch", path)
        self.assertEqual((result["created"],result["worker_limit"]), (100,4))
        self.assertEqual(len(self.cli("pending", "--after", "t049")["items"]), 50)
        self.fixture.unlink()  # recovery must not need the original input
        session = MCP(self.args)
        try:
            for item in result["items"][:37]:
                self.assertTrue(session.tool("resolve", id=item["id"], request=item["request"], answer="ok")["committed"])
        finally:
            session.close(crash=True)
        session = MCP(self.args)
        try:
            self.assertEqual(session.tool("status")["waiting"], 63)
            for item in result["items"]:
                committed=session.tool("resolve", id=item["id"], request=item["request"], answer="ok")["committed"]
                self.assertEqual(committed, item["id"] >= "t037")
            self.assertEqual(session.tool("status")["done"], 100)
            self.assertEqual(session.tool("pending")["items"], [])
        finally:
            session.close()

    def test_junit_import(self):
        cmd = [sys.executable, ROOT/"scripts/import_junit.py", "--home", self.home]
        data = (ROOT/"examples/junit.xml").read_bytes()
        first = sp.run(cmd+["fresh.jsonl"], input=data, capture_output=True, check=True)
        self.assertEqual(json.loads(first.stdout)["rows"], 4)
        self.assertNotIn("stack trace", (self.inputs/"fresh.jsonl").read_text())
        summary = self.cli("submit", "from-xml", "fresh.jsonl")["summary"]
        self.assertEqual(summary["top"], [{"signature":"Cart::stock","count":2,"duration_ms":1066}])
        for name, source in [("fresh.jsonl", data), ("../no.jsonl", data),
                             ("bad.jsonl", b"<testsuite><testcase>"), ("bad.jsonl", b"<!DOCTYPE a><a/>")]:
            self.assertNotEqual(sp.run(cmd+[name], input=source, capture_output=True).returncode, 0)
        self.assertFalse((self.inputs/"bad.jsonl").exists())

    def test_socket_restart(self):
        # Distinguish a host that disallows binding UNIX sockets from a runtime failure.
        try:
            with socket.socket(socket.AF_UNIX) as probe:
                probe.bind(str(self.home / "probe.sock"))
        except PermissionError as exc:
            if os.environ.get("MICA_REQUIRE_SOCKET") == "1":
                raise
            self.skipTest(f"host disallows Unix socket bind: {exc}")
        sock = self.home / "mica.sock"
        for _ in range(2):
            p=sp.Popen([*self.args, "daemon"], stderr=sp.PIPE)
            try:
                with socket.socket(socket.AF_UNIX) as c:
                    c.settimeout(3)
                    for _ in range(150):
                        if p.poll() is not None:
                            self.fail(p.stderr.read().decode())
                        try:
                            c.connect(str(sock))
                            break
                        except (FileNotFoundError, ConnectionRefusedError):
                            time.sleep(.02)
                    self.assertEqual(sock.stat().st_mode & 0o777,0o600)
                    # Three held frames must leave a worker for the fourth peer.
                    c.sendall(b"{")
                    with ExitStack() as stack:
                        for _ in range(2):
                            slow = stack.enter_context(socket.socket(socket.AF_UNIX))
                            slow.settimeout(3)
                            slow.connect(str(sock))
                            slow.sendall(b"{")
                        with socket.socket(socket.AF_UNIX) as ready:
                            ready.settimeout(3)
                            ready.connect(str(sock))
                            ready.sendall(frame("ping", {}, 23))
                            with ready.makefile("rb") as f:
                                self.assertEqual(json.loads(f.readline())["id"], 23)
                        # An idle peer can still finish its original request.
                        c.sendall(frame("ping", {}, 24)[1:])
                        with c.makefile("rb") as f:
                            self.assertEqual(json.loads(f.readline())["id"], 24)
            finally:
                if p.poll() is None:
                    p.terminate()
                p.wait(timeout=4)
                p.stderr.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
