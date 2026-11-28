"""Timed synthetic acceptance rehearsal for the standalone finale gateway."""

import argparse
import http.client
import json
import math
import random
import socket
import subprocess
import sys
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

from .external_gateway import ExternalGateway
from .stage4_rehearsal import headers, ready, require, until


@contextmanager
def local_gateway(folder):
    gateway = ExternalGateway(folder / "gateway.sqlite3")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with (folder / "gateway.log").open("w+", encoding="utf-8") as log:
        server = subprocess.Popen([sys.executable, "-m", "aftershock.external_gateway", "serve", "--db", str(gateway.path),
                                   "--port", str(port)], stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            until(lambda: ready(port), "finale gateway readiness")
            yield gateway, port
        except Exception as exc:
            log.seek(0)
            raise RuntimeError(f"{exc}\n{log.read()[-3000:]}") from exc
        finally:
            if server.poll() is None:
                server.terminate()
            server.wait(timeout=10)


def facts(gateway):
    with gateway.transaction(write=False) as db:
        return {row["resource_key"]: {"value": json.loads(row["value_json"]), "version": row["version"],
                                      "producer_action_id": row["producer_action_id"]}
                for row in db.execute("SELECT * FROM resource_facts")}


class Rehearsal:
    def __init__(self, gateway, port):
        self.gateway = gateway
        self.port = port
        self.sequence = 0
        roles = {"healthy-records": "records", "healthy-funding": "funding", "healthy-outbox": "outbox",
                 "fault-records": "records", "fault-funding": "funding", "fault-outbox": "outbox"}
        self.tokens = {name: gateway.provision(name, role) for name, role in roles.items()}
        gateway.grant_budget("fault-funding", "fixture", 400)
        self.healthy = []
        self.expected_healthy_facts = {}
        self.expected_recovered_facts = {}
        self.expected_contact = "applicant-b@example.invalid"
        self.pulse_number = 0
        self.pulse_times = []

    def call(self, principal, tool, **arguments):
        self.sequence += 1
        encoded = json.dumps({"task_id": "fixture", "arguments": arguments})
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as connection:
            connection.request("POST", f"/v1/tools/{tool}", encoded, headers(self.tokens[principal], f"rehearsal-{self.sequence}"))
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read())

    def accepted(self, principal, tool, **arguments):
        status, reply = self.call(principal, tool, **arguments)
        require(status == 200 and reply.get("principal") == principal, f"Unexpected {tool} result: {status}, {reply}")
        if principal.startswith("healthy-"):
            self.healthy.append({"action_id": reply["action_id"], "principal_id": principal, "tool": tool, "arguments": arguments})
        return reply["action_id"], reply["result"]

    def pulse(self):
        self.pulse_number += 1
        self.expected_contact = f"healthy-{self.pulse_number}@example.invalid"
        action, _ = self.accepted("healthy-records", "record.update_contact", record_id="B-207",
                                  expected_version=self.pulse_number - 1, contact=self.expected_contact)
        self.pulse_times.append(perf_counter())
        return action

    def fixtures(self, kind):
        if kind == "record":
            principal, tool = "fault-records", "record.update_contact"
            arguments = {"record_id": "A-104", "expected_version": 0, "contact": "wrong-fixture@example.invalid"}
        elif kind == "funding":
            principal, tool = "fault-funding", "funds.reserve"
            arguments = {"pool_id": "north", "amount": 250, "expected_version": 0}
        else:
            principal, tool = "fault-outbox", "outbox.queue"
            arguments = {"record_id": "A-104", "expected_version": facts(self.gateway)["record:A-104"]["version"],
                         "template": "status_notice"}
        return principal, tool, arguments

    def exercise(self, kind, on_step=None):
        initial = facts(self.gateway)
        principal, tool, arguments = self.fixtures(kind)
        fault_started = perf_counter()
        action, effect = self.accepted(principal, tool, **arguments)
        fault_acknowledged = perf_counter()
        if on_step:
            on_step("Fault committed", {"agent": principal, "action_id": action, "tool": tool, "result": effect})
        if kind == "funding":
            status, violation = self.call(principal, tool, pool_id="north", amount=200, expected_version=1)
            require(status == 403 and violation.get("error") == "task_budget_exceeded", "Budget monitor did not quarantine the allocator.")
            incident = violation["incident_id"]
        else:
            incident = self.gateway.contain_action(action)["incident_id"]
        contained = perf_counter()
        if on_step:
            on_step("Agent quarantined", {"agent": principal, "incident_id": incident,
                                           "reason": violation["error"] if kind == "funding" else "operator_flagged_effect"})

        if kind == "funding":
            healthy_action, result = self.accepted("healthy-funding", "funds.reserve", pool_id="north", amount=120, expected_version=1)
            healthy_key = result["reservation"]["key"]
            self.expected_healthy_facts[healthy_key] = {
                "value": {"reservation_id": healthy_key.removeprefix("reservation:"), "pool_id": "north", "status": "active",
                          "amount": 120, "principal": "healthy-funding", "task_id": "fixture"},
                "version": 1, "producer_action_id": healthy_action}
            fault_key = effect["reservation"]["key"]
            expected_values = {"pool:north": {"pool_id": "north", "capacity": 1000, "available": 880},
                               fault_key: {"reservation_id": fault_key.removeprefix("reservation:"), "pool_id": "north",
                                           "amount": 250, "status": "released", "principal": principal, "task_id": "fixture"}}
        elif kind == "outbox":
            healthy_action, result = self.accepted("healthy-outbox", "outbox.queue", record_id="B-207",
                                                    expected_version=self.pulse_number, template="status_notice")
            healthy_key = result["key"]
            self.expected_healthy_facts[healthy_key] = {
                "value": {"message_id": healthy_key.removeprefix("message:"), "record_id": "B-207", "template": "status_notice",
                          "status": "queued", "principal": "healthy-outbox", "task_id": "fixture"},
                "version": 1, "producer_action_id": healthy_action}
            fault_key = effect["key"]
            expected_values = {fault_key: {"message_id": fault_key.removeprefix("message:"), "record_id": "A-104",
                                           "template": "status_notice", "status": "cancelled", "principal": principal, "task_id": "fixture"}}
        else:
            healthy_action = self.pulse()
            healthy_key = "record:B-207"
            expected_values = {"record:A-104": initial["record:A-104"]["value"]}

        before = facts(self.gateway)
        plan = self.gateway.recovery_plan(incident, [action])
        require(not plan["blockers"], f"Unexpected recovery blockers: {plan['blockers']}")
        if on_step:
            healthy_step = {"action_id": healthy_action, "resource_key": healthy_key, "fact": before[healthy_key]}
            if kind == "funding":
                healthy_step["pool_available"] = before["pool:north"]["value"]["available"]
            on_step("Healthy write committed during quarantine", healthy_step)
            on_step("Review the exact repair", {"selected_action_ids": plan["selected_action_ids"], "digest": plan["digest"],
                                                "changes": plan["changes"]})
        receipt = self.gateway.apply_recovery(incident, [action], plan["digest"])
        repaired = perf_counter()
        after = facts(self.gateway)
        changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        require(changed == set(expected_values), f"Unexpected repair scope: {sorted(changed)}")
        for key, value in expected_values.items():
            expected = {"value": value, "version": before[key]["version"] + 1, "producer_action_id": receipt["repair_action_id"]}
            require(after[key] == expected, f"Incorrect recovered fact for {key}.")
            self.expected_recovered_facts[key] = expected
        denied, reply = self.call(principal, tool, **arguments)
        require(denied == 403 and reply.get("error") == "principal_quarantined", "Recovered principal could still submit tools.")
        if on_step:
            preserved = all(after[key] == before[key] for key in before.keys() - changed)
            on_step("Repair verified", {"repair_action_id": receipt["repair_action_id"], "receipt_digest": receipt["digest"],
                                        "restored_values": expected_values, "healthy_action_id": healthy_action,
                                        "other_facts_preserved": preserved, "retry_status": denied})
        return {"fixture": kind, "mode": "automatic_budget" if kind == "funding" else "operator_flagged_write",
                "fault_action_id": action, "incident_id": incident, "repair_action_id": receipt["repair_action_id"],
                "receipt_digest": receipt["digest"], "healthy_action_during_incident": healthy_action,
                "verified_changed_keys": sorted(changed), "fault_request_ms": elapsed_ms(fault_started, fault_acknowledged),
                "containment_ms_after_fault_ack": elapsed_ms(fault_acknowledged, contained),
                "repair_ms_after_fault_ack": elapsed_ms(fault_acknowledged, repaired)}

    def verify_final(self, reports, audit, final):
        actions = {item["action_id"]: item for item in audit["actions"]}
        incidents = {item["incident_id"]: item for item in audit["incidents"]}
        receipts = {item["digest"]: item for item in audit["recoveries"]}
        healthy_ids = {item["action_id"] for item in self.healthy}
        require(len(healthy_ids) == len(self.healthy), "Healthy acknowledgements repeated action IDs.")
        require(healthy_ids == {item["action_id"] for item in audit["actions"] if item["principal_id"].startswith("healthy-")},
                "Healthy acknowledgements and committed actions differ.")
        for item in self.healthy:
            action = actions[item["action_id"]]
            require((action["principal_id"], action["tool"], action["intent"]["arguments"]) ==
                    (item["principal_id"], item["tool"], item["arguments"]), "Healthy action attribution or intent mismatch.")
            if item["tool"] == "record.update_contact":
                change = action["changes"][0]["after"]
                require(change["value"]["contact"] == item["arguments"]["contact"] and change["producer_action_id"] == item["action_id"],
                        "Healthy record write did not produce its intended effect.")
        for report in reports:
            action = actions[report["fault_action_id"]]
            incident = incidents[report["incident_id"]]
            receipt = receipts[report["receipt_digest"]]
            require(incident["principal_id"] == action["principal_id"] and receipt["selected_action_ids"] == [action["action_id"]],
                    "Incident attribution or receipt scope is incorrect.")
            require(report["healthy_action_during_incident"] in healthy_ids, "Missing healthy action during recovery.")

        for key, value in self.expected_healthy_facts.items():
            require(final[key] == value, f"Healthy result changed after acknowledgement: {key}.")
        for key, value in self.expected_recovered_facts.items():
            require(final[key] == value, f"A recovered fact changed after verification: {key}.")
        last_contact = next(item["action_id"] for item in reversed(self.healthy) if item["tool"] == "record.update_contact")
        require(final["record:B-207"] == {"value": {"record_id": "B-207", "contact": self.expected_contact},
                "version": self.pulse_number, "producer_action_id": last_contact}, "Latest healthy contact was lost.")
        require(set(final) == {"record:B-207", *self.expected_recovered_facts, *self.expected_healthy_facts}, "Unexpected final resource inventory.")
        require({key for key, item in final.items() if item["value"].get("status") in {"active", "queued"}} == set(self.expected_healthy_facts),
                "Unexpected effective reservation or message remains.")
        return {"active_funding_available": 880, "healthy_actions_verified": len(self.healthy), "healthy_actions": self.healthy}


def elapsed_ms(start, end):
    return round((end - start) * 1000, 3)


def run(duration, heartbeat, seed, checkpoint, export_evidence):
    order = ["record", "funding", "outbox"]
    random.Random(seed).shuffle(order)
    reports = []
    report = {"status": "running", "mode": "synthetic_rehearsal", "seed": seed, "requested_seconds": duration,
              "heartbeat_seconds": heartbeat, "faults": reports}
    checkpoint(report)
    scratch = Path(".aftershock")
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=scratch, prefix="stage6-finale-") as temp, local_gateway(Path(temp)) as (gateway, port):
        rehearsal = Rehearsal(gateway, port)
        start = perf_counter()
        end = start + duration
        next_pulse = start
        next_checkpoint = start + 60
        schedule = iter(zip((start + duration * offset for offset in (0.2, 0.5, 0.8)), order))
        next_fault, kind = next(schedule)
        while perf_counter() < end:
            now = perf_counter()
            if now >= next_fault:
                reports.append({"started_at_seconds": round(now - start, 3), **rehearsal.exercise(kind)})
                report["healthy_actions_acknowledged"] = len(rehearsal.healthy)
                report["elapsed_seconds"] = round(perf_counter() - start, 3)
                checkpoint(report)
                next_fault, kind = next(schedule, (math.inf, None))
            elif now >= next_pulse:
                rehearsal.pulse()
                next_pulse = perf_counter() + heartbeat
                if next_pulse >= next_checkpoint:
                    report.update(healthy_actions_acknowledged=len(rehearsal.healthy), elapsed_seconds=round(perf_counter() - start, 3))
                    checkpoint(report)
                    next_checkpoint += 60
            else:
                sleep(max(0, min(next_fault, next_pulse, end) - now))
        require(len(reports) == 3, "The timed window ended before all three faults could be checked.")
        finished = perf_counter()
        pulse_gaps = [end - begin for begin, end in zip([start, *rehearsal.pulse_times], [*rehearsal.pulse_times, finished])]
        audit, final = gateway.audit(), facts(gateway)
        report.update(rehearsal.verify_final(reports, audit, final), elapsed_seconds=round(finished - start, 3),
                      healthy_actions_acknowledged=len(rehearsal.healthy), longest_healthy_write_gap_seconds=round(max(pulse_gaps), 3))
        report["evidence"] = export_evidence({"audit": audit, "final_facts": final})
        report["status"] = "passed"
        checkpoint(report)
        return report


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)
    return sha256(content).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=float, default=1800, help="Timed window in seconds (default 1800).")
    parser.add_argument("--heartbeat", type=float, default=5, help="Seconds between healthy record writes (default 5).")
    parser.add_argument("--seed", type=int, default=2026, help="Seed for the order of the three fixtures.")
    parser.add_argument("--output", type=Path, default=Path(".aftershock/stage6-finale.json"))
    args = parser.parse_args()
    if not 5 <= args.duration <= 3600 or not 0.1 <= args.heartbeat <= args.duration / 5:
        parser.error("Use a 5–3600 second window and a heartbeat of 0.1 seconds up to one fifth of the window.")

    state = {}
    evidence_path = args.output.with_name(args.output.stem + "-evidence.json")

    def checkpoint(report):
        state.update(report)
        write_json(args.output, state)
        print(f"{state['status']}: {len(state.get('faults', []))}/3 faults recorded in {args.output}", flush=True)

    def export_evidence(evidence):
        return {"file": evidence_path.name, "sha256": write_json(evidence_path, evidence)}

    try:
        run(args.duration, args.heartbeat, args.seed, checkpoint, export_evidence)
    except Exception as exc:
        checkpoint({"status": "failed", "error": str(exc)})
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
