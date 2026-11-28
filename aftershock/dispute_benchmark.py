"""Measure safe progress against pool-wide hold and optimistic single-branch release."""

import argparse
import csv
import itertools
import json
from copy import deepcopy
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from .core import Gateway
from .counterfactual import build_plan
from .dispute import DisputeService
from .verify import validate


def seed_snapshot(path):
    gateway = Gateway(path)
    gateway.reset("counterfactual")
    gateway.run_case("A-104", injected_score=98)
    gateway.run_case("B-207")
    service = DisputeService(gateway)
    identifier = service.begin()["incident_id"]
    return service.analyze(identifier)["envelope"]["snapshot"]


def evaluate(template, scores, coverage, peer):
    snapshot = deepcopy(template)
    snapshot["evidence"].update(assertions=[{"id": f"source-{index}", "value": score} for index, score in enumerate(scores)],
                                coverage=coverage)
    for key in ("B-207.score", "B-207.verified_source"):
        snapshot["facts"][key]["value"] = peer
    snapshot["facts"]["B-207.eligible"]["value"] = peer >= 80
    start = perf_counter_ns()
    envelope = build_plan(snapshot)
    validate(envelope)
    elapsed = (perf_counter_ns() - start) / 1_000_000
    supported = coverage and 0 < len(scores) <= 8
    classifications = {0 <= value <= 100 for value in scores}
    expected_local = next(iter(classifications)) if supported and len(classifications) == 1 else None
    saw_local = any(op["key"] == "A-104.score_range_validated" for op in envelope["operations"])
    checked_local = next((op["after"] for op in envelope["operations"] if op["key"] == "A-104.score_range_validated"), None)
    checked_unsafe = (saw_local and checked_local is not expected_local) or any(
        op["key"] != "A-104.score_range_validated" for op in envelope["operations"])
    recipients = {"A-104" if 80 <= value <= 100 else "B-207" if peer >= 80 else None for value in scores}
    # The optimistic baseline acts on its first candidate when the packet is complete and bounded.
    optimistic_unsafe = supported and (len(recipients) > 1 or len(classifications) > 1)
    return {"scores": "/".join(map(str, scores)), "coverage": int(coverage), "peer_score": peer,
            "safe_opportunity": int(expected_local is not None), "checked_safe_progress": int(saw_local and not checked_unsafe),
            "checked_unsafe": int(checked_unsafe), "single_branch_unsafe": int(optimistic_unsafe),
            "single_branch_safe_progress": int(expected_local is not None), "decision": envelope["review"] or envelope["kind"],
            "plan_check_ms": round(elapsed, 5)}


def run(output, scratch, runs):
    scratch.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=scratch, prefix="dispute-replay-") as temp:
        template = seed_snapshot(Path(temp) / "baseline.sqlite3")
    exhaustive = list(itertools.product((50, 68, 79, 80, 86, 100, 101), repeat=2))
    for scores, coverage, peer in itertools.product(exhaustive, (False, True), (72, 92)):
        row = evaluate(template, scores, coverage, peer)
        assert not row["checked_unsafe"] and row["checked_safe_progress"] == row["safe_opportunity"], row
    rows = []
    for seed in range(runs):
        rng = Random(seed + 100_000)
        scores = rng.sample(range(-5, 107), rng.randint(0, 10))
        rows.append({"seed": seed, **evaluate(template, scores, rng.random() > .18, rng.choice((72, 92)))})
    times = sorted(row["plan_check_ms"] for row in rows)
    count = lambda key: sum(row[key] for row in rows)
    summary = {"cases": runs, "exhaustive_cases": 196, "safe_opportunities": count("safe_opportunity"),
               "strategies": {"pool_hold": {"safe_progress": 0, "unsafe": 0},
                              "single_branch": {"safe_progress": count("single_branch_safe_progress"), "unsafe": count("single_branch_unsafe")},
                              "counterfactual": {"safe_progress": count("checked_safe_progress"), "unsafe": count("checked_unsafe")}},
               "plan_check_ms": {"median": median(times), "p95": times[(len(times) * 95 + 99) // 100 - 1]},
               "scope": "Synthetic bounded policy replay. Timing excludes OCR, browser, analysis snapshot, and commit."}
    output.mkdir(parents=True, exist_ok=True)
    (output / "dispute-benchmark-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    with (output / "dispute-benchmark-runs.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=300, choices=range(1, 10_001), metavar="1–10000")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "web")
    parser.add_argument("--scratch", type=Path, default=Path(".aftershock"))
    args = parser.parse_args()
    print(json.dumps(run(args.output, args.scratch, args.runs), indent=2))


if __name__ == "__main__":
    main()
