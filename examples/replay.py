"""Close a temporary Mica server normally after 37 commits, then replay 100 replies.

The example owns both server processes and only touches its own temporary home.
The input is synthetic. No account, network or model is involved.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def frame(method, params, request_id=None):
    msg = {"jsonrpc": "2.0", "method": method, "params": params}
    if request_id is not None:
        msg["id"] = request_id
    return (json.dumps(msg, separators=(",", ":")) + "\n").encode()


class MCP:
    """Minimal synchronous stdio client for the local example and tests."""

    def __init__(self, args):
        self.p = sp.Popen([*args, "serve"], stdin=sp.PIPE, stdout=sp.PIPE)
        self.ident = 0
        self.request_bytes = self.response_bytes = self.largest_response = 0
        try:
            hello = self.rpc("initialize", {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "mica-replay", "version": "1"},
                "capabilities": {},
            })
            if hello["serverInfo"]["name"] != "mica":
                raise RuntimeError(hello)
            self.p.stdin.write(frame("notifications/initialized", {}))
            self.p.stdin.flush()
        except BaseException:
            self.p.kill()
            self.p.communicate(timeout=5)
            raise

    def rpc(self, method, params):
        self.ident += 1
        request = frame(method, params, self.ident)
        self.p.stdin.write(request)
        self.p.stdin.flush()
        response = self.p.stdout.readline()
        if method == "tools/call":
            self.request_bytes += len(request)
            self.response_bytes += len(response)
            self.largest_response = max(self.largest_response, len(response))
        data = json.loads(response)
        if data["id"] != self.ident:
            raise RuntimeError("response id mismatch")
        return data["result"]

    def tool(self, tool, **args):
        result = self.rpc("tools/call", {"name": "mica_" + tool, "arguments": args})
        content = result["content"][0]["text"]
        if result["isError"]:
            raise ValueError(content)
        return json.loads(content)

    def close(self, crash=False):
        if crash:
            self.p.kill()
        self.p.stdin.close()
        try:
            code = self.p.wait(timeout=5)
        except sp.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            raise
        finally:
            self.p.stdout.close()
        if code != (-signal.SIGKILL if crash else 0):
            raise RuntimeError(f"unexpected server exit {code}")


def replay(home):
    binary = Path(os.environ.get("MICA_BIN", ROOT / "target/release/mica")).resolve()
    if not binary.is_file():
        raise SystemExit("Build Mica first with cargo build --release --locked --bin mica")
    args = [binary, "--home", home]
    sp.run([*args, "init"], check=True, stdout=sp.DEVNULL)
    fixture = home / "inputs/ci.jsonl"
    shutil.copyfile(ROOT / "examples/ci.jsonl", fixture)
    jobs = [{"id": f"ci-{i:03}", "input": fixture.name} for i in range(100)]
    manifest = home / "batch.json"
    manifest.write_text(json.dumps(jobs))
    batch = json.loads(sp.check_output([*args, "batch", manifest, "--workers", "4"]))
    if batch["created"] != 100 or batch["worker_limit"] != 4 or batch["errors"]:
        raise RuntimeError(batch)
    print(f'Submit    {batch["created"]} jobs  /  {batch["worker_limit"]} scan slots')
    fixture.unlink()  # Only the temporary copy. Recovery must use the saved summaries.

    def resolve(server, ticket):
        reply = server.tool("resolve", id=ticket["id"], request=ticket["request"],
                            answer="cache-timeout occurred twice")
        return reply["committed"]

    tickets = batch["items"]
    first = MCP(args)
    try:
        saved = {t["id"] for t in tickets[:37] if resolve(first, t)}
        if len(saved) != 37:
            raise RuntimeError("the first 37 local commits did not succeed")
    finally:
        first.close()
    print(f'Stop      {len(saved)} committed  /  clean exit')

    second = MCP(args)
    try:
        state = second.tool("status")
        pending = {t["id"] for t in second.tool("pending")["items"]}
        expected = {t["id"] for t in tickets} - saved
        if state["done"] != len(saved) or state["waiting"] != 63 or pending != expected:
            raise RuntimeError("incorrect recovery", state)
        print(f'Restart   {state["done"]} preserved  /  {state["waiting"]} waiting')
        fresh = {t["id"] for t in tickets if resolve(second, t)}
        final = second.tool("status")
        if fresh != expected or final["done"] != 100 or final["waiting"] != 0:
            raise RuntimeError("incorrect replay", final)
        print(f'Replay    {len(tickets)} replies  /  {len(fresh)} new commits  /  {len(saved & fresh)} duplicate commits')
        print(f'Finish    {final["done"]} done  /  {final["waiting"]} waiting')
    finally:
        second.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        replay(Path(tmp))
