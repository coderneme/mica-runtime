"""Score an already graded run. The executable uses synthetic records only."""
import json

from question import load_questions

MEASURES = ("input_tokens", "output_tokens", "wall_ms", "cost_microusd")
OUTCOMES = ("pass", "wrong", "invalid", "no_answer")


def totals(rows):
    # Absent telemetry stays unknown. An empty set of attempts costs nothing.
    sums = {}
    for field in MEASURES:
        values = [row.get(field) for row in rows]
        if any(v is not None and (type(v) is not int or v < 0) for v in values):
            raise ValueError(field)
        sums[field] = None if None in values else sum(values)
    return sums


def score(records):
    """One ordered list per public question. Allow one correction after a failure."""
    _, questions = load_questions()
    if records.keys() != questions.keys():
        raise ValueError("provide exactly one history for each of the 30 questions")
    first, repairs = [], []
    for task in questions:
        history = records[task]
        if not 1 <= len(history) <= 2:
            raise ValueError(task)
        for row in history:
            if row.get("outcome") not in OUTCOMES or row.keys() - {"outcome", *MEASURES}:
                raise ValueError(task)
        if len(history) == 2 and history[0]["outcome"] == "pass":
            raise ValueError("no correction after success")
        first.append(history[0])
        repairs.extend(history[1:])

    attempts = first + repairs
    failures = [r for r in attempts if r["outcome"] != "pass"]
    correct = len(attempts) - len(failures)
    initial = sum(r["outcome"] == "pass" for r in first)
    usage = totals(attempts)
    cost = usage["cost_microusd"]
    return dict(tasks=len(first), first_correct=initial, first_accuracy=initial / len(first),
                corrections=len(repairs), final_correct=correct, final_accuracy=correct / len(first),
                first=totals(first), repairs=totals(repairs), total=usage,
                failed_attempts=len(failures), failed_usage=totals(failures),
                cost_per_correct_microusd=cost / correct if correct and cost is not None else None)


def synthetic():
    # Fixed artificial values exercise accounting only. No model, timing or billing.
    _, questions = load_questions()
    records = {task: [dict(outcome="pass", input_tokens=10, output_tokens=3,
                           wall_ms=7, cost_microusd=8)] for task in questions}
    for task in ("file-size", "file-all", "tool-zero"):
        records[task][0]["outcome"] = "wrong"
    records["file-size"].append(dict(outcome="pass", input_tokens=12, output_tokens=4,
                                     wall_ms=9, cost_microusd=10))
    records["tool-net"][0]["outcome"] = "invalid"
    records["tool-net"].append(dict(outcome="wrong", input_tokens=13, output_tokens=3,
                                    wall_ms=8, cost_microusd=9))
    records["test-tie"] = [dict(outcome="no_answer", input_tokens=10, wall_ms=6)]
    return records


if __name__ == "__main__":
    print(json.dumps(dict(source="synthetic", model_calls=0, accounting_example=score(synthetic())),
                     indent=2))
