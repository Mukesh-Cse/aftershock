"""Measure selective recovery planning against unrelated synthetic audit history."""

import argparse
import json
import sqlite3
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns, time_ns

from .external_gateway import Effect, ExternalGateway, encode, sha256


def add_unrelated_writes(gateway, count):
    # Seed through the ordinary effect persistence path in one transaction. Fixture setup is excluded from latency.
    principal = "healthy"
    with gateway.transaction() as db:
        for index in range(count):
            action_id = f"{index:032x}"
            context = Effect(db, action_id, principal, "benchmark")
            record = context.read("record:B-207")
            value = f"healthy-{index}@example.invalid"
            context.write(record["key"], {**record["value"], "contact": value})
            intent = encode({"tool": "record.update_contact", "task_id": "benchmark", "arguments": {
                "record_id": "B-207", "expected_version": index, "contact": value}})
            db.execute("INSERT INTO accepted_intents VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
                       (action_id, principal, f"seed-{index}", "record.update_contact", "benchmark", intent,
                        sha256(intent), encode({"action_id": action_id}), time_ns()))
            context.persist()


def trial(path, unrelated_writes, samples):
    gateway = ExternalGateway(path)
    token = gateway.provision("suspect", "records")
    gateway.provision("healthy", "records")
    status, reply, _ = gateway.call(f"Bearer {token}", "record.update_contact", "fixture", {
        "task_id": "benchmark", "arguments": {"record_id": "A-104", "expected_version": 0, "contact": "bad@example.invalid"}})
    if status != 200:
        raise RuntimeError(f"Benchmark fixture failed: {reply}")
    selected = [reply["action_id"]]
    incident = gateway.contain_action(selected[0])["incident_id"]
    add_unrelated_writes(gateway, unrelated_writes)
    expected = gateway.recovery_plan(incident, selected)
    if expected["blockers"] or len(expected["changes"]) != 1 or expected["changes"][0]["value"]["contact"] != "applicant-a@example.invalid":
        raise RuntimeError("Benchmark plan did not restore the selected record.")

    timings = []
    for _ in range(samples):
        started = perf_counter_ns()
        plan = gateway.recovery_plan(incident, selected)
        timings.append((perf_counter_ns() - started) / 1_000_000)
        if plan != expected:
            raise RuntimeError("Benchmark planning changed its result across samples.")
    receipt = gateway.apply_recovery(incident, selected, expected["digest"])
    with gateway.transaction(write=False) as db:
        healthy = db.execute("SELECT version,producer_action_id FROM resource_facts WHERE resource_key='record:B-207'").fetchone()
        correct_healthy_state = (unrelated_writes, f"{unrelated_writes - 1:032x}" if unrelated_writes else None)
        if tuple(healthy) != correct_healthy_state or receipt["repair_action_id"] is None:
            raise RuntimeError("Benchmark repair changed healthy state or failed to apply.")
    ordered = sorted(timings)
    return {"unrelated_writes": unrelated_writes, "samples": samples, "median_ms": round(median(timings), 3),
            "p95_ms": round(ordered[(samples * 95 + 99) // 100 - 1], 3), "timings_ms": timings,
            "selected_resource_restored": True, "unrelated_resource_preserved": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[0, 1000, 10000, 30000])
    parser.add_argument("--samples", type=int, default=25)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if not 5 <= options.samples <= 200 or any(not 0 <= size <= 100000 for size in options.sizes):
        parser.error("Use 5–200 samples and 0–100,000 unrelated writes per fixture.")
    scratch = Path(".aftershock")
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=scratch, prefix="recovery-benchmark-") as temporary:
        trials = [trial(Path(temporary) / f"case-{index}.sqlite3", size, options.samples) for index, size in enumerate(options.sizes)]
    report = {"metric": "local recovery-plan call including SQLite snapshot and digest", "sqlite_version": sqlite3.sqlite_version,
              "trials": trials}
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps([{key: value for key, value in row.items() if key != "timings_ms"} for row in trials], indent=2))


if __name__ == "__main__":
    main()
