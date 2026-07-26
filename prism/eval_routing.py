"""One-command routing eval: python -m prism.eval_routing
Sends every case in data/routing_eval.jsonl through the classifier only (no
upstream calls) and prints the JSON report from docs/EVALUATION_GUIDE.md.
"""
import json
from pathlib import Path

from prism.embeddings import Embedder
from prism.routing import Router


def length_baseline(prompt: str) -> str:
    return "smart" if len(prompt) > 150 else "fast"


def main():
    cases = [json.loads(line) for line in
             Path("data/routing_eval.jsonl").read_text().splitlines() if line.strip()]
    router = Router(Embedder())
    report_cases, correct, baseline_correct = [], 0, 0
    for c in cases:
        actual, reason = router.classify([{"role": "user", "content": c["prompt"]}])
        correct += actual == c["expected_tier"]
        baseline_correct += length_baseline(c["prompt"]) == c["expected_tier"]
        report_cases.append({"id": c["id"], "expected": c["expected_tier"],
                             "actual": actual, "reason": reason})
    print(json.dumps({
        "total": len(cases),
        "correct": correct,
        "accuracy": round(correct / len(cases), 3),
        "length_baseline_accuracy": round(baseline_correct / len(cases), 3),
        "cases": report_cases,
    }, indent=2))


if __name__ == "__main__":
    main()
