"""Print an answer-free exercise, with or without the reusable instructions."""
import argparse
import sys

from question import load_questions

RULES = """The result for valid JSONL is a JSON array. Each object has a string "key"
and an integer "sum" or "count". Sort by descending sum or count, then
ascending key. An absent named count gives []."""

GUIDE = """One call per line. Input and return are implicit. .s and .n mean top-level
text and signed integer fields. Optional filters (AND, each once, either order)
jsonl.at_least(.n, inclusive_minimum)
jsonl.equals(.s, "text")
Finish with one call (k from 1 to 20)
jsonl.count_by(.s, k)
jsonl.sum_by(.s, .n, k)
jsonl.count_value(.s, "key")"""

TOOLS = {
    "mica": "Return only a Mica script.\n" + GUIDE,
    "jq": "Return only a jq filter for jq -sc.",
    "python": "Return only a Python 3 standard library script using stdin and stdout.",
}


def header(instruction):
    return f"{instruction}\n\n{RULES}\n\n".encode()


def body(question, data):
    return f"{question}\n\nInput (JSONL)\n".encode() + data


if __name__ == "__main__":
    _, questions = load_questions()
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--tool", choices=TOOLS, default="mica")
    mode.add_argument("--follow-up", action="store_true", help="reuse previous tool instructions and result format")
    parser.add_argument("task", choices=questions)
    args = parser.parse_args()
    prompt, path = questions[args.task]
    if not args.follow_up:
        sys.stdout.buffer.write(header(TOOLS[args.tool]))
    sys.stdout.buffer.write(body(prompt, path.read_bytes()))
