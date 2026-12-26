"""Stream two selected fields from fixed JSONL examples. A caller checks exit status."""
import json
import sys

FIELDS = {"files": ("path", "bytes", 1024), "usage": ("tool", "duration_ms", 50)}


def project(rows, fields):
    name, amount, minimum = fields
    for line in rows:
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get(name), str) or type(row.get(amount)) is not int:
            raise ValueError("expected text and integer fields")
        if row[amount] >= minimum:
            yield {name: row[name], amount: row[amount]}


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in FIELDS:
        sys.exit("usage: python3 examples/project_rows.py files|usage")
    try:
        for item in project(sys.stdin.buffer, FIELDS[sys.argv[1]]):
            print(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
    except ValueError as exc:
        sys.exit(str(exc))
