"""Keep the public walkthrough and its two translations tied to measured behavior."""
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess as sp
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))
BIN = Path(os.environ.get("MICA_BIN", ROOT / "target/release/mica")).resolve()
DOCUMENTS = ("README.md", "README.zh-CN.md", "CONTRIBUTING.md")
FENCE = chr(96) * 3


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class Walkthrough(unittest.TestCase):
    def test_local_links_and_json(self):
        for name in DOCUMENTS:
            doc = read(name)
            # Only parse the local inline links and simple headings used here.
            for target in re.findall(r'\]\(([^)]+)\)', doc):
                path, _, anchor = target.partition("#")
                if "://" in path:
                    continue
                if path:
                    self.assertTrue((ROOT / path).is_file(), (name, path))
                if anchor:
                    headings = re.findall(r"^#+ (.+)$", read(path or name), re.M)
                    slugs = {h.lower().replace(" ", "-") for h in headings}
                    self.assertIn(anchor, slugs, name)
            for block in re.findall(FENCE + "json\n(.*?)\n" + FENCE, doc, re.S):
                json.loads(block)

    def test_independent_reports(self):
        data = json.loads(read("evidence/independent.json"))
        checks = data["checks_per_mica_batch"]
        self.assertEqual((data["inputs"], checks["verified"], checks["distinct_answers"]),
                         (100, 100, 100))
        self.assertEqual((checks["preserved"], checks["new_commits"], checks["duplicate_commits"]),
                         (37, 63, 0))
        samples = data["samples"]
        peaks = [rss for mode in ("one", "four") for stage in samples[mode].values()
                 for rss in stage["peak_rss_mib"]]
        self.assertEqual(max(peaks), data["max_mica_process_rss_mib"])
        self.assertLess(max(peaks), 256)
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'{max(peaks):.3f} MiB', doc)
            for number in (data["rows"], data["input_bytes"], checks["summary_bytes"],
                           checks["answer_bytes"]):
                self.assertIn(f"{number:,}", doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            for mode in ("stream", "retain", "one", "four"):
                for stage, metrics in samples[mode].items():
                    if stage == "batch" or mode == "four":
                        self.assertEqual(len(metrics["wall_ms"]), data["rounds"])
                        row = (f'| {median(metrics["wall_ms"]):.2f} ms | '
                               f'{median(metrics["peak_rss_mib"]):.3f} MiB |')
                        self.assertIn(row, doc)

    def test_batch_submission(self):
        data = json.loads(read("evidence/submission.json"))
        reference = json.loads(read("evidence/independent.json"))["checks_per_mica_batch"]
        self.assertEqual(data["receipts_sha256"], reference["receipts_sha256"])
        self.assertEqual((data["verified_per_run"], data["files"], data["workers"]), (100, 100, 1))
        inventory = json.loads(read("evidence/inventory.json"))
        for size, counts in inventory["versions"][data["version"]]["counts"].items():
            n = int(size)
            self.assertEqual(counts["cli"], counts["batch"])
            for mode, passes in (("single", n), ("batch", 1)):
                self.assertEqual(counts[mode], dict(directories=passes, entries=passes * n,
                                                    scans=n, writes=n, created=n))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn('| `mica_batch` |', doc)
            for size in inventory["compatibility"]["tools_list_bytes"].values():
                self.assertIn(f'{size:,}', doc)
            for mode, calls in (("cli", 0), ("individual", 100), ("batch", 1), ("details", 5)):
                metrics = data["samples"][mode]
                self.assertEqual(len(metrics["wall_ms"]), data["rounds"])
                self.assertLess(max(metrics["peak_rss_mib"]), 256)
                prefix = "| — | — |"
                if calls:
                    size = metrics["wire_bytes"][0]
                    self.assertEqual(metrics["wire_bytes"], [size] * data["rounds"])
                    self.assertEqual(metrics["calls"], [calls] * data["rounds"])
                    prefix = f'| {calls} | {size:,} |'
                row = (f'{prefix} {median(metrics["wall_ms"]):.2f} ms | '
                       f'{median(metrics["peak_rss_mib"]):.3f} MiB |')
                self.assertIn(row, doc)

    def test_selected_receipts(self):
        data = json.loads(read("evidence/selection.json"))
        prior = json.loads(read("evidence/submission.json"))
        self.assertEqual(data["receipts_sha256"], prior["receipts_sha256"])
        self.assertEqual((data["jobs"], data["waiting"], data["page_sizes"]), (100, 98, [43, 43, 12]))
        self.assertEqual(data["fallback_ids"], ["job-37", "job-22"])
        self.assertEqual(data["paged_checks"], [10, 50, 80, 100])
        lookup = data["deadline_lookup"]
        steps = {s["deadlines"]: (s["plain"], s["hint"]) for s in lookup["samples"] if s["jobs"] == 100}
        self.assertEqual(steps, {"none": (618, 14), "future": (618, 22), "due": (25, 24)})
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(lookup["command"], doc)
            for mode, sample in data["samples"].items():
                sizes, elapsed = set(), []
                for version in ("0.8.0", "0.8.1"):
                    runs = sample["versions"][version]
                    self.assertEqual(len(runs), data["rounds"])
                    sizes.update(r["wire_bytes"] for r in runs)
                    elapsed.append(f'{median(r["wall_ms"] for r in runs):.2f} ms')
                    self.assertLess(max(r["peak_rss_mib"] for r in runs), 256)
                    if mode == "100":
                        self.assertIn(f'{median(r["peak_rss_mib"] for r in runs):.3f} MiB', doc)
                self.assertEqual(len(sizes), 1)
                row = f'| {sample["calls"]} | {sizes.pop():,} | ' + ' | '.join(elapsed) + ' |'
                self.assertIn(row, doc)

    def test_recorded_benchmark_and_script(self):
        data = json.loads(read("evidence/benchmark.json"))
        peak = json.loads(read("evidence/peak.json"))
        scans = json.loads(read("evidence/scans.json"))
        rates = json.loads(read("evidence/rates.json"))
        latency = json.loads(read("evidence/latency.json"))
        self.assertEqual((rates["jobs_verified"], rates["different_order_from_failure_count"],
                          rates["without_failures"]), (100, 9, 16))
        recovery = json.loads(read("evidence/recovery.json"))
        retries = json.loads(read("evidence/resubmit.json"))
        signatures = json.loads(read("evidence/scan-cost.json"))
        pages = json.loads(read("evidence/page-cost.json"))
        retention = json.loads(read("evidence/retention.json"))
        replay = json.loads(read("evidence/settle.json"))["versions"]
        self.assertEqual(replay["0.4.2"]["reply_write_transactions"], {"commit": 100, "replay": 100})
        self.assertEqual(replay["0.4.3"]["reply_write_transactions"], {"commit": 100, "replay": 0})
        source = "\n".join(line for line in read("examples/triage.mica").splitlines()
                           if not line.startswith("#"))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(source, doc)
            self.assertIn(f'{rates["batch_peak_rss_mib"]:.3f} MiB', doc)
            self.assertIn("ci.by_failure_rate(rows, 2)", doc)
            self.assertIn("ci.at_least_ms(failed, 80)", doc)
            for stage, created in (("first", 100), ("replay", 0), ("mixed", 63)):
                sample = retries["measurements"]["samples"][stage]
                self.assertEqual((sample["created"], sample["input_scans"]), (created, 1))
                versions = ("0.7.2", "0.7.3")
                old, new = (sample[v] for v in versions)
                writes = [retries["builds"][v]["write_transactions"][stage] for v in versions]
                self.assertEqual(writes, [100, created])
                row = (f'| {created} | {writes[0]} → {writes[1]} | '
                       f'{median(old["wall_ms"]):.2f} → {median(new["wall_ms"]):.2f} ms | '
                       f'{median(old["batch_peak_rss_mib"]):.2f} → '
                       f'{median(new["batch_peak_rss_mib"]):.2f} MiB |')
                self.assertIn(row, doc)
            for shape in signatures["shapes"].values():
                summary = shape["summary"]
                self.assertEqual(summary["rows"], 512)
                old, new = (shape["versions"][v] for v in ("0.7.1", "0.7.2"))
                for sample in (old, new):
                    times = [t for trial in sample["ns_per_scan"] for t in trial]
                    self.assertEqual(len(times), 16)
                    self.assertEqual(median(times), sample["median_ns_per_scan"])
                    self.assertEqual(sample["owned_names"],
                                     sample["owned_at_parse"] + sample["inferred_key_copies"])
                row = (f'| {summary["matched"]} | {summary["groups"]} | '
                       f'{old["owned_names"]} → {new["owned_names"]} | '
                       f'{old["median_ns_per_scan"]/1000:.2f} → '
                       f'{new["median_ns_per_scan"]/1000:.2f} µs |')
                self.assertIn(row, doc)
            self.assertIn(signatures["command"], doc)
            for shape in ("short", "long"):
                sample = pages[shape]
                lengths = sample["page_lengths"]
                self.assertEqual((sample["jobs_verified"], sum(lengths)), (100, 100))
                old, new = (sample["versions"][v]["median"] for v in ("0.7.0", "0.7.1"))
                row = (f'| {sample["summary_bytes"]:,} | {len(lengths)} | '
                       f'{old["peak_rss_mib"]:.2f} → {new["peak_rss_mib"]:.2f} MiB | '
                       f'{old["wall_ms"]:.2f} → {new["wall_ms"]:.2f} ms |')
                self.assertIn(row, doc)
            for key in ("all_failures", "at_least_80_ms"):
                case = latency[key]
                self.assertEqual((case["jobs_verified"], case["input_scans"]), (100, 100))
                script = case["script"]
                row = (f'| [{script}](examples/{script}) | {case["waiting"]} | '
                       f'{case["waiting_summary_bytes"]:,} | {case["retained_summary_bytes"]:,} | '
                       f'{case["batch_peak_rss_mib"]:.3f} MiB |')
                self.assertIn(row, doc)
            for sample in retention["samples"]:
                keys = ("done", "waiting_summary_bytes", "retained_summary_bytes",
                        "retained_answer_bytes", "db_bytes")
                self.assertIn("| " + " | ".join(f"{sample[k]:,}" for k in keys) + " |", doc)
            for key in ("show_wire_bytes", "status_wire_bytes"):
                self.assertIn(f'{retention["samples"][-1][key]:,}', doc)
            self.assertIn(str(retention["comparison"]["samples"][-1]["status_wire_bytes"]), doc)
            self.assertIn(f'v{peak["version"]}', doc)
            self.assertIn(f'{peak["batch_peak_rss_mib"]:.3f} MiB', doc)
            for count, methods in recovery["waiting"].items():
                individual, details = methods["individual"], methods["details"]
                row = (f'| {count} | {individual["calls"]} | {details["calls"]} '
                       f'| {individual["total_bytes"]:,} | {details["total_bytes"]:,} |')
                self.assertIn(row, doc)
            for stage in ("commit", "replay", "read"):
                old, new = (replay[v]["median"][stage] for v in ("0.4.2", "0.4.3"))
                row = (f'| {old["wall_ms"]:.3f} ms | {new["wall_ms"]:.3f} ms '
                       f'| {old["peak_rss_mib"]:.3f} → {new["peak_rss_mib"]:.3f} MiB |')
                self.assertIn(row, doc)
            for layout in scans["layouts"].values():
                for version, case in layout.items():
                    self.assertIn("v" + version, doc)
                    m = case["median"]
                    row = (f'| {case["measured_scan_calls"]} | {m["cpu_ms"]:.3f} ms '
                           f'| {m["wall_ms"]:.3f} ms | {m["batch_peak_rss_mib"]:.3f} MiB |')
                    self.assertIn(row, doc)
            for case in peak["fixtures"].values():
                self.assertIn(str(case["summary_bytes"]), doc)
            for mode in data["medians"].values():
                self.assertIn(f'{mode["peak_rss_mib"]:.3f} MiB', doc)
                self.assertIn(f'{mode["wall_ms"]:.2f} ms', doc)
            self.assertIn(f'{data["input_bytes_per_round"]:,}', doc)

    def test_replay_and_diagram(self):
        log = sp.check_output([sys.executable, ROOT / "examples/replay.py"],
                              text=True, timeout=45)
        self.assertEqual(log, read("evidence/replay.txt"))
        for name in DOCUMENTS[:2]:
            self.assertIn(log, read(name))
        chart = ET.parse(ROOT / "docs/assets/restart.svg")
        cells = chart.find(".//*[@id='jobs-at-restart']")
        self.assertEqual(len(cells.findall("{*}rect")), 37)
        self.assertEqual(len(cells.findall("{*}circle")), 63)
        self.assertEqual(len(cells), 100)

    def test_size_batch(self):
        from hashlib import sha256
        from statistics import median
        from size_batch import fixtures
        from sum_files import summarize
        from independent import encode

        data = json.loads(read("evidence/size-batch.json"))
        with tempfile.TemporaryDirectory() as tmp:
            jobs, expected, _ = fixtures(Path(tmp))
            for job in jobs:
                with (Path(tmp) / "inputs" / job["input"]).open("rb") as lines:
                    self.assertEqual(summarize(lines), expected[job["id"]])
            wanted = [dict(**j, summary=expected[j["id"]]) for j in jobs]
            raw = encode(dict(input_scans=len(jobs), items=wanted)) + b"\n"
            self.assertEqual(sha256(raw).hexdigest(), data["stdout_sha256"])
        checked = data["verified"]
        self.assertEqual(len(jobs), 100)
        self.assertEqual((checked["verified"], checked["distinct_answers"]), (100, 100))
        self.assertEqual((checked["preserved"], checked["new_commits"],
                          checked["duplicate_commits"]), (37, 63, 0))
        self.assertEqual(checked["summary_bytes"], sum(len(encode(s)) for s in expected.values()))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(f'{len(raw):,}', doc)
            for mode, runs in data["samples"].items():
                self.assertEqual(len(runs), 3)
                if mode == "stored":
                    for sample in runs:
                        self.assertIn(f'{sample["db_bytes_after_replay"]:,}', doc)
                    runs = [s["batch"] for s in runs]
                else:
                    self.assertTrue(all(s["stdout_bytes"] == len(raw) for s in runs))
                rss = "batch_peak_rss_mib" if mode == "stored" else "peak_rss_mib"
                self.assertIn(f'{median(s["wall_ms"] for s in runs):.3f} ms', doc)
                self.assertIn(f'{median(s[rss] for s in runs):.3f} MiB', doc)

    def test_embedded(self):
        from hashlib import sha256
        from handoff import cases, line
        from select_rows import SCRIPTS

        data = json.loads(read("evidence/embedded.json"))
        self.assertEqual(data["model_calls"], 0)
        self.assertEqual([(r["input"], r["copies"]) for r in data["results"]],
                         [(k, n) for k in SCRIPTS for n in (1, 256)])
        for row in data["results"]:
            _, raw, expected = next(cases(row["input"]))
            want = b"".join(line(r) for r in expected) * row["copies"]
            self.assertEqual(len(raw) * row["copies"], row["input_bytes"])
            self.assertEqual((len(want), sha256(want).hexdigest()), (row["output_bytes"], row["output_sha256"]))
            values = []
            for mode in ("compile_run", "reuse", "python", "direct"):
                samples = row["ns"][mode]
                self.assertEqual(len(samples), 4)
                self.assertGreater(min(samples), 0)
                self.assertEqual(row["median_us"][mode], median(samples) / 1000)
                values.append(f"{median(samples) / 1000:,.2f}")
            for name in DOCUMENTS[:2]:
                doc = read(name)
                self.assertIn("| " + " | ".join(values) + " |", doc)
                self.assertIn("python3 examples/embedded.py", doc)
                self.assertIn("\n# Mica\n", doc)
                self.assertIn('mica = { package = "mica-runtime", path = "../mica" }', doc)
                self.assertIn("use mica::Program;", doc)
                self.assertIn("use mica_runtime::Program;", doc)

    def test_same_call(self):
        from paid_check import trial

        saved = json.loads(read("evidence/paid-check.json"))
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(saved, trial(Path(folder)))
        self.assertEqual([item["decision"] for item in saved["cases"]], ["clear", "review"])
        for item in saved["cases"]:
            self.assertEqual(item["separate_test_counts"], [1, 1])
            self.assertEqual(item["staged_bytes"], 86)
        self.assertEqual(saved["rejected_stdout_bytes"], 0)
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn("git clone https://github.com/coderneme/mica.git", doc)
            self.assertIn(read("examples/paid-check.mica"), doc)
            self.assertIn("python3 examples/paid_check.py", doc)
            for entry in saved["manual_bytes"].values():
                for item in ("fresh", "reused"):
                    self.assertIn(str(entry[item]), doc)

    def test_decision(self):
        from decision import action, stages
        from review import count_large_js

        samples = json.loads(read("evidence/decision.json"))
        self.assertEqual((samples["model_calls"], samples["external_actions"]), (0, 0))
        self.assertEqual(samples["stages"], ["first", "reuse", "change"])
        self.assertEqual(samples["decisions"], ["clear", "review", "split"])
        data = stages()
        self.assertEqual(samples["limits"], [limit for _, limit, _ in data])
        self.assertEqual(samples["input_bytes"], [len(raw) for raw, _, _ in data])
        self.assertEqual(samples["hits"], [0, 1, 2])
        for i, (raw, limit, expected) in enumerate(data):
            hits = count_large_js(map(json.loads, raw.splitlines()), limit)
            self.assertEqual((hits, expected), (samples["hits"][i],) * 2)
            self.assertEqual(action(hits), samples["decisions"][i])
        for origin in ("bytes", "records"):
            values = []
            for mode in ("rust", "python", "report", "matched"):
                key = f"{mode}_{origin}"
                rounds = samples["ns"][key]
                self.assertEqual([len(row) for row in rounds], [3] * 4)
                us = median(map(sum, rounds)) / 1000
                self.assertEqual(samples["median_total_us"][key], us)
                values.append(f"{us:.2f}")
            for name in DOCUMENTS[:2]:
                doc = read(name)
                self.assertIn("| " + " | ".join(values) + " |", doc)
                self.assertIn("python3 examples/decision.py", doc)
                self.assertIn("Program::matched", doc)

    def test_review(self):
        from review import decide, review

        saved = json.loads(read("evidence/review.json"))
        self.assertEqual((saved["model_calls"], saved["external_actions"]), (0, 0))
        with self.assertRaises(ValueError):
            decide(1, None)
        decisions = [(0, "done", "clear"), (1, "waiting", "split"), (1, "waiting", "allow")]
        for expected, actual, recorded in zip(decisions, review(), saved["cases"], strict=True):
            self.assertFalse(actual["rounds"])
            row = actual["outcome"]
            # File sizes vary with SQLite builds.
            self.assertGreater(row["stored_bytes"]["jobs.sqlite"], 0)
            for key in ("input", "hits", "submitted", "final", "stdout_bytes"):
                self.assertEqual(row[key], recorded["outcome"][key])
            self.assertEqual((row["hits"], row["submitted"], row["final"]), expected)
            self.assertEqual(list(row["stdout_bytes"])[1:], ["submit", "pending", "resolve", "replay", "show"]
                             if row["hits"] else ["submit"])
            self.assertEqual(len(recorded["rounds"]), 4)
            if row["final"] == "split":
                for name in DOCUMENTS[:2]:
                    doc = read(name)
                    for field in ("function_ms", "run_ms", "stored_ms", "retry_child_ms"):
                        self.assertIn(f'{median(r[field] for r in recorded["rounds"]):.3f}', doc)
                    self.assertIn(f'{recorded["outcome"]["stored_bytes"]["jobs.sqlite"]:,}', doc)

    def test_brief(self):
        from brief import GUIDE, TOOLS, body, header
        from brief_cost import HELPER, receive, report, scripts
        from question import load_questions

        _, questions = load_questions()
        cmd = [sys.executable, ROOT / "examples/brief.py"]
        saved = json.loads(read("evidence/brief-cost.json"))
        self.assertEqual(saved["model_calls"], 0)
        self.assertIsNone(saved["generation_tokens"])
        self.assertIsNone(saved["first_try_accuracy"])
        self.assertLess(len(GUIDE.encode()), saved["original_guide_bytes"])
        names = set(re.findall(r"jsonl\.([a-z_]+)\(", GUIDE))
        used = {op for row in json.loads(read("evidence/short-queries.json"))["results"]
                for op in re.findall(r"jsonl\.([a-z_]+)\(", row["script"])}
        self.assertEqual(names, used)
        first, second = saved["tasks"]
        self.assertEqual([len(r["checks"]) for r in (first, second)], [6, 4])
        for row in saved["tasks"]:
            task = row["id"]
            question, path = questions[task]
            payload = body(question, path.read_bytes())
            self.assertEqual(sp.check_output([*cmd, "--follow-up", task]), payload)
            self.assertEqual(row["question_bytes"] + row["input_bytes"], len(payload))
            self.assertEqual(sp.check_output([*cmd, task]), header(TOOLS["mica"]) + payload)
            for tool, intro in dict(TOOLS, function=HELPER).items():
                if tool != "function":
                    self.assertEqual(sp.check_output([*cmd, "--tool", tool, task]), header(intro) + payload)
                result = row["exchanges"][tool]
                self.assertEqual(result["header"], len(header(intro)))
                self.assertEqual(result["answer"], len(scripts(task)[tool].encode()))
                self.assertEqual(result["follow_up"], len(payload) + result["answer"] + row["result_bytes"])
                self.assertEqual(result["fresh"], result["header"] + result["follow_up"])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn("python3 examples/brief.py --follow-up tool-units", doc)
            self.assertIn("python3 examples/brief_cost.py", doc)
            for tool, a in first["exchanges"].items():
                b = second["exchanges"][tool]
                cells = [a["header"], a["answer"], b["answer"], a["fresh"],
                         a["fresh"] + b["fresh"], a["fresh"] + b["follow_up"]]
                self.assertIn("| " + " | ".join(f"{n:,}" for n in cells) + " |", doc)
            err = first["repair"]
            extra = err["first_bytes"] + len(err["feedback"].encode())
            self.assertIn(f'{first["exchanges"]["mica"]["fresh"] + extra:,}', doc)
        with self.assertRaises(ValueError):
            receive(b'[{"key":"a","sum":true}]', [dict(key="a", sum=1)])
        # Daily checks have no jq dependency. The optional replay also checks jq.
        for row in saved["tasks"]:
            row["exchanges"].pop("jq")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(report(Path(tmp)), saved)

    def test_questions(self):
        from question import GUIDE

        catalog = json.loads(read("examples/tasks.json"))
        self.assertEqual(len(catalog["tasks"]), 30)
        for task in catalog["tasks"]:
            # The public handout contains just the shared rules, one question and its raw input.
            heading = f'{catalog["instructions"]}\n\n{GUIDE}\n\n{task["question"]}\n\nInput (JSONL)\n'
            data = (ROOT / "examples" / task["input"]).read_bytes()
            cmd = [sys.executable, ROOT / "examples/question.py", task["id"]]
            self.assertEqual(sp.check_output(cmd), heading.encode() + data, task["id"])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn("python3 examples/question.py tool-units", doc)
            self.assertIn("python3 examples/check_answer.py --vary tool-units < answer.mica", doc)

    def test_missing_fields(self):
        from collections import Counter

        # Change one selector in the published short queries, even for repeated fields.
        roles = Counter()
        with tempfile.TemporaryDirectory() as tmp:
            for case in json.loads(read("evidence/short-queries.json"))["results"]:
                data = (ROOT / "examples" / case["input"]).read_bytes()
                script = case["script"]
                for line in script.splitlines():
                    for hit in re.finditer(r"(?<=[( ])\.\w+", line.partition('"')[0]):
                        field = hit.group() + "_x"
                        changed = line[:hit.start()] + field + line[hit.end():]
                        source = script.replace(line, changed, 1)
                        p = sp.run([BIN, "--home", tmp, "run", "-e", source],
                                   input=data, capture_output=True)
                        self.assertEqual((p.returncode, p.stdout), (1, b""), source)
                        message = json.loads(p.stderr)["error"]
                        error = re.fullmatch(r"invalid record at row 1: missing ([a-z ]+) field "
                                             r"(\.\w+) at line 1 column \d+", message)
                        self.assertIsNotNone(error, message)
                        self.assertEqual(error[2], field)
                        roles[error[1]] += 1
        self.assertEqual(roles, {"grouping": 30, "sum": 14, "integer": 11, "text filter": 12})

    def check_top_only(self, family, expected):
        from check_answer import varied_samples
        from short_queries import query
        from tasks import answer, task_inputs

        cases = full_bytes = list_bytes = truncated = 0
        with tempfile.TemporaryDirectory() as tmp:
            for task, path in task_inputs():
                if not task.startswith(family + "-"):
                    continue
                cmd = [BIN, "--home", tmp, "run", "-e", query(task)]
                for label, data in varied_samples(task, path.read_bytes()):
                    full = sp.check_output(cmd, input=data)
                    top = sp.check_output([*cmd, "--top-only"], input=data)
                    ref = answer(task, data)
                    self.assertEqual(json.loads(full)["top"], ref["top"], (task, label))
                    wanted = json.dumps(ref["top"], ensure_ascii=False, separators=(",", ":"))
                    self.assertEqual(top, (wanted + "\n").encode(), (task, label))
                    cases += 1
                    full_bytes += len(full)
                    list_bytes += len(top)
                    truncated += ref["groups"] > len(ref["top"])
        self.assertEqual((cases, full_bytes, list_bytes, truncated), expected)

    def test_top_files(self):
        self.check_top_only("file", (32, 5375, 1330, 6))

    def test_top_tools(self):
        self.check_top_only("tool", (23, 3995, 1302, 9))

    def test_top_tests(self):
        self.check_top_only("test", (36, 6941, 2045, 15))

    def test_short_plans(self):
        from short_queries import query
        from tasks import cases

        for task, _, full, _ in cases():
            expected = sp.check_output([BIN, "check", "-e", full])
            self.assertEqual(sp.check_output([BIN, "check", "-e", query(task)]), expected, task)

    def test_short_queries(self):
        from collections import Counter
        from short_queries import report

        data = json.loads(read("evidence/short-queries.json"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(report(Path(tmp)), data)
        rows = data["results"]
        self.assertEqual(rows[0]["script"], read("examples/size-short.mica"))
        self.assertEqual((len(rows), data["checks"]), (30, 91))
        self.assertEqual(Counter(v for r in rows for v in r["verified"]),
                         dict(original=30, extended=30, boundary=20, varied=11))
        self.assertTrue(all(r["short_bytes"] < r["full_bytes"] for r in rows))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(rows[0]["script"].strip(), doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            for key in ("full_bytes", "short_bytes"):
                self.assertIn(f'{data[key]:,}', doc)

    def test_combined_filters(self):
        from filters import report

        data = json.loads(read("evidence/filters.json"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(report(Path(tmp)), data)
            self.assertEqual({p.name for p in Path(tmp).iterdir()}, {f".scan-{i}.lock" for i in range(4)})
            script = Path(tmp) / "filter.mica"
            for case in data["cases"]:
                script.write_text(case["script"])
                plan = sp.check_output([BIN, "check", "--code", case["script"]])
                self.assertEqual(plan, sp.check_output([BIN, "check", script]))
            example = ROOT / "examples/slow-checks.mica"
            raw = (ROOT / "examples/usage.jsonl").read_bytes()
            output = sp.check_output([BIN, "--home", tmp, "run", example], input=raw)
            self.assertEqual(json.loads(output), data["cases"][1]["both"])
            inline = [BIN, "--home", tmp, "run", "-e", example.read_text().strip()]
            self.assertEqual(sp.check_output(inline, input=raw), output)
        counts = [(r["equals_only"], r["at_least_only"], r["both"]["matched"]) for r in data["cases"]]
        self.assertEqual(counts, [(2, 2, 1), (4, 5, 3), (4, 4, 3)])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f"query='{example.read_text().strip()}'", doc)
            self.assertIn('mica check --code "$query"', doc)
            self.assertIn('run -e "$query" < examples/usage.jsonl', doc)
            self.assertIn("python3 examples/filters.py", doc)
            for a, b, c in counts:
                self.assertIn(f"| {a} | {b} | {c} |", doc)

    def test_jq_rankings(self):
        # jq is optional. The standalone driver executes both jq programs.
        from hashlib import sha256
        from jq_rank import answers, query, variants

        data = json.loads(read("evidence/jq-rank.json"))
        docs = [read(name) for name in DOCUMENTS[:2]]
        rows = data["results"]
        self.assertEqual(len(rows), 15)
        for doc in docs:
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(f"jq -nc '{query('usage.jsonl')}' < examples/usage.jsonl", doc)
            self.assertIn(query("usage.jsonl", groups=True).split("| to_entries\n")[1], doc)
        with tempfile.TemporaryDirectory() as tmp:
            for case, row in zip(variants(), rows, strict=True):
                name, variant, raw, script, args = case
                self.assertEqual((name, variant), (row["input"], row["variant"]))
                self.assertEqual(query(name), data["queries"][name])
                self.assertEqual(query(name, groups=True), data["with_groups"][name])
                self.assertEqual(sha256(raw).hexdigest(), row["input_sha256"])
                expected = answers(raw, args)
                out = sp.check_output([BIN, "--home", tmp, "run", "-e", script], input=raw)
                self.assertEqual(out, expected["mica"])
                summary = json.loads(out)
                for key in ("top", "rows", "matched", "groups"):
                    self.assertEqual(row[key], summary[key])
                sizes = {k: len(v) for k, v in expected.items()}
                self.assertEqual(sizes, row["stdout_bytes"])
                self.assertEqual(sizes["jq_groups"] - sizes["jq"], 19)
                if variant not in ("original", "repeated"):
                    self.assertNotIn("runs", row)
                    continue
                line = f'| {row["rows"]:,} |'
                for mode in ("mica", "jq"):
                    runs = row["runs"][mode]
                    self.assertEqual([s["stdout_bytes"] for s in runs], [sizes[mode]] * 4)
                    line += f' {median(s["wall_ms"] for s in runs):.2f} ms |'
                for doc in docs:
                    self.assertIn(line + ' ' + ' / '.join(map(str, sizes.values())) + ' |', doc)
        for name in data["queries"]:
            by_case = {r["variant"]: r for r in rows if r["input"] == name}
            self.assertEqual(by_case["no_match"]["top"], [])
            five, six = by_case["five"], by_case["cutoff"]
            self.assertEqual((five["groups"], six["groups"]), (5, 6))
            self.assertEqual(len(five["top"]), 5)
            self.assertEqual(five["top"], six["top"])
        for mode in ("mica", "jq"):
            peak = max(s["peak_rss_mib"] for r in rows if "runs" in r for s in r["runs"][mode])
            for doc in docs:
                self.assertIn(f"{peak:.3f} MiB", doc)

    def test_select_rows(self):
        from hashlib import sha256
        from handoff import cases, line
        from select_rows import SCRIPTS, verify

        saved = json.loads(read("evidence/select-rows.json"))
        self.assertEqual(saved["compared"], ["mica", "jq_staged"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(verify(Path(tmp)), saved["results"])
        rejected = [r for r in saved["results"] if r["rejected"]]
        self.assertEqual((len(saved["results"]), len(rejected)), (18, 8))
        self.assertTrue(all(r["discarded_lines"] == r["delivered"] == 0 for r in rejected))
        cost = json.loads(read("evidence/select-cost.json"))
        self.assertEqual((saved["model_calls"], cost["model_calls"]), (0, 0))
        self.assertEqual([(m["source"], m["copies"]) for m in cost["measurements"]],
                         [(k, n) for k in SCRIPTS for n in (1, 256)])
        for m in cost["measurements"]:
            kind = m["source"]
            _, data, expected = next(cases(kind))
            data *= m["copies"]
            expected *= m["copies"]
            self.assertEqual(m["input_sha256"], sha256(data).hexdigest())
            self.assertEqual((m["rows"], m["input_bytes"]), (data.count(b"\n"), len(data)))
            self.assertEqual(m["delivered"], len(expected))
            with tempfile.TemporaryDirectory() as home:
                raw = sp.check_output([BIN, "--home", home, "run", ROOT / "examples" / SCRIPTS[kind]], input=data)
            self.assertEqual(raw, b"".join(line(row) for row in expected))
            modes = ["mica", "jq", "jq_staged", "python", "in_process"]
            self.assertEqual(list(m["runs"]), modes)
            values = []
            for mode, runs in m["runs"].items():
                self.assertEqual(len(runs), 4)
                for r in runs:
                    self.assertEqual(r["stdout_bytes"], len(raw))
                    self.assertGreaterEqual(r["delivered_ms"], r["wall_ms"])
                    self.assertEqual("peak_rss_mib" in r, mode != "in_process")
                values.append(f'{median(r["delivered_ms"] for r in runs):.3f}')
            for name in DOCUMENTS[:2]:
                doc = read(name)
                self.assertIn(f'| {" | ".join(values)} |', doc)
                self.assertIn("python3 examples/select_rows.py --compare", doc)
                self.assertIn(read("examples/paths.mica").strip(), doc)

    def test_handoff(self):
        from handoff import receive, report

        with tempfile.TemporaryDirectory() as tmp:
            actual = report(Path(tmp))
        saved = json.loads(read("evidence/handoff.json"))
        self.assertEqual(saved.pop("jq_version"), "jq-1.7.1")
        self.assertEqual(len(saved["results"]), 18)
        for row in saved["results"]:
            accepted = row["expected"] is not None
            self.assertEqual(row.pop("jq_checked"), row["python"])
            if accepted:
                self.assertEqual(row.pop("jq"), row["python"])
            else:
                self.assertEqual(row["python"], dict(rejected=True, delivered=0, discarded_lines=1))
                self.assertEqual(row["mica"], dict(rejected=True, discarded_lines=0))
        self.assertEqual(actual, saved)
        for kind in ("files", "usage"):
            cases = {r["case"]: r for r in saved["results"] if r["source"] == kind}
            original = cases["original"]
            self.assertNotEqual(original["expected"], cases["reverse"]["expected"])
            self.assertEqual(original["mica"], cases["reverse"]["mica"])
            self.assertEqual(original["mica"]["groups"], cases["repeat"]["mica"]["groups"])
            self.assertEqual(cases["repeat"]["python"]["delivered"], original["python"]["delivered"]+1)
        self.assertEqual(cases["original"]["mica"]["groups"], 4)
        self.assertEqual(cases["original"]["python"]["delivered"], 5)

        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn("python3 examples/handoff.py --jq", doc)
            self.assertIn("jq -c 'select(.bytes >= 1024) | {path,bytes}' < examples/files.jsonl", doc)
            self.assertIn('{"path":"app.js","bytes":4096}', doc)
        want = [dict(path="a", bytes=1024)]
        ok = sp.CompletedProcess([], 0, b'{"bytes": 1024, "path":"a"}\n')
        self.assertEqual(receive(ok, want)["delivered"], 1)
        for raw in (b'', ok.stdout * 2, b'{"bytes":1024.0,"path":"a"}\n',
                    b'{"path":"a","bytes":1024,"extra":"x"}\n'):
            with self.assertRaises(ValueError):
                receive(sp.CompletedProcess([], 0, raw), want)
        with self.assertRaises(ValueError):
            receive(sp.CompletedProcess([], 1, b"", b"unrelated error"), None, diagnostic=b"bad fields")

    def test_named_sum(self):
        from named_sum import report

        expected = json.loads(read("evidence/named-sum.json"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(report(Path(tmp)), expected)
        cases = expected["results"]
        self.assertEqual([(r["all_scopes"], r["summary"]["top"][0]["sum"]) for r in cases[:3]],
                         [(8212, 8192), (0, 5), (95, 80)])
        self.assertEqual([(r["summary"]["matched"], r["summary"]["top"]) for r in cases[3:5]],
                         [(3, [dict(key="test", sum=0)]), (0, [])])
        seven, eight = cases[5:]
        for side in ("by_key", "by_scope"):
            self.assertEqual(seven[side], eight[side])
            self.assertEqual((seven[side]["groups"], seven[side]["listed"]), (21, []))
        self.assertEqual([r["summary"]["top"][0]["sum"] for r in (seven, eight)], [7, 8])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(cases[1]["script"], doc)
            self.assertIn('run --top-only examples/test-units.mica < examples/usage.jsonl', doc)
            self.assertIn('python3 examples/named_sum.py', doc)
            self.assertIn('[{"key":"test","sum":5}]', doc)

    def test_sum_cost(self):
        from hashlib import sha256
        from io import BytesIO
        from sum_cost import ARGS, TOOLS, cases, commands, encode, rank, rotations
        from tasks import answer

        data = json.loads(read("evidence/sum-cost.json"))
        self.assertEqual(data["model_calls"], 0)
        self.assertEqual(data["order"], [list(order) for _, order in rotations()])
        self.assertEqual(len(data["results"]), 12)
        docs = [read(name) for name in DOCUMENTS[:2]]
        peaks = dict.fromkeys(TOOLS, 0)
        with tempfile.TemporaryDirectory() as tmp:
            for case, row in zip(cases(), data["results"], strict=True):
                task, variant, raw = case
                self.assertEqual((row["id"], row["variant"]), (task, variant))
                self.assertEqual(row["input_sha256"], sha256(raw).hexdigest())
                ref = answer(task, raw)
                self.assertEqual({k: row[k] for k in ref}, ref)
                expected = encode(ref["top"])
                self.assertEqual(row["stdout_bytes"], len(expected))
                self.assertEqual(rank(BytesIO(raw), *ARGS[task]), expected)
                cmd = commands(Path(tmp), task)
                # jq stays optional. Reproduce the Mica and Python outputs without timing.
                for mode in ("mica", "python"):
                    self.assertEqual(sp.check_output(cmd[mode], input=raw), expected)
                if variant in ("tie", "below"):
                    self.assertNotIn("runs", row)
                    keys = [entry["key"] for entry in ref["top"]]
                    self.assertEqual(keys, ["a", "a, b", "b"] if variant == "tie" else [])
                    continue

                runs = row["runs"]
                timings = []
                for mode in TOOLS:
                    self.assertEqual([s["stdout_bytes"] for s in runs[mode]], [len(expected)] * 3)
                    peaks[mode] = max(peaks[mode], *(s["peak_rss_mib"] for s in runs[mode]))
                    timings.append(median(s["wall_ms"] for s in runs[mode]))
                self.assertEqual(len(runs["in_process_ms"]), 3)
                timings.append(median(runs["in_process_ms"]))
                fragment = f'| {ref["rows"]:,} | {len(expected)} |' + "".join(f" {v:.3f} |" for v in timings)
                for doc in docs:
                    self.assertIn(fragment, doc)
        for doc in docs:
            for mode in TOOLS:
                self.assertIn(f'{peaks[mode]:.3f} MiB', doc)
                self.assertIn(f'{median(s["wall_ms"] for s in data["controls"][mode]):.3f} ms', doc)
            self.assertIn("run --top-only examples/size-short.mica < examples/files.jsonl", doc)
            self.assertIn(encode(data["results"][0]["top"]).decode().strip(), doc)
            self.assertIn("python3 examples/sum_cost.py", doc)
            self.assertIn("16,311", doc)
            self.assertIn("4,677", doc)

    def test_filter_cost(self):
        from hashlib import sha256
        from io import BytesIO
        from filter_cost import cases, PYTHON, summarize

        data = json.loads(read("evidence/filter-cost.json"))
        actual = list(cases())
        self.assertEqual([len(raw.splitlines()) for _, _, raw, *_ in actual],
                         [6, 1536, 8, 2048, 7, 1792])
        self.assertEqual(data["rounds"], 4)
        self.assertEqual(data["flags"], PYTHON[1:])
        reference = json.loads(read("evidence/tasks-0.17.json"))
        self.assertEqual(data["version"], reference["version"])
        self.assertEqual(data["mica_sha256"], reference["binary_sha256"])
        self.assertEqual(set(data["controls"]), {"mica", "python"})
        docs = [read(name) for name in DOCUMENTS[:2]]
        for doc in docs:
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn("python3 -S -B examples/count_filtered.py stage check duration_ms 50 tool", doc)
        results = data["results"]
        for mode, controls in data["controls"].items():
            self.assertEqual(len(controls), 4)
            peak = max(s["peak_rss_mib"] for r in results for s in r["runs"][mode])
            for doc in docs:
                self.assertIn(f'{median(s["wall_ms"] for s in controls):.3f} ms', doc)
                self.assertIn(f'{peak:.3f} MiB', doc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "query.mica"
            for case, record in zip(actual, results, strict=True):
                name, copies, raw, script, args, expected = case
                path.write_text(script)
                self.assertEqual((name, copies), (record["input"], record["copies"]))
                self.assertEqual(sha256(raw).hexdigest(), record["input_sha256"])
                self.assertEqual(sha256(expected).hexdigest(), record["stdout_sha256"])
                self.assertEqual(len(expected), record["stdout_bytes"])
                summary = json.loads(expected)
                for key in ("rows", "matched", "input_bytes"):
                    self.assertEqual(summary[key], record[key])
                self.assertEqual(summarize(BytesIO(raw), *args), expected)
                for cmd in ([BIN, "--home", tmp, "run", path],
                            [*PYTHON, ROOT / "examples/count_filtered.py", *args]):
                    self.assertEqual(sp.check_output(cmd, input=raw), expected)
                runs = record["runs"]
                times = []
                for mode in ("mica", "python"):
                    self.assertEqual([s["stdout_bytes"] for s in runs[mode]], [len(expected)] * 4)
                    times.append(median(s["wall_ms"] for s in runs[mode]))
                self.assertEqual(len(runs["in_process_ms"]), 4)
                times.append(median(runs["in_process_ms"]))
                row = f'| {record["rows"]:,} |' + "".join(f" {ms:.3f} ms |" for ms in times)
                for doc in docs:
                    self.assertIn(row, doc)

    def test_adjustment(self):
        script = """rows = jsonl.read(run)
selected = jsonl.at_least(rows, .units, -2)
totals = jsonl.sum_by(selected, .tool, .units, 2)
return report(run, totals)"""
        for name in DOCUMENTS[:2]:
            self.assertIn(script, read(name))
            self.assertIn("line 3, argument 4 (limit) must be an integer from 1 to 20", read(name))
        data = (ROOT / "examples/usage.jsonl").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.mica"
            for lower, matched, top in [
                ("-2", 7, [("lint", 9), ("build", 8)]),
                ("-1", 6, [("build", 10), ("lint", 9)]),
            ]:
                path.write_text(script.replace("-2", lower))
                output = sp.check_output([BIN, "--home", tmp, "run", path], input=data)
                result = json.loads(output)
                self.assertEqual(result["matched"], matched)
                self.assertEqual(result["top"], [dict(key=k, sum=n) for k, n in top])

    def test_script_tasks(self):
        from hashlib import sha256
        from statistics import median
        from tasks import cases

        data = json.loads(read("evidence/tasks.json"))
        questions = (ROOT / "examples/tasks.json").read_bytes()
        self.assertEqual(sha256(questions).hexdigest(), data["questions_sha256"])
        self.assertEqual(data["reference_passes"], 30)
        self.assertEqual(data["model_calls"], 0)
        self.assertIsNone(data["first_try_accuracy"])
        self.assertIsNone(data["generation_tokens"])
        results = data["results"]
        self.assertEqual(len(results), 30)
        self.assertEqual(len({row["script"] for row in results}), 30)
        self.assertEqual(sum("sum_by" in row["summary"] for row in results), 14)
        self.assertEqual(sum("only_key" in row["summary"] for row in results), 8)
        self.assertEqual(data["max_run_rss_mib"], max(r["peak_rss_mib"] for r in results))
        self.assertEqual(data["run_wall_median_ms"], median(r["wall_ms"] for r in results))
        self.assertEqual(len(data["version_controls"]), 8)
        self.assertEqual(data["version_wall_median_ms"], median(r["wall_ms"] for r in data["version_controls"]))
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "answer.mica"
            for (task, source, program, expected), record in zip(cases(), results, strict=True):
                with self.subTest(task=task):
                    self.assertEqual((task, source.name, program), (record["id"], record["input"], record["script"]))
                    raw = source.read_bytes()
                    self.assertEqual(sha256(raw).hexdigest(), record["input_sha256"])
                    self.assertEqual(expected, record["expected"])
                    script.write_text(program)
                    out = sp.check_output([BIN, "--home", tmp, "run", script], input=raw)
                    inline = sp.check_output([BIN, "--home", tmp, "run", "-e", program], input=raw)
                    self.assertEqual(inline, out)
                    self.assertEqual(len(out), record["stdout_bytes"])
                    summary = json.loads(out)
                    self.assertEqual(summary, record["summary"])
                    self.assertEqual({k:summary[k] for k in expected}, expected)
        saved = [json.loads(read(f"evidence/tasks-{version}.json")) for version in ("0.17", "0.18")]
        self.assertEqual(saved[1]["invocation"], "run -e")
        for run in saved:
            self.assertEqual(run["questions_sha256"], data["questions_sha256"])
            self.assertEqual([(r["id"], r["stdout_bytes"]) for r in run["results"]],
                             [(r["id"], r["stdout_bytes"]) for r in results])
            self.assertEqual(run["model_calls"], 0)
            self.assertIsNone(run["first_try_accuracy"])
            self.assertIsNone(run["generation_tokens"])
            self.assertEqual(run["run_wall_median_ms"], round(median(r["wall_ms"] for r in run["results"]), 3))
            self.assertEqual(run["max_run_rss_mib"], max(r["peak_rss_mib"] for r in run["results"]))
            times = [r["wall_ms"] for r in run["version_controls"]]
            self.assertEqual((len(times), sum(t > 5 for t in times)), (8, 1))
            self.assertEqual(run["version_wall_median_ms"], median(times))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(read("examples/size.mica").strip(), doc)
            self.assertIn("30/30", doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(f'{data["run_wall_median_ms"]:.2f} ms', doc)
            self.assertIn(f'{data["version_wall_median_ms"]:.3f} ms', doc)
            self.assertIn(f'{data["max_run_rss_mib"]:.3f} MiB', doc)
            self.assertIn("python3 examples/tasks.py --inline", doc)
            for run in saved:
                row = (f'| {run["version_wall_median_ms"]} ms | {run["run_wall_median_ms"]:.3f} ms '
                       f'| {run["max_run_rss_mib"]:.3f} MiB |')
                self.assertIn(row, doc)
                self.assertIn(f'{max(r["wall_ms"] for r in run["version_controls"]):.3f} ms', doc)

    def test_script_contrasts(self):
        from collections import Counter
        from contrasts import compare, extend
        from tasks import answer, rank

        data = json.loads(read("evidence/contrasts.json"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(compare(Path(tmp)), data)
        self.assertEqual((data["tasks"], data["model_calls"]), (30, 0))
        rows = data["differences"]
        self.assertEqual(Counter(r["change"] for r in rows),
                         dict(raise_minimum=11, omit_filter=12, one_more_group=5, other_name=2))
        fields = set(data["result_fields"])
        self.assertEqual(fields, {"rows", "input_bytes", "matched", "groups", "top"})
        indistinguishable = [r["id"] for r in rows if fields.isdisjoint(r["original"] + r["extended"])]
        self.assertEqual(indistinguishable, ["file-exact"])
        self.assertEqual([r["id"] for r in rows if not r["original"]], ["tool-net", "tool-stage"])
        self.assertEqual(sum(map(len, data["extra_rows"].values())), 4)
        for task, name, key, value, k, leader, other, matched in [
            ("test-rare", "rare-failure", "signature", "duration_ms", 2,
             ("schema-migration", 8000), ("publish", 9000), 11),
            ("file-filter", "files", "extension", "bytes", 1,
             ("css", 10177), ("css", 10177), 3),
        ]:
            raw = extend(task, (ROOT / "examples" / (name + ".jsonl")).read_bytes())
            expected = answer(task, raw)
            all_rows = rank(map(json.loads, raw.splitlines()), key, k, value)
            self.assertEqual(expected["top"][0], dict(key=leader[0], sum=leader[1]))
            self.assertEqual(all_rows["top"][0], dict(key=other[0], sum=other[1]))
            self.assertEqual(expected["matched"], matched)
            self.assertGreater(all_rows["matched"], matched)
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {data["driver"]}', doc)
            for field in ("top", "result", "summary"):
                counts = [str(data[mode][field]) for mode in ("original", "extended", "either")]
                self.assertIn("| " + " | ".join(counts) + " |", doc)
            self.assertIn("10,177", doc)
            self.assertIn("9,000", doc)

    def test_jq_tasks(self):
        from collections import Counter
        from hashlib import sha256
        from check_answer import samples, varied_samples
        from jq_tasks import QUERIES
        from tasks import answer, cases

        data = json.loads(read("evidence/jq-tasks.json"))
        self.assertEqual(data["questions_sha256"], sha256((ROOT / "examples/tasks.json").read_bytes()).hexdigest())
        self.assertEqual(list(QUERIES), [r["id"] for r in data["results"]])
        self.assertEqual(sum("sort_by(" in q for q in QUERIES.values()), 22)
        totals = Counter()
        with tempfile.TemporaryDirectory() as tmp:
            for (task, source, code, _), record in zip(cases(), data["results"], strict=True):
                self.assertEqual((task, source.name, QUERIES[task]), (record["id"], record["input"], record["query"]))
                original = source.read_bytes()
                fixed = list(samples(task, original))
                inputs = list(varied_samples(task, original))
                self.assertEqual(inputs[:len(fixed)], fixed)
                expected = {label: answer(task, raw)["top"] for label, raw in inputs}
                self.assertEqual(record["top"], expected, task)
                totals.update(expected.keys())
                changed = any(expected[k] != expected["original"] for k, _ in fixed)
                self.assertEqual("varied" in expected, not changed)
                self.assertTrue(any(top != expected["original"] for top in expected.values()), task)
                if changed:
                    self.assertNotIn("added_row", record)
                    continue
                # The other three daily tests already check all 80 fixed inputs against Mica.
                raw = inputs[-1][1]
                self.assertEqual(raw.splitlines()[:-1], original.splitlines())
                self.assertEqual(json.loads(raw.splitlines()[-1]), record["added_row"])
                out = sp.check_output([BIN, "--home", tmp, "run", "-e", code], input=raw)
                self.assertEqual(json.loads(out)["top"], expected["varied"])
        self.assertEqual(totals, dict(original=30, extended=30, boundary=20, varied=11))
        self.assertEqual((data["runs"], data["model_calls"]), (sum(totals.values()), 0))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(f"jq -nc '{QUERIES['file-size']}' < examples/files.jsonl", doc)
            self.assertIn(str(data["runs"]), doc)

    def test_varied_answer(self):
        from contrasts import alternative
        from tasks import cases

        def submit(task, code, status, vary=True):
            args = [sys.executable, ROOT / "examples/check_answer.py"]
            if vary:
                args.append("--vary")
            p = sp.run([*args, task], input=code, text=True, capture_output=True)
            self.assertEqual((p.returncode, p.stderr), (status, ""))
            return json.loads(p.stdout)

        correct = next(code for task, _, code, _ in cases() if task == "test-missing")
        typo = correct.replace('"cart"', '"card"')
        self.assertIsNone(submit("test-missing", typo, 0, vary=False)["first_top_difference"])
        caught = submit("test-missing", typo, 1)
        self.assertEqual(caught["first_top_difference"], "varied")
        self.assertEqual(caught["added_rows"], [dict(signature="cart", status="skipped")])
        self.assertEqual(caught["differences"]["varied"]["top"],
                         dict(expected=[dict(key="cart", count=1)], actual=[]))
        self.assertFalse(any(submit("test-missing", correct, 0)["differences"].values()))
        # Extra input changes the count but still leaves this filter redundant.
        other = alternative("file-exact")[1]
        self.assertFalse(any(submit("file-exact", other, 0)["differences"].values()))
        for name in DOCUMENTS[:2]:
            self.assertIn("python3 examples/check_answer.py --vary test-missing <<'MICA'\n" + typo + "MICA", read(name))

    def test_answer_pairs(self):
        from check_answer import samples
        from contrasts import run
        from tasks import answer, cases

        data = json.loads(read("evidence/answers.json"))
        output = sp.check_output([sys.executable, ROOT / "examples/check_answer.py", "--pairs"])
        self.assertEqual(json.loads(output), data)
        self.assertEqual((data["tasks"], data["runs"], data["model_calls"]), (30, 80, 0))
        first = data["first_top_difference"]
        old = json.loads(read("evidence/contrasts.json"))["differences"]
        self.assertEqual(first["original"], [r["id"] for r in old if "top" in r["original"]])
        self.assertEqual(first["extended"], [r["id"] for r in old
                                             if "top" in r["extended"] and "top" not in r["original"]])
        self.assertEqual(first["boundary"], ["file-grown", "test-failure"])
        self.assertEqual(first["none"], ["file-exact"])

        # The two earlier input sets already run in test_script_tasks and test_script_contrasts.
        added = 0
        with tempfile.TemporaryDirectory() as tmp:
            for task, source, code, _ in cases():
                inputs = dict(samples(task, source.read_bytes()))
                if "boundary" not in inputs:
                    self.assertTrue(task.startswith("tool-"))
                    continue
                raw = inputs["boundary"]
                self.assertEqual(raw.splitlines()[:-1], inputs["extended"].splitlines())
                expected = answer(task, raw)
                result = run(Path(tmp), code, raw)
                self.assertEqual({k: result[k] for k in expected}, expected, task)
                added += 1
        self.assertEqual(added, 20)

    def test_answer_limits(self):
        from collections import Counter
        from answer_limits import report
        from check_answer import LIMIT_ROWS

        with tempfile.TemporaryDirectory() as tmp:
            data = report(Path(tmp))
        self.assertEqual(data, json.loads(read("evidence/answer-limits.json")))
        self.assertEqual((data["model_calls"], data["tasks"], data["inputs"]), (0, 30, 98))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            for command in ("check_answer.py --verify file-size", "answer_limits.py",
                            "jq_tasks.py --verify", "attempts.py"):
                self.assertIn("python3 examples/" + command, doc)
        rows = [r for r in data["results"] if "k" in r]
        self.assertEqual(Counter(r["first_difference"] for r in rows),
                         {"original": 9, "extended": 2, "limit": 7, None: 2})
        self.assertEqual({r["id"] for r in rows if not r["first_difference"]},
                         {"test-time", "test-count"})
        for r in rows:
            if r["first_difference"] is None:
                self.assertEqual(r["k"], 3)
            if r["id"] in LIMIT_ROWS:
                self.assertEqual(r["added"], LIMIT_ROWS[r["id"]])
                top = r["top"]
                self.assertEqual(top["actual"][:-1], top["expected"])
                self.assertEqual(len(top["expected"]), r["k"])

    def test_verify_answer(self):
        from short_queries import query

        checker = [sys.executable, ROOT / "examples/check_answer.py"]

        def grade(mode, task, source, status):
            result = sp.run([*checker, mode, task], input=source.encode(), capture_output=True)
            self.assertEqual(result.returncode, status, result.stderr)
            return json.loads(result.stdout)

        src = query("file-size")
        four = src.replace(".bytes, 3)", ".bytes, 4)")
        self.assertIsNone(grade("--vary", "file-size", four, 0)["first_top_difference"])
        diff = grade("--verify", "file-size", four, 1)
        self.assertEqual(diff["first_top_difference"], "limit")
        self.assertEqual(diff["added_rows"][0]["path"], "demo.wasm")
        full = grade("--verify", "file-size", read("examples/size.mica"), 0)
        self.assertFalse(any(full["differences"].values()))
        for task in ("test-time", "test-count"):
            grade("--verify", task, query(task).replace(", 3)", ", 4)"), 0)

    def test_attempts(self):
        from attempts import score, synthetic

        records = synthetic()
        sample = score(records)
        self.assertEqual((sample["first_correct"], sample["final_correct"]), (25, 26))
        self.assertEqual((sample["tasks"], sample["corrections"], sample["failed_attempts"]), (30, 2, 6))
        self.assertEqual((sample["first_accuracy"], sample["final_accuracy"]), (25/30, 26/30))
        self.assertEqual(sample["repairs"]["output_tokens"], 7)
        self.assertEqual(sample["failed_usage"]["input_tokens"], 63)
        self.assertEqual(sample["total"], dict(input_tokens=325, output_tokens=None,
                                               wall_ms=226, cost_microusd=None))
        self.assertIsNone(sample["cost_per_correct_microusd"])
        records["test-tie"][0].update(output_tokens=0, cost_microusd=1)
        complete = score(records)
        self.assertEqual(complete["total"]["output_tokens"], 94)
        self.assertEqual(complete["cost_per_correct_microusd"], (29*8 + 1 + 19)/26)
        none = {task: [dict(outcome="no_answer", cost_microusd=1)] for task in records}
        self.assertIsNone(score(none)["cost_per_correct_microusd"])
        for bad in ([], [dict(outcome="pass")]*2, [dict(outcome="invalid")]*3,
                    [dict(outcome="pass", wall_ms=-1)], [dict(outcome="pass", output_tokens=True)],
                    [dict(outcome="tool_error")]):
            with self.assertRaises(ValueError):
                score({**records, "file-size": bad})
        records.pop("file-size")
        with self.assertRaises(ValueError):
            score(records)

    def test_check_answer(self):
        from contrasts import alternative
        from tasks import program

        def submit(task, script, status):
            proc = sp.run([sys.executable, ROOT / "examples/check_answer.py", task],
                          input=script, text=True, capture_output=True)
            self.assertEqual(proc.returncode, status, proc.stderr)
            self.assertFalse(proc.stdout if status == 2 else proc.stderr)
            return json.loads(proc.stderr if status == 2 else proc.stdout)

        other = alternative("file-grown")[1]
        wrong = submit("file-grown", other, 1)
        self.assertEqual(wrong["first_top_difference"], "boundary")
        self.assertEqual(wrong["differences"]["boundary"]["top"], dict(
            expected=[dict(key="css", sum=10241)], actual=[dict(key="js", sum=10240)]))
        self.assertEqual([r["path"] for r in wrong["added_rows"]], ["main.css", "print.css"])
        fixed = submit("file-grown", other.replace("1025", "1024"), 0)
        self.assertFalse(any(fixed["differences"].values()))
        self.assertNotIn("added_rows", fixed)
        invalid = submit("file-grown", other.replace(".extension", "extension"), 2)
        self.assertEqual(invalid, {"error": "line 3, argument 2 (group key) needs a leading dot"})
        typo = read("examples/size-short.mica").replace(".bytes, 3", ".byte, 3").strip()
        missing = submit("file-size", typo, 2)
        self.assertEqual(missing, {"error": "invalid record at row 1: missing sum field .byte at line 1 column 47"})
        # Omitting the small SVG changes the statistics but leaves the first two groups intact.
        partial = program("at_least(rows, .bytes, 900)", "count_by(selected, .extension, 2)")
        counts = submit("file-all", partial, 0)
        self.assertIsNone(counts["first_top_difference"])
        self.assertEqual(set(counts["differences"]["original"]), {"matched", "groups"})
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn("python3 examples/check_answer.py file-size < examples/size.mica", doc)
            self.assertIn(typo, doc)
            self.assertIn(json.dumps(missing, separators=(",", ":")), doc)
            self.assertIn("python3 examples/check_answer.py --pairs", doc)
            self.assertIn("10,241", doc)

    def test_recorded_omissions(self):
        data = json.loads(read("evidence/omitted.json"))
        self.assertEqual((data["reports"], data["rows"], data["target_reports"],
                          data["target_events"]), (100, 1575, 40, 60))
        cases = data["results"]
        self.assertEqual(cases["top5"]["extra_bytes_if_stored"], 2171)
        self.assertEqual((cases["top5"]["wrong_if_zero"], cases["top20"]["wrong_if_zero"]),
                         (24, 8))
        exact = cases["exact"]
        self.assertEqual((exact["waiting"], exact["wrong_if_zero"], exact["unknown"]), (40, 0, 0))
        self.assertEqual(exact["restart"], dict(preserved=37, new_commits=3, replayed=40,
                                               verified=100, distinct_replies=40, duplicate_commits=0))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(read("examples/publish.mica"), doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(f'{exact["batch"]["batch_peak_rss_mib"]:.3f} MiB', doc)
            self.assertIn("2,171", doc)
            for r in cases.values():
                self.assertIn(f'| {r["unknown"]} | {r["wrong_if_zero"]} | {r["waiting"]} | '
                              f'{r["summary_bytes"]:,} | {r["waiting_bytes"]:,} |', doc)

    def test_recorded_equality(self):
        data = json.loads(read("evidence/equality.json"))
        case = data["many"]
        self.assertEqual((case["files"], case["rows"], case["input_bytes"]), (100, 420, 23640))
        review = case["selection"]
        self.assertEqual((review["only_skips"], review["only_failures"], review["both"],
                          review["neither"], review["waiting"]), (15, 24, 60, 1, 75))
        self.assertEqual(review["restart"], dict(preserved=37, replayed=75, distinct_replies=75,
                                               verified=100, new_commits=38, duplicate_commits=0))
        self.assertEqual(data["order"], ["equals", "ci", "python"])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(read("examples/skipped.mica"), doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            for mode in data["order"]:
                cells = []
                for size, length in (("single", 233), ("many", 20746)):
                    runs = data[size]["runs"][mode]
                    self.assertEqual(len(runs), 3)
                    if mode != "ci":
                        self.assertTrue(all(r["stdout_bytes"] == length for r in runs))
                    cells.extend(f"{median(r[k] for r in runs):.3f} {unit}"
                                 for k, unit in (("wall_ms", "ms"), ("peak_rss_mib", "MiB")))
                self.assertIn("| " + " | ".join(cells) + " |", doc)

    def test_recorded_many(self):
        data = json.loads(read("evidence/many.json"))
        self.assertEqual(data["order"], ["separate", "manifest", "python", "batch"])
        self.assertEqual(data["rows_per_input"], 9)
        docs = [read(name) for name in DOCUMENTS[:2]]
        for doc in docs:
            self.assertIn('run examples/files.mica --manifest "$FILES_HOME/list.json"', doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
        for mode in data["order"]:
            cells = []
            for n in (1, 10, 100):
                case = data["cases"][str(n)]
                self.assertEqual(case["verified"], n)
                runs = case["runs"][mode]
                self.assertEqual(len(runs), 4)
                for r in runs:
                    self.assertEqual(r["db_bytes"] > 0, mode == "batch")
                    if mode == "batch":
                        self.assertEqual(r["wall_ms"], round(r["save_ms"] + r["read_ms"], 3))
                cells.append(f'{median(r["wall_ms"] for r in runs):.3f} ms')
                if n == 100:
                    cells.append(f'{median(r["peak_rss_mib"] for r in runs):.3f} MiB')
            for doc in docs:
                self.assertIn("| " + " | ".join(cells) + " |", doc)

    def test_recorded_once(self):
        data = json.loads(read("evidence/once.json"))
        self.assertEqual(data["order"], ["run", "python", "submit", "initialized"])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn('run examples/files.mica < examples/files.jsonl', doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            for mode in data["order"]:
                cells = []
                for shape, copies in (("single", 1), ("repeated", 256)):
                    case = data[shape]
                    s = case["summary"]
                    self.assertEqual((s["rows"], s["matched"], s["groups"]), (6*copies, 4*copies, 3))
                    runs = case["runs"][mode]
                    self.assertEqual(len(runs), 4)
                    if mode in ("python", "run"):
                        size = len(json.dumps(s, separators=(",", ":")).encode()) + 1
                        self.assertTrue(all(r["stdout_bytes"] == size and r["home_bytes"] == 0
                                            for r in runs))
                    else:
                        self.assertTrue(all(r["home_bytes"] == 28672 for r in runs))
                    cells.extend(f"{median(r[k] for r in runs):.3f} {unit}"
                                 for k, unit in (("wall_ms", "ms"), ("peak_rss_mib", "MiB")))
                self.assertIn("| " + " | ".join(cells) + " |", doc)

    def test_recorded_columns(self):
        data = json.loads(read("evidence/columns.json"))
        v = data["verified"]
        self.assertEqual((data["inputs"], data["rows_per_input"]), (100, 9))
        self.assertEqual((v["verified"], v["distinct_answers"], v["preserved"],
                          v["new_commits"], v["duplicate_commits"]), (100, 100, 37, 63, 0))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(read("examples/files.mica").strip(), doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            for field in ("summary_bytes", "db_bytes_after_replay"):
                self.assertIn(f"{v[field]:,}", doc)
            for mode in data["order"]:
                batch = [r["batch"] for r in data["runs"][mode]]
                self.assertEqual(len(batch), 3)
                elapsed = median(r["wall_ms"] for r in batch)
                peak = median(r["batch_peak_rss_mib"] for r in batch)
                self.assertIn(f"| {elapsed:.3f} ms | {peak:.3f} MiB |", doc)

    def test_recorded_streaks(self):
        data = json.loads(read("evidence/streaks.json"))
        methods = data["methods"]
        default, active = methods["default"], methods["streaks"]
        self.assertEqual(methods["previous_default"]["records_sha256"], default["records_sha256"])
        self.assertEqual((data["reports"], active["exact_sets"], active["missed_waits"]),
                         (100, 100, 0))
        self.assertEqual(active["waiting"], data["client_waits"])
        self.assertEqual(default["waiting"] - active["waiting"],
                         default["waits_without_current_failures"])
        self.assertEqual(active["restart"], dict(preserved=37, replayed=75, distinct_replies=75,
                                               verified=100, new_commits=38, duplicate_commits=0))
        for name in DOCUMENTS[:2]:
            doc = read(name)
            script = read("examples/streaks.mica").split("\n", 1)[1].strip()
            self.assertIn(script, doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(f'{active["batch"]["batch_peak_rss_mib"]:.3f} MiB', doc)
            for case in (default, active):
                row = (f'| {case["exact_sets"]} / 100 | {case["waiting"]} | '
                       f'{case["waiting_summary_bytes"]:,} | {case["retained_summary_bytes"]:,} |')
                self.assertIn(row, doc)

    def test_reply_steps(self):
        record = json.loads(read("evidence/reply-steps.json"))
        self.assertEqual((record["preserved"], record["new_commits"], record["replayed"],
                          record["duplicate_commits"], record["verified"]), (37, 63, 100, 0, 100))
        lookup = record["lookup"]
        self.assertEqual([(r["runs"], r["reprepares"]) for r in lookup["stages"]],
                         [(63, 0), (163, 0)])
        a, b = [record["samples"][v] for v in record["first_order"]]
        self.assertEqual((len(a), len(b)), (8, 8))
        self.assertEqual(len({s["tool_bytes"] for s in a + b}), 1)
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {record["driver"]}', doc)
            self.assertIn(lookup["command"], doc)
            self.assertIn(f'{lookup["stages"][-1]["bytes"]:,}', doc)
            for field in ("select_ms", "commit_ms", "replay_ms", "server_cpu_ms", "peak_rss_mib"):
                x, y = ([s[field] for s in group] for group in (a, b))
                unit = "ms" if field.endswith("_ms") else "MiB"
                wins = sum(j < i for i, j in zip(x, y))
                row = f"| {median(x):.3f} {unit} | {median(y):.3f} {unit} | {wins} / 8 |"
                self.assertIn(row, doc)
                if field == "replay_ms":
                    self.assertIn(f"{100 * (1 - median(y) / median(x)):.1f}%", doc)

    def test_recorded_reuse(self):
        data = json.loads(read("evidence/reuse.json"))
        a, b = data["once"], data["restart"]
        self.assertEqual(a["final_sha256"], b["final_sha256"])
        for result in (a, b):
            self.assertEqual((result["verified"], result["distinct_replies"],
                              result["local_matches"], result["duplicate_commits"]), (100, 75, 75, 0))
        whole, = a["phases"]
        first, last = b["phases"]
        self.assertEqual([p["jobs"] for p in (whole, first, last)], [75, 37, 38])
        self.assertEqual(whole["wrong_if_sharing_final_text"], 63)
        for phase, calls, size in ((whole, 12, 1936), (first, 6, 968), (last, 10, 1630)):
            modes = phase["methods"]
            self.assertEqual((modes["shared"]["payload_calls"], modes["shared"]["payload_bytes"]),
                             (calls, size))
            for name in ("each", "full"):
                self.assertEqual(modes[name]["payload_calls"], phase["jobs"])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn('reviews(waiting(client.tool, receipts), analyze)', doc)
            for mode in whole["methods"].values():
                self.assertEqual(len(mode["client_us"]), 4)
                self.assertIn(f'| {mode["payload_calls"]} | {mode["payload_bytes"]:,} | '
                              f'{median(mode["client_us"]):.1f} µs |', doc)

    def test_recorded_resume(self):
        record = json.loads(read("evidence/resume.json"))
        self.assertEqual((record["jobs"], record["first_commits"], record["distinct_answers"]),
                         (100, 37, 100))
        methods = record["methods"]
        pages = methods["pending"]["counts"]
        direct = methods["by_id"]["counts"]
        self.assertEqual((pages["mcp_reads"], direct["mcp_reads"]), (2, 100))
        saving = 100 * (1 - pages["mcp_read_bytes"] / direct["mcp_read_bytes"])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {record["driver"]}', doc)
            self.assertIn('for row in waiting(client.tool, receipts):', doc)
            self.assertIn(f"{saving:.1f}%", doc)
            for mode, result in methods.items():
                c, runs = result["counts"], result["runs"]
                self.assertEqual(len(runs), 4)
                self.assertEqual((c["new_commits"], c["duplicate_commits"]), (63, 0))
                self.assertEqual(c["repeated_calls"], 37 if mode == "recompute" else 0)
                self.assertEqual(c["simulated_calls"], 63 + c["repeated_calls"])
                cells = [f"{c[k]:,}" for k in ("simulated_calls", "repeated_calls", "summary_bytes",
                                              "mcp_reads", "mcp_read_bytes")]
                cells += [f"{median(r[k] for r in runs):.2f} ms" for k in ("select_ms", "finish_ms")]
                self.assertIn("| " + " | ".join(cells) + " |", doc)

    def test_recorded_pair(self):
        data = json.loads(read("evidence/paired.json"))
        orders = data["subsequent_orders"]
        self.assertEqual(len(set(map(tuple, orders))), 6)
        for order in orders:
            self.assertEqual(sorted(order), ["mica", "retain", "stream"])
        for name in DOCUMENTS[:2]:
            doc = read(name)
            self.assertIn(f'python3 {data["driver"]}', doc)
            for shape in data["shapes"].values():
                self.assertEqual((shape["jobs"], shape["different_leaders"]), (100, 86))
                for field in ("rows", "input_bytes", "summary_bytes", "snapshot_bytes"):
                    self.assertIn(f'{shape[field]:,}', doc)
                for mode, result in shape["methods"].items():
                    runs = result["runs"]
                    self.assertEqual(len(runs), len(orders))
                    size = result["first"]["store_bytes"]
                    self.assertTrue(all(r["store_bytes"] == size for r in runs))
                    if shape["copies"] == 1:
                        self.assertIn(f'{result["first"]["save"]["wall_ms"]:.3f} ms', doc)
                    if mode == "mica":
                        self.assertIn(f'{size:,}', doc)
                        self.assertIn(f'{median(r["retry"]["wall_ms"] for r in runs):.2f} ms', doc)
                    else:
                        self.assertEqual(size, shape["snapshot_bytes"])
                    cells = [f'{median(r[stage][key] for r in runs):{fmt}} {unit}'
                             for stage in ("save", "read")
                             for key, fmt, unit in (("wall_ms", ".2f", "ms"),
                                                    ("cpu_ms", ".2f", "ms"),
                                                    ("peak_rss_mib", ".3f", "MiB"))]
                    self.assertIn("| " + " | ".join(cells) + " |", doc)

    def test_recorded_leaders(self):
        data = json.loads(read("evidence/leaders.json"))
        results = data["comparison"]
        self.assertEqual((data["reports"], data["waiting_per_method"]), (50, 49))
        pair, single = results["separate"], results["leaders"]
        self.assertEqual((pair["missed"], single["missed"]), ([], []))
        self.assertEqual(pair["input_bytes"], 2 * single["input_bytes"])
        self.assertEqual(single["scans"], 50)
        replay = data["restart"]["checks"]
        self.assertEqual((replay["verified"], replay["distinct_answers"], replay["preserved"],
                          replay["new_commits"], replay["duplicate_commits"]), (100, 100, 37, 63, 0))
        saving = 100 * (1 - single["retained_bytes"] / pair["retained_bytes"])
        for doc_name in DOCUMENTS[:2]:
            doc = read(doc_name)
            self.assertIn(read("examples/leaders.mica").strip(), doc)
            self.assertIn(f'python3 {data["driver"]}', doc)
            self.assertIn(f"{saving:.1f}%", doc)
            for v in results.values():
                self.assertEqual(v["matched_pairs"] + len(v["missed"]), 50)
                self.assertIn(f'{v["input_bytes"]:,}', doc)
                row = f'| {v["matched_pairs"]} / 50 | {v["scans"]} | {v["retained_bytes"]:,} |'
                self.assertIn(row, doc)

    def test_rare_failure(self):
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            args = [BIN, "--home", home]
            sp.check_output([*args, "init"])
            fixture = "rare-failure.jsonl"
            shutil.copyfile(ROOT / "examples" / fixture, home / "inputs" / fixture)
            def submit(job, *extra):
                result = sp.check_output([*args, "submit", job, fixture, *extra])
                return json.loads(result)
            by_count = submit("frequency")
            by_time = submit("duration", "--script", ROOT / "examples/summary.mica")
            both = submit("both", "--script", ROOT / "examples/leaders.mica")
            for output in [by_count, by_time, both]:
                summary = output["summary"]
                self.assertEqual((summary["matched"], summary["groups"]), (11, 6))
            self.assertEqual((by_count["state"], by_time["state"]), ("waiting", "done"))
            frequent = by_count["summary"]["top"]
            self.assertEqual(frequent[0], {"signature": "cache-timeout", "count": 2, "duration_ms": 413})
            self.assertNotIn("schema-migration", [v["signature"] for v in frequent])
            self.assertEqual(both["summary"]["top"], [frequent[0], by_time["summary"]["top"][0]])
            size = len(json.dumps(both["summary"], separators=(",", ":")).encode())
            self.assertIn(f"{size} bytes", read("CONTRIBUTING.md"))
            self.assertIn(f"{size} 字节", read("CONTRIBUTING.md"))
            self.assertEqual(by_time["summary"]["top"][0],
                             {"signature": "schema-migration", "count": 1, "duration_ms": 8000})


if __name__ == "__main__":
    unittest.main(verbosity=2)
