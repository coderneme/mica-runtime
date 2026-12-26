"""Compare two ways to recover the same waiting jobs over MCP stdio."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile

from replay import MCP, ROOT

BIN = Path(os.environ.get("MICA_BIN", ROOT / "target/release/mica")).resolve()


def recover(args, details):
    client = MCP(args)
    try:
        start = client.ident
        if details:
            items, sizes = [], []
            query = {"details": True}
            while True:
                page = client.tool("pending", **query)
                sizes.append(len(page["items"]))
                items.extend(page["items"])
                after = page["next_after"]
                if after is None:
                    break
                if not sizes[-1] or after != items[-1]["id"] or len(items) >= 100:
                    raise RuntimeError("invalid continuation")
                query["after"] = after
        else:
            # The entire example has at most 100 jobs, so a single ID page suffices.
            tickets = client.tool("pending")["items"]
            items = [client.tool("show", id=t["id"]) for t in tickets]
        stats = {
            "calls": client.ident - start,
            "request_bytes": client.request_bytes,
            "response_bytes": client.response_bytes,
            "total_bytes": client.request_bytes + client.response_bytes,
            "largest_response_bytes": client.largest_response,
        }
        if details:
            stats["page_lengths"] = sizes
        return items, stats
    finally:
        client.close()


def prepare(home):
    args = [BIN, "--home", home]
    sp.check_output([*args, "init"])
    fixture = home / "inputs/ci.jsonl"
    shutil.copyfile(ROOT / "examples/ci.jsonl", fixture)
    jobs = [{"id": f"ci-{i:03}", "input": fixture.name} for i in range(100)]
    manifest = home / "batch.json"
    manifest.write_text(json.dumps(jobs))
    batch = json.loads(sp.check_output([*args, "batch", manifest, "--workers", "4"]))
    if (batch["created"], batch["errors"], batch["worker_limit"]) != (100, 0, 4):
        raise RuntimeError("unexpected batch")
    fixture.unlink()  # Only the temporary copy.
    return args, batch["items"]


def measure(home, individual_only=False):
    args, tickets = prepare(home)
    samples = {}
    for committed in (0, 37):
        if committed:
            client = MCP(args)
            try:
                for item in tickets[:committed]:
                    result = client.tool("resolve", id=item["id"], request=item["request"], answer="ok")
                    if not result["committed"]:
                        raise RuntimeError("expected a new decision")
            finally:
                client.close()
        stats = {}
        individual, stats["individual"] = recover(args, False)
        expected = [(t["id"], t["request"]) for t in tickets[committed:]]
        if [(v["id"], v["request"]) for v in individual] != expected or any(
                v["state"] != "waiting" or v["summary"]["rows"] != 6 for v in individual):
            raise RuntimeError("unexpected recovered jobs")
        if not individual_only:
            pages, stats["details"] = recover(args, True)
            if individual != pages:
                raise RuntimeError("saved jobs differ")
        samples[str(len(individual))] = stats
    return {
        "version": sp.check_output([BIN, "--version"], text=True).strip().split()[-1],
        "binary_sha256": hashlib.sha256(BIN.read_bytes()).hexdigest(),
        "scope": "Actual tools/call lines in both directions, including newlines. Initialization, setup and decisions excluded.",
        "waiting": samples,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--individual-only", action="store_true", help="For versions before v0.5.0")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(measure(Path(directory), options.individual_only), indent=2))
