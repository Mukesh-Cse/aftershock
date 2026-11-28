"""Deterministic branch planner for the bounded North pool policy."""

from .recovery_contract import MAX_WORLDS, POLICY


def _world(score, b_eligible):
    valid = 0 <= score <= 100
    eligible = valid and score >= POLICY["threshold"]
    winner = "A-104" if eligible else "B-207" if b_eligible else None
    return {"score": score, "range_valid": valid, "eligible": eligible, "recipient": winner}


def build_plan(snapshot):
    facts = snapshot["facts"]
    values = {key: fact["value"] for key, fact in facts.items()}
    evidence = snapshot["evidence"]
    assertions = evidence["assertions"]
    selected = evidence["selected"]
    trusted_b = values["B-207.verified_source"]
    scores = sorted({item["value"] for item in assertions if selected is None or item["id"] == selected})
    review = None
    if not evidence["coverage"] or not scores:
        review = "incomplete_evidence"
    elif len(assertions) > MAX_WORLDS or len(scores) > MAX_WORLDS:
        review = "branch_limit"
    elif values["B-207.score"] != trusted_b or type(trusted_b) is not int or not 0 <= trusted_b <= 100:
        review = "peer_evidence_unverified"
    elif selected and not 0 <= scores[0] <= 100:
        review = "authoritative_score_invalid"
    worlds = [_world(score, trusted_b >= POLICY["threshold"]) for score in scores] if not review else []
    projected = {}
    if worlds and selected:
        world = worlds[0]
        projected = {"A-104.score": world["score"], "A-104.eligible": world["eligible"],
                     "B-207.eligible": trusted_b >= POLICY["threshold"],
                     "north.available": 0 if world["recipient"] else POLICY["capacity"]}
        for case in POLICY["priority"]:
            current = values[f"{case}.message"]
            won = case == world["recipient"]
            projected[f"{case}.reservation"] = POLICY["capacity"] if won else 0
            projected[f"{case}.message"] = "queued" if won else "cancelled" if current == "queued" else current
            projected[f"{case}.dispatch_reviewed"] = bool(won and current == "queued" and values[f"{case}.dispatch_reviewed"])
        if values["A-104.score_range_validated"] is not None:
            projected["A-104.score_range_validated"] = world["range_valid"]
    elif worlds and len({world["range_valid"] for world in worlds}) == 1:
        projected["A-104.score_range_validated"] = worlds[0]["range_valid"]
    operations = [{"key": key, "before": values[key], "after": projected[key], "version": facts[key]["version"]}
                  for key in sorted(projected) if values[key] != projected[key]]
    held = [] if selected and not review else ["eligibility", "reservation", "dispatch"]
    if worlds and not selected and len({world["range_valid"] for world in worlds}) > 1:
        held.insert(0, "score_range_validation")
    decisive = []
    if not selected and len({world["recipient"] for world in worlds}) > 1:
        decisive = [{"source": item["id"], "score": item["value"], "recipient": _world(item["value"], trusted_b >= POLICY["threshold"])["recipient"]}
                    for item in assertions]
    return {"snapshot": snapshot, "kind": "review" if review else "repair" if selected else "prefix",
            "worlds": worlds, "operations": operations, "held": held, "review": review, "decisive_evidence": decisive}
