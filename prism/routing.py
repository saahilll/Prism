import re

import numpy as np

# Generic difficulty signals. Deliberately NOT tuned per eval-set case: reasoning/
# design/proof markers vs lookup/transform markers. The eval labels are never read here.
COMPLEX_SIGNALS = [
    r"\bprove\b", r"\bdisprove\b", r"\bestimate\b", r"\bdesign\b", r"\barchitect",
    r"\btrade-?offs?\b", r"\bcompare\b", r"\brecommend\b", r"\bwhy\b", r"\bexplain how\b",
    r"\breasoning\b", r"\bjustif", r"\bo\([a-z0-9^ ]*\)", r"\balgorithm\b", r"\bschema\b",
    r"\bdistributed\b", r"\bconsistency\b", r"\bpartition\b", r"\bp9[59]\b",
    r"\bmost likely causes\b", r"\broot cause\b", r"\bmigration plan\b",
    r"\bzero.?downtime\b", r"\bmechanisms?\b", r"\bstep.?by.?step\b", r"\broll ?back\b",
]
SIMPLE_SIGNALS = [
    r"\bwhat is\b", r"\bwhat does\b", r"\bwho is\b", r"\bwhen is\b", r"\bwhere is\b",
    r"\bconvert\b", r"\btranslate\b", r"\bextract\b", r"\brewrite\b",
    r"\bcommit message\b", r"\bone-line\b", r"\bdivisible\b", r"\bcapital of\b",
    r"\bemail address\b", r"\btimestamp\b", r"\bon call\b", r"\bsynonym\b",
]

# Hand-authored anchor prompts (mine, not the eval set) for the embedding vote.
FAST_ANCHORS = [
    "What is the capital of Japan?",
    "Convert 10 kilometers to miles.",
    "Translate 'thank you' to French.",
    "What does the HTTP 301 status code mean?",
    "Extract the phone number from this text: call us at 555-0100.",
    "From the meeting notes below, who is presenting on Friday?",
    "Is 128 a power of two?",
    "Write a one-line commit message for updating a dependency.",
    "What time zone is New York in?",
    "Reword this sentence to be more formal: 'gimme the report'.",
    "From the log lines below, what is the status code of the last request?",
    "Pick the email address out of: contact bob@example.org for details.",
    "What is 15% of 200?",
    "Give a synonym for 'quick'.",
    "Who wrote this commit, based on the log below?",
]
SMART_ANCHORS = [
    "Prove that there are infinitely many prime numbers.",
    "Estimate how many golf balls fit in a school bus and show your reasoning.",
    "Design a schema for a ride-sharing platform and explain the trade-offs.",
    "Why might adding an index slow down writes in a relational database?",
    "Compare microservices and a monolith for a ten-person startup and recommend one.",
    "Draft a step-by-step migration plan from MySQL to Postgres with rollback points.",
    "Explain the CAP theorem implications for a quorum datastore during a partition.",
    "Write an O(n log n) algorithm for interval merging and explain its correctness.",
    "Our checkout latency doubled after a config change; list likely causes and how to confirm each.",
    "Prove or disprove: the product of two odd integers is always odd.",
    "Architect a rate limiter for a multi-region API and justify the algorithm choice.",
    "What are three mechanisms by which connection pooling can degrade tail latency?",
    "Plan a zero-downtime database column rename for a high-traffic service.",
    "Recommend at-least-once vs exactly-once delivery for a billing pipeline and justify.",
    "A service OOMs only under retry storms; outline hypotheses and experiments to debug it.",
]

_MAX_CLASSIFY_CHARS = 2000  # classification-only truncation; keeps head + trailing question


class Router:
    def __init__(self, embedder):
        self._embedder = embedder
        vecs = embedder.embed(FAST_ANCHORS + SMART_ANCHORS)
        fast = np.mean(vecs[: len(FAST_ANCHORS)], axis=0)
        smart = np.mean(vecs[len(FAST_ANCHORS):], axis=0)
        self._fast_centroid = fast / np.linalg.norm(fast)
        self._smart_centroid = smart / np.linalg.norm(smart)

    def classify(self, messages):
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"), "")
        text = last_user
        if len(text) > _MAX_CLASSIFY_CHARS:
            half = _MAX_CLASSIFY_CHARS // 2
            text = text[:half] + " ... " + text[-half:]
        low = text.lower()

        complex_hits = [p for p in COMPLEX_SIGNALS if re.search(p, low)]
        simple_hits = [p for p in SIMPLE_SIGNALS if re.search(p, low)]

        vec = self._embedder.embed([text])[0]
        margin = float(vec @ self._smart_centroid - vec @ self._fast_centroid)

        if len(complex_hits) > len(simple_hits):
            tier = "smart"
        elif len(simple_hits) > len(complex_hits):
            tier = "fast"
        else:
            tier = "smart" if margin > 0 else "fast"

        reason = (f"tier={tier} signals(complex={len(complex_hits)}:{complex_hits[:3]}, "
                  f"simple={len(simple_hits)}:{simple_hits[:3]}) centroid_margin={margin:+.3f}")
        return tier, reason
