"""Gate 2 — LLM category suggestion + the two-gate orchestrator.

Gate 1 (``memory.py``) auto-labels transactions that closely match enough past
samples. Everything it can't confidently match falls through to here: an LLM is
shown the description, account, amount, the full category list (with the
discretionary/human-only ones flagged), and any sub-threshold past matches as
hints, and proposes a *recommended* category for a human to confirm or override.

Model: ``claude-haiku-4-5`` — this is high-volume, cost-sensitive classification
of short bank descriptors, the textbook Haiku use case. Rows are batched per API
call and the stable category list is prompt-cached to keep cost down. Override
``RECON_GATE2_MODEL`` to change it.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

import anthropic

from recon.memory import MerchantMemory

MODEL = os.environ.get("RECON_GATE2_MODEL", "claude-haiku-4-5")
BATCH_SIZE = 25  # rows per API call

# Categories the model must NOT confidently auto-pick — they're human judgement
# calls (whose expense / which bucket), not derivable from the descriptor.
DISCRETIONARY_IDS = {1, 2, 4, 14, 24, 25, 27, 29, 31, 35, 36, 56}


@dataclass
class Suggestion:
    category_id: int
    confidence: float
    source: str            # "gate1" | "gate2"
    rationale: str         # past examples (gate1) or the LLM's reason (gate2)


def _category_block(categories: dict[int, str]) -> str:
    """Render the category list for the prompt, flagging discretionary ones."""
    lines = []
    for cid in sorted(categories):
        flag = "  [DISCRETIONARY — usually a human call]" if cid in DISCRETIONARY_IDS else ""
        lines.append(f"{cid}: {categories[cid]}{flag}")
    return "\n".join(lines)


_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "category_id": {"type": "integer"},
                    "confidence": {"type": "number"},
                    "rationale": {"type": "string"},
                },
                "required": ["index", "category_id", "confidence", "rationale"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}


class Gate2Classifier:
    def __init__(self, categories: dict[int, str], client: anthropic.Anthropic | None = None):
        self.categories = categories
        self.client = client or anthropic.Anthropic()
        self._system = (
            "You categorise South African household bank transactions into a fixed "
            "set of budget categories. You are given the raw descriptor, the account, "
            "and the amount (negative = money out). Pick the single best category id. "
            "Categories marked [DISCRETIONARY] depend on the household's intent and "
            "usually can't be inferred from the descriptor alone — only choose one if "
            "the descriptor makes it obvious, and give it a LOW confidence so a human "
            "reviews it. Return a confidence in [0,1] reflecting how sure you are.\n\n"
            "Categories:\n" + _category_block(self.categories)
        )

    def classify(self, rows: list[dict]) -> dict[int, Suggestion]:
        """rows: dicts with keys index, raw_description, account, amount, hint(optional).
        Returns {index: Suggestion}."""
        out: dict[int, Suggestion] = {}
        for start in range(0, len(rows), BATCH_SIZE):
            out.update(self._classify_batch(rows[start:start + BATCH_SIZE]))
        return out

    def _classify_batch(self, batch: list[dict]) -> dict[int, Suggestion]:
        lines = []
        for r in batch:
            line = (f'index={r["index"]} | account={r["account"]} | '
                    f'amount={r["amount"]} | "{r["raw_description"]}"')
            if r.get("hint"):
                line += f"\n    (past similar: {r['hint']})"
            lines.append(line)
        user = "Categorise these transactions:\n\n" + "\n".join(lines)

        message = self.client.messages.create(
            model=MODEL,
            max_tokens=4096,
            system=[{"type": "text", "text": self._system,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
        )
        text = next(b.text for b in message.content if b.type == "text")
        results = json.loads(text)["results"]

        out: dict[int, Suggestion] = {}
        for item in results:
            cid = int(item["category_id"])
            conf = float(item["confidence"])
            # Never let the model present a discretionary guess as high-confidence.
            if cid in DISCRETIONARY_IDS:
                conf = min(conf, 0.5)
            out[int(item["index"])] = Suggestion(
                category_id=cid, confidence=round(conf, 4),
                source="gate2", rationale=item.get("rationale", ""),
            )
        return out


def suggest_batch(rows: list[dict], memory: MerchantMemory,
                  categories: dict[int, str],
                  classifier: Gate2Classifier | None = None) -> dict[int, Suggestion]:
    """Two-gate orchestrator over a batch.

    rows: dicts with index, account, amount, raw_description, clean_description,
    canonical_merchant. Gate 1 first; the remainder go to Gate 2 in one batched
    LLM call (with sub-threshold memory matches passed as hints).
    """
    out: dict[int, Suggestion] = {}
    gate2_rows: list[dict] = []

    for r in rows:
        m = memory.lookup(r["clean_description"], r["canonical_merchant"],
                          r["account"], r.get("amount"))
        if m is not None:
            rationale = "matched past: " + "; ".join(m.examples[:2]) if m.examples else \
                        f"{m.support} past samples at {m.level}"
            out[r["index"]] = Suggestion(m.category_id, m.confidence, "gate1", rationale)
        else:
            r = {**r, "hint": memory.hint(r["clean_description"],
                                          r["canonical_merchant"], r["account"], categories)}
            gate2_rows.append(r)

    if gate2_rows:
        classifier = classifier or Gate2Classifier(categories)
        out.update(classifier.classify(gate2_rows))
    return out
