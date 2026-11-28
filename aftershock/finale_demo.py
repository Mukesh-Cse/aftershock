"""Presenter-paced gateway demo with an offline evidence replay."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

DEFAULT_OUTPUT = Path(".aftershock/stage8-demo.json")
STEPS = ("Fault committed", "Agent quarantined", "Healthy write committed during quarantine", "Review the exact repair", "Repair verified")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def print_step(name, detail):
    print(f"\n{name}", flush=True)
    if name == STEPS[0]:
        print(f"{detail['agent']} committed {detail['tool']}\nAction {detail['action_id']}")
        result = detail["result"]
        if "pool" in result:
            print(f"{result['reservation']['value']['amount']} units reserved. {result['pool']['value']['available']} units available.")
        else:
            print(json.dumps(result["value"]))
    elif name == STEPS[1]:
        print(f"{detail['agent']} fenced by {detail['reason']}\nIncident {detail['incident_id']}")
    elif name == STEPS[2]:
        print(f"Action {detail['action_id']}\n{detail['resource_key']}: {json.dumps(detail['fact']['value'])}")
        if "pool_available" in detail:
            print(f"{detail['pool_available']} units available before repair.")
    elif name == STEPS[3]:
        for change in detail["changes"]:
            previous = change["before"]
            difference = {key: [previous["value"].get(key), value] for key, value in change["value"].items()
                          if key not in previous["value"] or previous["value"][key] != value}
            print(f"{previous['key']}: {json.dumps(difference)}")
        print(f"Preview digest {detail['digest']}")
    else:
        for key, value in detail["restored_values"].items():
            print(f"{key}: {json.dumps(value)}")
        print(f"Healthy action {detail['healthy_action_id']} survived. Fenced retry returned HTTP {detail['retry_status']}.")
        print(f"Repair receipt {detail['receipt_digest']}")


def verify_capture(report, evidence):
    require(report.get("status") == "passed", "A completed demo capture is required.")
    require(tuple(event["name"] for event in report["steps"]) == STEPS, "Unexpected demo step sequence.")
    fault, fence, healthy, plan, repaired = (event["detail"] for event in report["steps"])
    audit, final = evidence["audit"], evidence["final_facts"]
    actions = {item["action_id"]: item for item in audit["actions"]}
    incidents = {item["incident_id"]: item for item in audit["incidents"]}
    receipts = {item["digest"]: item for item in audit["recoveries"]}
    receipt = receipts[repaired["receipt_digest"]]
    principal = fault["agent"]
    fault_action = actions[fault["action_id"]]
    incident = incidents[fence["incident_id"]]
    require(principal == fault_action["principal_id"] == incident["principal_id"] == fence["agent"]
            and fence["reason"] == incident["reason"], "Fault attribution did not match the audit.")
    committed = {change["key"]: change["after"] for change in fault_action["changes"]}
    fault_result = fault["result"]
    displayed = [fault_result["pool"], fault_result["reservation"]] if fault_action["tool"] == "funds.reserve" else [fault_result]
    require(fault["tool"] == fault_action["tool"] and committed == {fact["key"]: fact for fact in displayed},
            "The displayed fault did not match the committed values.")
    require(receipt["incident_id"] == fence["incident_id"] and receipt["selected_action_ids"] == plan["selected_action_ids"] == [fault["action_id"]],
            "Repair scope did not match the approved action.")
    require(receipt["digest"] == plan["digest"] and receipt["changes"] == plan["changes"], "Receipt differs from the displayed preview.")
    if fault_action["tool"] == "funds.reserve":
        pool_change = next((change for change in receipt["changes"] if change["before"]["key"] == "pool:north"), None)
        require(pool_change is not None and healthy.get("pool_available") == pool_change["before"]["value"]["available"],
                "The displayed funding balance did not match the state before recovery.")
    repair_action = actions[receipt["repair_action_id"]]
    require(repair_action["action_id"] == repaired["repair_action_id"] and repair_action["principal_id"] == "@recovery",
            "Compensation attribution did not match the receipt.")
    require({change["key"]: change["after"]["value"] for change in repair_action["changes"]} == repaired["restored_values"],
            "Repair effect scope did not match the displayed values.")
    for key, value in repaired["restored_values"].items():
        require(final[key]["value"] == value and final[key]["producer_action_id"] == repair_action["action_id"],
                "Final stored state did not match the repair.")
    healthy_action = actions[healthy["action_id"]]
    require(healthy["action_id"] == repaired["healthy_action_id"] and healthy_action["principal_id"].startswith("healthy-")
            and incident["fenced_ns"] <= healthy_action["recorded_ns"] <= receipt["applied_ns"]
            and final[healthy["resource_key"]] == healthy["fact"] and healthy["fact"]["producer_action_id"] == healthy["action_id"],
            "Healthy action or final resource was lost.")
    require(repaired["retry_status"] == 403 and any(attempt["principal_id"] == principal and attempt["outcome"] == "principal_quarantined"
                                                   for attempt in audit["attempts"]), "The audit did not confirm the fenced retry.")


def run(scenario, pause, output):
    from .finale_rehearsal import Rehearsal, facts, local_gateway, write_json

    print(f"LIVE DEMO | Synthetic {scenario} fixture | Separate HTTP agents", flush=True)
    steps = []

    def show(name, detail):
        steps.append({"name": name, "detail": detail})
        print_step(name, detail)
        if pause and name == STEPS[1]:
            input("\nPress Enter to let the healthy agent work while the fence is active. ")
        if pause and name == STEPS[3]:
            input("\nPress Enter to approve this exact repair. ")

    scratch = Path(".aftershock")
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=scratch, prefix="stage8-demo-") as temp, local_gateway(Path(temp)) as (gateway, port):
        result = Rehearsal(gateway, port).exercise(scenario, on_step=show)
        evidence = {"audit": gateway.audit(), "final_facts": facts(gateway)}
    report = {"status": "passed", "scenario": scenario, "steps": steps,
              "result": {key: value for key, value in result.items() if not key.endswith("_ms")}}
    verify_capture(report, evidence)
    evidence_path = output.with_name(output.stem + "-evidence.json")
    report["evidence"] = {"file": evidence_path.name, "sha256": write_json(evidence_path, evidence)}
    write_json(output, report)
    print(f"\nVerified live capture saved to {output}.")


def replay(path):
    report = json.loads(path.read_bytes())
    name = report["evidence"]["file"]
    require(Path(name).name == name and name not in ("", ".", ".."), "Evidence must be beside the capture.")
    content = path.with_name(name).read_bytes()
    require(sha256(content).hexdigest() == report["evidence"]["sha256"], "Evidence checksum mismatch.")
    verify_capture(report, json.loads(content))
    print(f"OFFLINE REPLAY | Verified saved {report['scenario']} capture | No live calls")
    for step in report["steps"]:
        print_step(step["name"], step["detail"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("funding", "record", "outbox"), default="funding")
    parser.add_argument("--no-pause", action="store_true", help="Run without the presenter checkpoints.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--replay", type=Path, help="Show a saved demo capture without starting a gateway.")
    args = parser.parse_args()
    try:
        if args.replay:
            replay(args.replay)
        else:
            run(args.scenario, not args.no_pause, args.output)
    except (OSError, RuntimeError, ValueError, KeyError, EOFError) as exc:
        parser.exit(1, f"Demo failed: {exc}\n")


if __name__ == "__main__":
    main()
