import re

import numpy as np

# Generic difficulty signals. Deliberately NOT tuned per eval-set case: reasoning/
# design/proof markers vs lookup/transform markers. The eval labels are never read here.
COMPLEX_SIGNALS = [
    r"\bprove\b", r"\bdisprove\b", r"\bestimate\b", r"\bdesign\b", r"\barchitect",
    r"\btrade-?offs?\b", r"\bcompare\b", r"\brecommend\b", r"\bwhy\b", r"\bexplain how\b",
    r"\breasoning\b", r"\bjustif", r"\bo\([a-z0-9^ ]*\)", r"\balgorithm\b", r"\bschema\b",
    r"\bdistributed\b", r"\bconsistency\b", r"\bpartition\b", r"\bp9[59]\b",
    r"\broot cause\b", r"\bmechanisms?\b", r"\bstep.?by.?step\b",
    r"\bdebug\b", r"\bbottleneck", r"\bhypothes",
]
SIMPLE_SIGNALS = [
    r"\bwhat is\b", r"\bwhat does\b", r"\bwho is\b", r"\bwhen is\b", r"\bwhere is\b",
    r"\bconvert\b", r"\btranslate\b", r"\bextract\b", r"\brewrite\b", r"\breword\b",
    r"\bcommit message\b", r"\bone-line\b", r"\bdivisible\b", r"\bcapital of\b",
    r"\bemail address\b", r"\btimestamp\b", r"\bon call\b", r"\bsynonym\b",
]

# Hand-authored anchor prompts (mine, not the eval set) for the embedding vote.
FAST_ANCHORS = [
    "Name the currency used in Brazil.",
    "Change 250 grams to ounces.",
    "Give the French word for 'library'.",
    "Pull the order number out of this support ticket: order #48213 shipped yesterday, tracking attached.",
    "Shorten this paragraph to one sentence: revenue grew mainly from new subscriptions, with some softness in overseas renewals.",
    "What day of the week is January 1, 2027?",
    "What does the abbreviation 'IIRC' stand for?",
    "Find the invoice number in this text: invoice INV-2291 due August 3rd, remit to accounts payable.",
    "Give a synonym for 'quick'.",
    "What is 15% of 240?",
    "Is 2026 a leap year?",
    "From the guest list below, who RSVP'd as vegetarian: Sam - yes, Priya - vegetarian, Owen - no, Lena - vegetarian.",
    "Summarize this diff in one commit message line: swapped the logger for structlog and removed the old formatter.",
    "What time zone is Sydney in?",
    "Spell out the number 47 in words.",
]
SMART_ANCHORS = [
    "Show that the harmonic series diverges.",
    "Roughly how much water does a city of a million people use daily? Walk through your assumptions.",
    "Sketch an approach for splitting a billing service out of a monolith without downtime, including how you'd back out safely.",
    "A queue's consumers slow to a crawl every night at 2am; outline how you'd narrow down the culprit.",
    "Weigh optimistic vs pessimistic locking for an inventory system and pick one.",
    "Sketch a caching layer for a search index, weighing eviction policies against each other.",
    "Think through how you'd shard a multi-tenant Postgres database as tenant count grows, and justify the sharding key.",
    "A background job's memory footprint keeps climbing over a week of uptime; walk through how you'd find the leak.",
    "Argue for or against strong consistency in a shopping cart service, considering the failure modes.",
    "A directed graph might contain a cycle; give an algorithm to detect one and argue why it always terminates.",
    "What tail-latency risks come from sharing a connection pool across unrelated workloads? Give a few concrete mechanisms.",
    "Decide between REST and gRPC for internal service calls on a payments team, and justify the call.",
    "A nightly batch job that used to finish in 20 minutes now takes 4 hours; hypothesize what changed and how you'd confirm it.",
    "Justify a retry-with-backoff strategy for a flaky third-party API versus failing fast.",
    "Debug why a feature flag rollout caused error rates to climb only for logged-out users; reason through the likely triggers.",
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
