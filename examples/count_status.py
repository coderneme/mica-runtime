"""Count test names for one exact status in a pass over a JSONL stream."""
from collections import Counter
import json
import sys


def count(data, status):
    counts = Counter()
    rows = size = 0
    for line in data:
        rows += 1
        size += len(line)
        row = json.loads(line)
        if row["status"] == status:
            counts[row["signature"]] += 1
    names = sorted(counts, key=lambda k: (-counts[k], k))[:5]
    return dict(rows=rows, matched=sum(counts.values()), groups=len(counts),
                top=[dict(key=k, count=counts[k]) for k in names], count_by="signature",
                equals=dict(field="status", value=status), input_bytes=size)


if __name__ == "__main__":
    status = sys.argv[1]
    if len(sys.argv) == 2:
        result = count(sys.stdin.buffer, status)
    else:
        with open(sys.argv[2]) as manifest:
            jobs = json.load(manifest)
        result = []
        for j in jobs:
            with open(sys.argv[3] + "/" + j["input"], "rb") as stream:
                result.append(dict(**j, summary=count(stream, status)))
        result = dict(input_scans=len(jobs), items=result)
    print(json.dumps(result, separators=(",", ":")))
