"""Stream valid JSONL rows, apply two conditions and report the five top counts."""
import json
import sys


def summarize(lines, text, word, number, lower, key):
    minimum = int(lower)
    totals = {}
    rows = size = 0
    for line in lines:
        rows += 1
        size += len(line)
        item = json.loads(line)
        if item[text] == word and item[number] >= minimum:
            name = item[key]
            totals[name] = totals.get(name, 0) + 1
    top = sorted(totals, key=lambda k: (-totals[k], k))[:5]
    result = dict(rows=rows, matched=sum(totals.values()), groups=len(totals),
                  top=[dict(key=k, count=totals[k]) for k in top], count_by=key,
                  at_least=dict(field=number, value=minimum),
                  equals=dict(field=text, value=word), input_bytes=size)
    return (json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


if __name__ == "__main__":
    sys.stdout.buffer.write(summarize(sys.stdin.buffer, *sys.argv[1:]))
