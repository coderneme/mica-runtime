"""Convert JUnit XML from stdin to a new Mica input. No raw trace or test output
is copied. Test names may contain sensitive values: review inputs before using.
"""
from argparse import ArgumentParser
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
from xml.parsers import expat


def convert(stream, out, available):
    parser = expat.ParserCreate(namespace_separator="|")
    case = None
    size = 0
    total = 0
    depth = 0
    count = 0

    def reject(*_):
        raise ValueError("DTD and custom entities are unsupported")

    def start(tag, attrs):
        nonlocal case, depth
        depth += 1
        if depth > 64:
            raise ValueError("XML nesting limit exceeded")
        tag = tag.split("|")[-1]
        if tag == "testcase":
            if case is not None:
                raise ValueError("nested testcase")
            name = "::".join(x for x in (attrs.get("classname"), attrs.get("name")) if x)
            name = " ".join(name.split())
            if not name or not name.isprintable():
                raise ValueError("missing or invalid testcase name")
            encoded = name.encode()
            if len(encoded) > 128:
                name = encoded[:107].decode("utf-8", "ignore") + "-" + hashlib.sha256(encoded).hexdigest()[:16]
            raw = attrs.get("time", "0")
            if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,16})?", raw):
                raise ValueError("expected nonnegative seconds")
            ms = int((Decimal(raw)*1000).to_integral_value(rounding=ROUND_HALF_UP))
            if ms > 4294967295:
                raise ValueError("test duration out of range")
            case = {"status":"passed", "signature":name, "duration_ms":ms}
        elif case is not None:
            if tag in ("failure","error"):
                case["status"] = "failed"
            elif tag == "skipped" and case["status"] != "failed":
                case["status"] = "skipped"

    def end(tag):
        nonlocal case, depth, total, count
        if tag.split("|")[-1] == "testcase":
            line = (json.dumps(case, ensure_ascii=False, separators=(",",":"))+"\n").encode()
            total += len(line)
            count += 1
            if total > 32*1024**2 or count > 500000:
                raise ValueError("Mica input budget exceeded")
            if total > available:
                raise ValueError('input budget exceeded, inspect mica quota')
            out.write(line)
            case = None
        depth -= 1

    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    while data := stream.read(65536):
        size += len(data)
        if size > 64 * 1024**2:
            raise ValueError("XML exceeds 64 MiB")
        parser.Parse(data, False)
    parser.Parse(b"", True)
    if count == 0:
        raise ValueError("no testcase elements")
    return count


def input_budget(home, directory):
    # Use the persisted policy even when the agent server is offline.
    dbpath = home / "jobs.sqlite"
    dbfile = dbpath.lstat()
    if not stat.S_ISREG(dbfile.st_mode) or dbfile.st_nlink != 1:
        raise ValueError("invalid database file")
    db = sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro", uri=True)
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] != 3:
            raise ValueError("run mica init with the current binary first")
        limit = db.execute("SELECT input_bytes FROM storage_policy WHERE id=1").fetchone()[0]
    finally:
        db.close()
    used = 0
    with os.scandir(directory) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                used += info.st_size
    return limit - used


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--home", type=Path, default=Path(".mica"))
    p.add_argument("filename")
    args = p.parse_args()
    directory = args.home / "inputs"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,73}\.jsonl", args.filename):
        p.error("use one plain name ending in .jsonl")
    if args.home.is_symlink() or directory.is_symlink() or not directory.is_dir():
        p.error("initialize a trusted home first")
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(args.home / ".inputs.lock", flags, 0o600), "r+b") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("invalid input lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("inputs busy, retry after scans or maintenance finish") from exc
        available = input_budget(args.home, directory)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".import-") as out:
            n = convert(sys.stdin.buffer, out, available)
            out.flush()
            os.fsync(out.fileno())
            # Link publishes a complete file only if the destination does not exist.
            os.link(out.name, directory / args.filename)
    print(json.dumps({"input":args.filename, "rows":n}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, InvalidOperation, expat.ExpatError) as exc:
        sys.exit(str(exc))
