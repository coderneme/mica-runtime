"""One-pass reference for the valid synthetic manifests in columns.py."""
from collections import Counter
import json
import sys


def summarize(path):
    counts = Counter()
    rows = size = 0
    with open(path, "rb") as data:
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


if __name__ == "__main__":
    with open(sys.argv[1]) as manifest:
        jobs = json.load(manifest)
    print(json.dumps([summarize(sys.argv[2] + "/" + j["input"]) for j in jobs],
                     separators=(",", ":")))
