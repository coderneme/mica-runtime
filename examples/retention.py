"""Compare one status call with reading every known job after a clean restart."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import platform
import sys
import tempfile

from recovery import BIN, prepare
from replay import MCP


def measure(home):
    args, tickets = prepare(home)
    answer = "缓存超时"
    samples = []
    previous = 0
    for committed in (0, 37, 100):
        # Replaying the first 37 replies must not add any answer bytes.
        if committed:
            with closing(MCP(args)) as client:
                for i, ticket in enumerate(tickets[:committed]):
                    result = client.tool("resolve", id=ticket["id"], request=ticket["request"], answer=answer)
                    if result["committed"] != (i >= previous):
                        raise RuntimeError("unexpected replay result")
        previous = committed

        with closing(MCP(args)) as client:
            status = client.tool("status")
            status_bytes = client.request_bytes + client.response_bytes

        # Independent reference from public records. The fixture uses compact
        # JSON for each summary and stores the reply as plain UTF-8 text.
        summaries, waiting, answers = 0, 0, 0
        with closing(MCP(args)) as client:
            for i, ticket in enumerate(tickets):
                job = client.tool("show", id=ticket["id"])
                if job["answer"] != (answer if i < committed else None):
                    raise RuntimeError("unexpected saved answer")
                size = len(json.dumps(job["summary"], ensure_ascii=False, separators=(",", ":")).encode())
                summaries += size
                if job["state"] == "waiting":
                    waiting += size
                answers += len((job["answer"] or "").encode())
            show_bytes = client.request_bytes + client.response_bytes
        expected = {
            "waiting": len(tickets) - committed, "done": committed,
            "waiting_summary_bytes": waiting, "retained_summary_bytes": summaries,
            "retained_answer_bytes": answers,
        }
        if any(status[k] != v for k, v in expected.items()):
            raise RuntimeError("status disagrees with saved jobs")
        samples.append({**expected, "db_bytes": status["db_bytes"],
                        "show_wire_bytes": show_bytes, "status_wire_bytes": status_bytes})
    return {
        "version": status["version"], "platform": sys.platform, "arch": platform.machine(),
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "driver": "examples/retention.py", "jobs": len(tickets), "replayed": 37,
        "scope": "MCP tools/call requests and responses including newlines. One status vs 100 known IDs. Excludes setup, initialization and replies to jobs.",
        "samples": samples,
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(measure(Path(tmp)), indent=2))
