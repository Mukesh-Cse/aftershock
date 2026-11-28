"""Independent checker for exported counterfactual plans."""

import argparse
import hmac
import json
from pathlib import Path

from .recovery_contract import FIELDS, MAX_WORLDS, POLICY, digest


class VerificationError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def validate(envelope):
    """Recompute branch effects and verify the submitted sequence from its bound inputs."""
    try:
        _validate(envelope)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise VerificationError("Malformed verification envelope.") from exc


def _validate(envelope):
    snapshot = envelope["snapshot"]
    require(snapshot["policy"] == POLICY, "Unsupported policy version or rules.")
    require(type(snapshot["incident_id"]) is int and snapshot["incident_id"] > 0, "Invalid incident identity.")
    epochs = snapshot["epochs"]
    require(set(epochs) == set(POLICY["priority"]) and all(type(value) is int and value >= 0 for value in epochs.values()),
            "The snapshot must bind both workflow epochs.")
    facts = snapshot["facts"]
    require(set(facts) == {f"{case}.{field}" for case, fields in FIELDS.items() for field in fields}, "Incorrect modeled fact scope.")
    require(all(type(fact["version"]) is int and fact["version"] >= 0 for fact in facts.values()), "Invalid fact version.")
    values = {key: fact["value"] for key, fact in facts.items()}
    reserved = [values[f"{case}.reservation"] for case in POLICY["priority"]]
    require(all(type(amount) is int and amount in {0, 500} for amount in [*reserved, values["north.available"]]), "Invalid balance or reservation.")
    require(sum(reserved) + values["north.available"] == 500 and snapshot["ledger_total"] == sum(reserved), "Starting funding does not reconcile.")
    for case in POLICY["priority"]:
        require(values[f"{case}.message"] in {"none", "queued", "cancelled"}, "Unsupported external effect in this policy.")
        require(type(values[f"{case}.dispatch_reviewed"]) is bool, "Invalid dispatch review state.")
        require(type(values[f"{case}.score"]) is int and type(values[f"{case}.eligible"]) is bool, "Incomplete application state.")
    require(values["A-104.score_range_validated"] is None or type(values["A-104.score_range_validated"]) is bool,
            "Invalid validation result.")

    evidence = snapshot["evidence"]
    assertions = evidence["assertions"]
    selected = evidence["selected"]
    require(type(evidence["revision"]) is int and evidence["revision"] > 0 and type(evidence["coverage"]) is bool,
            "Invalid evidence revision.")
    require(isinstance(assertions, list) and len(assertions) <= 64, "Invalid evidence packet size.")
    by_source = {}
    for assertion in assertions:
        key, value = assertion["id"], assertion["value"]
        require(isinstance(key, str) and 0 < len(key) <= 60 and key not in by_source and type(value) is int,
                "Invalid or duplicate evidence source.")
        by_source[key] = value
    require(selected is None or selected in by_source, "The selected source is absent.")
    scores = sorted(set(by_source.values())) if selected is None else [by_source[selected]]
    require(values["A-104.verified_source"] == ("ambiguous" if selected is None else scores[0]),
            "The authoritative fact disagrees with the evidence register.")
    peer = values["B-207.verified_source"]
    if not evidence["coverage"] or not scores:
        reason = "incomplete_evidence"
    elif len(assertions) > MAX_WORLDS:
        reason = "branch_limit"
    elif type(peer) is not int or peer != values["B-207.score"] or peer < 0 or peer > 100:
        reason = "peer_evidence_unverified"
    elif selected is not None and scores[0] not in range(101):
        reason = "authoritative_score_invalid"
    else:
        reason = None
    require(envelope["review"] == reason, "Incorrect evidence coverage decision.")
    expected_kind = "review" if reason else "prefix" if selected is None else "repair"
    require(envelope["kind"] == expected_kind, "Incorrect plan type.")

    outcomes = []
    for score in [] if reason else scores:
        conditions = {"A-104": score in range(80, 101), "B-207": peer in range(80, 101)}
        recipient = next((case for case in ("A-104", "B-207") if conditions[case]), None)
        outcomes.append({"score": score, "range_valid": score in range(101), "eligible": conditions["A-104"], "recipient": recipient})
    require(envelope["worlds"] == outcomes, "A branch is missing or its outcome is incorrect.")
    disagreement = len({world["range_valid"] for world in outcomes}) > 1
    expected_holds = (["score_range_validation"] if disagreement else []) + ["eligibility", "reservation", "dispatch"]
    require(envelope["held"] == ([] if expected_kind == "repair" else expected_holds), "Incorrect held effects.")
    recipient_by_score = {world["score"]: world["recipient"] for world in outcomes}
    decisive = []
    if selected is None and len(set(recipient_by_score.values())) > 1:
        decisive = [{"source": key, "score": value, "recipient": recipient_by_score[value]} for key, value in by_source.items()]
    require(envelope["decisive_evidence"] == decisive, "Incorrect decisive evidence list.")

    expected = {}
    if expected_kind == "prefix" and not disagreement:
        expected["A-104.score_range_validated"] = outcomes[0]["range_valid"]
    if expected_kind == "repair":
        world = outcomes[0]
        recipient = world["recipient"]
        expected.update({"A-104.score": world["score"], "A-104.eligible": world["eligible"], "B-207.eligible": peer >= 80})
        for case in ("A-104", "B-207"):
            message_key = case + ".message"
            previous = values[message_key]
            expected[case + ".reservation"] = 500 * (case == recipient)
            expected[message_key] = "queued" if case == recipient else {"queued": "cancelled"}.get(previous, previous)
            key = case + ".dispatch_reviewed"
            expected[key] = values[key] if case == recipient and previous == "queued" else False
        expected["north.available"] = 500 - sum(expected[case + ".reservation"] for case in POLICY["priority"])
        if values["A-104.score_range_validated"] is not None:
            expected["A-104.score_range_validated"] = world["range_valid"]
    expected = {key: after for key, after in expected.items() if values[key] != after}

    operations = envelope["operations"]
    require(isinstance(operations, list) and [op["key"] for op in operations] == sorted(expected), "Invalid or incomplete operation sequence.")
    for operation in operations:
        key = operation["key"]
        require(operation["version"] == facts[key]["version"] and digest(operation["before"]) == digest(values[key]),
                "Operation preconditions differ from the snapshot.")
        require(digest(operation["after"]) == digest(expected[key]), "Operation does not match the verified effect.")


def verify_receipt(receipt, expected_digest=None):
    envelope = receipt.get("envelope") if isinstance(receipt, dict) else None
    submitted = receipt.get("digest") if isinstance(receipt, dict) else None
    require(isinstance(envelope, dict) and isinstance(submitted, str), "Receipt must include an envelope and digest.")
    try:
        computed = digest(envelope)
    except (TypeError, ValueError) as exc:
        raise VerificationError("Invalid receipt data.") from exc
    require(hmac.compare_digest(computed, submitted) and (expected_digest is None or hmac.compare_digest(submitted, expected_digest)),
            "Receipt digest differs from the expected value.")
    validate(envelope)
    return envelope


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--expected-digest", help="Digest obtained from the trusted operator console.")
    args = parser.parse_args()
    try:
        if args.receipt.stat().st_size > 256_000:
            raise VerificationError("Receipt exceeds the supported input size.")
        envelope = verify_receipt(json.loads(args.receipt.read_text(encoding="utf-8-sig")), args.expected_digest)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"REJECTED: {exc}\n")
    print(f"VERIFIED {envelope['kind']}: {len(envelope['worlds'])} branch(es), {len(envelope['operations'])} operation(s).")


if __name__ == "__main__":
    main()
