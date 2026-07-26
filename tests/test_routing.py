import json
from pathlib import Path

from prism.routing import Router


def load_eval_cases():
    return [json.loads(line) for line in
            Path("data/routing_eval.jsonl").read_text().splitlines() if line.strip()]


def test_signals_route_traps_correctly(embedder):
    router = Router(embedder)
    tier, reason = router.classify(
        [{"role": "user", "content": "Prove that the square root of 2 is irrational."}])
    assert tier == "smart" and "prove" in reason.lower()
    tier, _ = router.classify(
        [{"role": "user", "content": "Here is a very long roster ... Who is on call this Thursday?"}])
    assert tier == "fast"


def test_eval_accuracy_beats_baseline_floor(embedder):
    """Uses expected_tier as the test assertion -- its documented purpose.
    The labels are never inputs to Router itself."""
    router = Router(embedder)
    cases = load_eval_cases()
    correct = sum(
        1 for c in cases
        if router.classify([{"role": "user", "content": c["prompt"]}])[0] == c["expected_tier"])
    assert correct / len(cases) >= 0.8, f"router accuracy {correct}/{len(cases)} below floor"


def test_reason_is_logged_material(embedder):
    router = Router(embedder)
    tier, reason = router.classify([{"role": "user", "content": "Translate 'hello' to German."}])
    assert tier == "fast"
    assert "tier=fast" in reason
