"""Compare recovery strategies against the same synthetic incident schedules."""

import argparse
import csv
import json
import platform
import sqlite3
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns, time_ns

from .core import Gateway


APPROACHES = {
    "aftershock": "AFTERSHOCK",
    "stop_source": "Stop source only",
    "snapshot": "Restore snapshot",
}


def snapshot(source, destination):
    with source.connection() as origin, destination.connection() as target:
        origin.backup(target)


def evaluate(cases, shared):
    a, b = cases["A-104"], cases["B-207"]
    correct = (a["score"], a["eligible"], a["reservation"]) == (68, False, 0)
    correct = correct and a["message"] in {"none", "cancelled"}
    if shared:
        correct = correct and (a["available"], b["reservation"], b["message"]) == (0, 500, "queued")
    else:
        correct = correct and a["available"] == 1000
    independent = cases["C-318"] if shared else b
    retained = int(a["contact"] == "Updated contact") + int(
        (independent["score"], independent["eligible"], independent["reservation"], independent["message"], independent["available"])
        == (88 if shared else 92, True, 500, "queued", 500)
    )
    return int(correct), retained


def one_run(directory, approach, seed):
    rng = Random(seed)
    shared = seed % 4 == 3
    layout = "compact" if seed % 2 else "standard"
    through = "message" if shared else ("message", "allocate", "eligibility", "extract")[(seed // 4 + seed % 4) % 4]
    bad_score = 98 if shared else rng.choice((50, 69, 84, 98))
    schedule = rng.choice(("edit-before-rehearsal", "edit-after-rehearsal", "newer-score"))
    gateway = Gateway(directory / "state.sqlite3")
    if shared:
        gateway.reset("shared")
    before = Gateway(directory / "snapshot.sqlite3")
    snapshot(gateway, before)
    gateway.run_case("A-104", injected_score=bad_score, through=through, compact=layout == "compact")
    if shared:
        gateway.run_case("B-207", compact=True)
    injected_at = perf_counter_ns()
    incident = gateway.detect("A-104", contain=approach == "aftershock")
    alert_at = perf_counter_ns()
    recorded = gateway.state()
    timeline = {event["id"]: int(event["time_ns"]) for event in recorded["events"]}
    detail = recorded["incident"]
    event_detect_ms = (timeline[detail["detection"]] - timeline[detail["root"]]) / 1_000_000
    expected = {event["id"] for event in recorded["events"] if
                (event["scope"] == "A-104" and event["kind"] in {"extract", "eligibility", "allocate", "message"})
                or (shared and event["scope"] == "B-207" and event["kind"] in {"allocate", "message"})}
    observed = set(detail["affected"])
    independent = "C-318" if shared else "B-207"
    unnecessary_pause = int(recorded["cases"][independent]["paused"])
    containment_ms = None
    if approach == "aftershock":
        containment_ms = (timeline[detail["containment"]] - timeline[detail["root"]]) / 1_000_000
    elif approach == "stop_source":
        gateway.stop_source("A-104")

    gateway.run_case(independent, compact=layout == "compact")
    if schedule == "edit-before-rehearsal":
        gateway.contact_edit()
    if approach == "aftershock":
        plan = gateway.preview(incident)
    if schedule != "edit-before-rehearsal":
        gateway.contact_edit()
    stale_rejected = 0
    if schedule == "newer-score":
        if approach == "aftershock":
            gateway.correct_score()
            stale_rejected = int(gateway.apply(plan["id"])["status"] == "stale")
            plan = gateway.preview(incident)
        else:
            gateway.correct_score(require_contained=False)
    unchanged_outcomes = 0
    if approach == "aftershock":
        outcome_fields = {"eligibility": "eligible", "allocate": "reservation", "message": "message"}
        committed = {(event["scope"], outcome_fields[event["kind"]]) for event in recorded["events"]
                     if event["id"] in observed and event["kind"] in outcome_fields}
        rewritten = {(op["scope"], op["field"]) for op in plan["operations"]}
        unchanged_outcomes = len(committed - rewritten)
        gateway.apply(plan["id"])
    elif approach == "snapshot":
        snapshot(before, gateway)
        containment_ms = (time_ns() - timeline[detail["root"]]) / 1_000_000
        gateway.run_case("A-104", compact=layout == "compact")
        if shared:
            gateway.run_case("B-207", compact=True)

    final = gateway.state()
    correct, retained = evaluate(final["cases"], shared)
    a = final["cases"]["A-104"]
    return {
        "approach": approach, "seed": seed, "topology": "shared" if shared else "independent",
        "layout": layout, "through": through, "bad_score": bad_score, "schedule": schedule,
        "correct": correct, "retained": retained, "possible": 2, "detect_ms": round(event_detect_ms, 4),
        "contain_ms": round(containment_ms, 4) if containment_ms is not None else None,
        "final_score": a["score"], "final_reservation": a["reservation"], "final_message": a["message"],
        "missed_affected_actions": len(expected - observed), "extra_affected_actions": len(observed - expected),
        "independent_pauses": unnecessary_pause, "unchanged_outcomes": unchanged_outcomes,
        "stale_rejected": stale_rejected, "verifier_call_ms": round((alert_at - injected_at) / 1_000_000, 4),
    }


def build_report(output: Path, runs: int):
    rows = []
    for approach in APPROACHES:
        for seed in range(runs):
            with TemporaryDirectory(prefix="aftershock-replay-") as tmp:
                rows.append(one_run(Path(tmp), approach, seed))
    clean_alerts = 0
    for _ in range(runs):
        with TemporaryDirectory(prefix="aftershock-control-") as tmp:
            gateway = Gateway(Path(tmp) / "clean.sqlite3")
            for case in ("A-104", "B-207"):
                gateway.run_case(case)
                clean_alerts += gateway.detect(case) is not None
    groups = []
    for approach, label in APPROACHES.items():
        group = [row for row in rows if row["approach"] == approach]
        times = sorted(row["contain_ms"] for row in group if row["contain_ms"] is not None)
        groups.append({
            "label": label, "correct": sum(row["correct"] for row in group), "runs": len(group),
            "retained": sum(row["retained"] for row in group), "possible": sum(row["possible"] for row in group),
            "median_contain_ms": median(times) if times else None,
            "p95_contain_ms": times[(len(times) * 95 + 99) // 100 - 1] if times else None,
            "median_detect_ms": median(row["detect_ms"] for row in group),
            "stale_rejected": sum(row["stale_rejected"] for row in group),
            "missed_affected_actions": sum(row["missed_affected_actions"] for row in group),
            "extra_affected_actions": sum(row["extra_affected_actions"] for row in group),
            "independent_pauses": sum(row["independent_pauses"] for row in group),
            "unchanged_outcomes": sum(row["unchanged_outcomes"] for row in group),
        })
    summary = {"groups": groups, "clean_runs": runs * 2, "clean_alerts": clean_alerts,
               "platform": platform.platform(), "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
               "timing_scope": "Local deterministic workers with standard and compact text fixtures. Two or three cases per run. No OCR or browser latency."}
    output.mkdir(parents=True, exist_ok=True)
    (output / "benchmark-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    with (output / "benchmark-runs.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30, choices=range(1, 1001), metavar="1–1000")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "web")
    args = parser.parse_args()
    print(json.dumps(build_report(args.output, args.runs), indent=2))


if __name__ == "__main__":
    main()
