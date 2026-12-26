"""Print one public Mica exercise with the original input and no answer key."""
import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
GUIDE = """Mica short queries
Write one call per line. Input and return are implicit. Use .name for a
top-level field present in every row. Replace .s with a text field and .n
with an integer field. Use signed integers, JSON strings and a limit k of 1–20.

Optional filters, once each in either order. Both must pass if used together.
  jsonl.at_least(.n, minimum)   keep integers >= minimum
  jsonl.equals(.s, "text")     keep exact matches

Finish with one call.
  jsonl.count_by(.s, k)         count rows per key
  jsonl.sum_by(.s, .n, k)       sum integers per key
  jsonl.count_value(.s, "key")  count only the specified key"""


def load_questions():
    data = json.loads((HERE / "tasks.json").read_bytes())
    questions = {}
    for row in data["tasks"]:
        source = HERE / row["input"]
        if source.parent != HERE or source.suffix != ".jsonl":
            raise ValueError("expected a local fixture")
        if row["id"] in questions:
            raise ValueError("duplicate question ID")
        questions[row["id"]] = (row["question"], source)
    return data["instructions"], questions


def exercise(instructions, question, source):
    heading = f"{instructions}\n\n{GUIDE}\n\n{question}\n\nInput (JSONL)\n"
    return heading.encode("utf-8") + source.read_bytes()


if __name__ == "__main__":
    instructions, questions = load_questions()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=questions)
    args = parser.parse_args()
    sys.stdout.buffer.write(exercise(instructions, *questions[args.task]))
