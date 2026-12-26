"""One-pass counter for the build inventories in columns.py and once.py."""
from collections import Counter
import json
import sys


def count(data):
    counts = Counter()
    rows = size = 0
    for line in data:
        rows += 1
        size += len(line)
        item = json.loads(line)
        if item["bytes"] >= 1024:
            counts[item["extension"]] += 1
    names = sorted(counts, key=lambda key: (-counts[key], key))[:3]
    return dict(rows=rows, matched=sum(counts.values()), groups=len(counts),
                top=[dict(key=k, count=counts[k]) for k in names],
                count_by="extension", at_least=dict(field="bytes", value=1024),
                input_bytes=size)


def summarize(path):
    with open(path, "rb") as data:
        return count(data)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        result = count(sys.stdin.buffer)
    else:
        with open(sys.argv[1]) as manifest:
            jobs = json.load(manifest)
        result = [summarize(sys.argv[2] + "/" + j["input"]) for j in jobs]
    print(json.dumps(result, separators=(",", ":")))
