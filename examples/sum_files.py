"""One Python process for the 100 distinct build inventories in size_batch.py."""
from collections import Counter
import json
import sys


def summarize(lines):
    sizes = Counter()
    rows = size = matched = 0
    for line in lines:
        rows += 1
        size += len(line)
        file = json.loads(line)
        if file["bytes"] >= 1024:
            sizes[file["extension"]] += file["bytes"]
            matched += 1
    leaders = sorted(sizes, key=lambda key: (-sizes[key], key))[:3]
    return dict(rows=rows, matched=matched, groups=len(sizes),
                top=[dict(key=k, sum=sizes[k]) for k in leaders],
                sum_by="extension", value="bytes", at_least=dict(field="bytes", value=1024),
                input_bytes=size)


if __name__ == "__main__":
    jobs = json.load(sys.stdin)
    for job in jobs:
        with open(sys.argv[1] + "/" + job["input"], "rb") as data:
            job["summary"] = summarize(data)
    print(json.dumps(dict(input_scans=len(jobs), items=jobs), separators=(",", ":")))
