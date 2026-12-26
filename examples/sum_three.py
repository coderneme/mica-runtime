"""Print the top three group sums on valid JSONL, with an inclusive lower bound."""
import json
import sys


def rank(lines, group, value, minimum):
    lower = int(minimum)
    totals = {}
    for row in map(json.loads, lines):
        n = row[value]
        if n >= lower:
            key = row[group]
            totals[key] = totals.get(key, 0) + n
    keys = sorted(totals, key=lambda k: (-totals[k], k))[:3]
    top = [dict(key=k, sum=totals[k]) for k in keys]
    return (json.dumps(top, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


if __name__ == "__main__":
    sys.stdout.buffer.write(rank(sys.stdin.buffer, *sys.argv[1:]))
