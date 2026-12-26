"""A known key inside a scope. Compare exact sums with both directions of a ranking."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess as sp
import tempfile

from peak_batch import BIN, HERE


def fixtures():
    def read(name):
        return list(map(json.loads, (HERE / name).read_bytes().splitlines()))

    files = ("package", "web", "extension", "map", "bytes")
    tools = ("stage", "check", "tool", "test", "units")
    tests = ("status", "failed", "signature", "auth", "duration_ms")
    web = [dict(r, package="web") for r in read("files.jsonl")]
    yield "files", files, web + [dict(package="docs", extension="map", bytes=20)]
    log = read("usage.jsonl")
    yield "tools", tools, log
    yield "tests", tests, read("auth-passed.jsonl") + [
        dict(status="passed", signature="auth", duration_ms=15)]
    yield "net-zero", tools, log + [dict(stage="check", tool="test", units=-5)]
    yield "absent", tools, [r for r in log if (r["stage"], r["tool"]) != ("check", "test")]

    # The target is 21st both by extension within web and by package within map.
    larger = [dict(package="web", extension=f"ext{i}", bytes=100+i) for i in range(20)]
    larger += [dict(package=f"pkg{i}", extension="map", bytes=100+i) for i in range(20)]
    for n in (7, 8):
        yield f"rank-21-{n}", files, larger + [dict(package="web", extension="map", bytes=n)]


def named_sum(rows, fields):
    """Independent Python baseline on the valid fixtures. A missing key has no sum."""
    scope, selected, key, wanted, value = fields
    count = total = 0
    for row in rows:
        if row[scope] == selected and row[key] == wanted:
            count += 1
            total += row[value]
    return count, [{"key": wanted, "sum": total}] if count else []


def report(home):
    results = []
    for case, fields, rows in fixtures():
        scope, selected, key, wanted, value = fields
        data = b"".join((json.dumps(r, separators=(",", ":")) + "\n").encode() for r in rows)

        def run(source):
            return sp.check_output([BIN, "--home", home, "run", "-e", source], input=data)

        where = f'jsonl.equals(.{scope}, "{selected}")\n'
        which = f'jsonl.equals(.{key}, "{wanted}")\n'
        source = where + f'jsonl.sum_value(.{key}, .{value}, "{wanted}")'
        matched, top = named_sum(rows, fields)
        actual = json.loads(run(source))
        expected = dict(rows=len(rows), input_bytes=len(data), matched=matched,
                        groups=len(top), top=top, only_key=wanted, sum_by=key, value=value,
                        equals=dict(field=scope, value=selected))
        if actual != expected:
            raise ValueError((case, actual, expected))

        def ranking(prefix, field, name):
            raw = run(prefix + f"jsonl.sum_by(.{field}, .{value}, 20)")
            ranked = json.loads(raw)
            listed = [item["sum"] for item in ranked["top"] if item["key"] == name]
            if len(ranked["top"]) == ranked["groups"] and listed != [v["sum"] for v in top]:
                raise ValueError((case, field))
            return dict(groups=ranked["groups"], listed=listed, sha256=sha256(raw).hexdigest())

        results.append(dict(case=case, script=source, summary=actual,
                            all_scopes=sum(r[value] for r in rows if r[key] == wanted),
                            by_key=ranking(where, key, wanted),
                            by_scope=ranking(which, scope, selected)))
    return dict(driver="examples/named_sum.py", model_calls=0, results=results)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp)), indent=2))
