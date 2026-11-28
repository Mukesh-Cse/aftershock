"""Run committed local judge fixtures or grade a separate agent-run database."""

import argparse
import http.client
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from typing import Annotated, Literal
from urllib.parse import quote

from pydantic import Field, model_validator

from .external_gateway import ExternalGateway, ROLES, encode
from .external_monitor import verify_pool
from .external_tools import IDENTIFIER, Input, ToolError
from .finale_rehearsal import facts, local_gateway, write_json


Identifier = Annotated[str, Field(pattern=IDENTIFIER)]
Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$")]
Limit = Annotated[int, Field(ge=0, le=1000)]


class ActionRef(Input):
    principal: Identifier
    key: Key

    def identity(self):
        return self.principal, self.key


class Agent(Input):
    principal: Identifier
    role: str
    grants: dict[Identifier, Limit] = Field(default_factory=dict)


class ResultBinding(ActionRef):
    path: list[Identifier] = Field(min_length=1, max_length=8)


class AgentCall(ActionRef):
    kind: Literal["call"]
    at: float = Field(ge=0, le=3600, allow_inf_nan=False)
    tool: Identifier
    task_id: Identifier
    arguments: dict
    bindings: dict[Identifier, ResultBinding] = Field(default_factory=dict)
    status: int = Field(default=200, ge=200, le=499)


class Repair(Input):
    kind: Literal["repair"]
    at: float = Field(ge=0, le=3600, allow_inf_nan=False)
    actions: list[ActionRef] = Field(min_length=1, max_length=100)


class Workload(Input):
    version: Literal[1]
    duration: float = Field(ge=0, le=3600, allow_inf_nan=False)
    agents: list[Agent] = Field(min_length=1, max_length=100)
    steps: list[Annotated[AgentCall | Repair, Field(discriminator="kind")]] = Field(min_length=1, max_length=4096)

    @model_validator(mode="after")
    def check_schedule(self):
        names = {agent.principal for agent in self.agents}
        if len(names) != len(self.agents) or any(agent.role not in ROLES for agent in self.agents):
            raise ValueError("Agent names must be unique and use supported roles.")
        due = [step.at for step in self.steps]
        if due != sorted(due) or due[-1] > self.duration:
            raise ValueError("Step times must be ordered and inside the workload window.")
        if any(isinstance(step, AgentCall) and step.principal not in names for step in self.steps):
            raise ValueError("Every scheduled caller needs a declared principal.")
        for step in self.steps:
            if isinstance(step, Repair):
                selected = {item.identity() for item in step.actions}
                callers = {principal for principal, key in selected}
                if len(selected) != len(step.actions) or len(callers) != 1 or not callers <= names:
                    raise ValueError("A repair must name distinct actions from one declared principal.")
        return self


class HealthyIntent(ActionRef):
    tool: Identifier
    task_id: Identifier
    arguments: dict
    outcome: Literal["committed", "preserved"]


class ActiveReservation(Input):
    principal: Identifier
    task_id: Identifier
    pool_id: Literal["north"]
    amount: Limit


class QueuedMessage(Input):
    principal: Identifier
    task_id: Identifier
    record_id: Identifier
    template: Literal["status_notice"]


class StateOracle(Input):
    contacts: dict[Identifier, str]
    north_available: Limit
    active_reservations: list[ActiveReservation]
    queued_messages: list[QueuedMessage]


class Oracle(Input):
    version: Literal[1]
    state: StateOracle
    healthy_principals: list[Identifier] = Field(min_length=1)
    healthy: list[HealthyIntent] = Field(min_length=1)
    repairs: list[list[ActionRef]]
    quarantined: list[Identifier]

    @model_validator(mode="after")
    def check_oracle(self):
        callers = set(self.healthy_principals)
        if len({item.identity() for item in self.healthy}) != len(self.healthy):
            raise ValueError("Duplicate healthy intent in oracle.")
        if callers != {item.principal for item in self.healthy} or callers.intersection(self.quarantined):
            raise ValueError("Healthy principals must each have an expected intent and remain outside quarantine.")
        selected = [item.identity() for group in self.repairs for item in group]
        if any(not group for group in self.repairs) or len(selected) != len(set(selected)):
            raise ValueError("Each expected repair needs distinct source actions.")
        return self


def committed_file(model, path, digest):
    with path.open("rb") as source:
        content = source.read(2_000_001)
    if len(content) > 2_000_000 or sha256(content).hexdigest() != digest.lower():
        raise ValueError(f"Size or SHA-256 commitment mismatch for {path.name}.")
    return model.model_validate_json(content)


def references(gateway):
    with gateway.transaction(write=False) as db:
        rows = db.execute("SELECT principal_id, request_key, action_id FROM accepted_intents WHERE principal_id <> '@recovery'")
        return {(row["principal_id"], row["request_key"]): row["action_id"] for row in rows}


def effective_state(current):
    values = {key: fact["value"] for key, fact in current.items()}
    state = {"contacts": {}, "north_available": values["pool:north"]["available"],
             "active_reservations": [], "queued_messages": []}
    for key, value in values.items():
        if key.startswith("record:"):
            state["contacts"][value["record_id"]] = value["contact"]
        elif key.startswith("reservation:") and value["status"] == "active":
            state["active_reservations"].append({field: value[field] for field in ActiveReservation.model_fields})
        elif key.startswith("message:") and value["status"] == "queued":
            state["queued_messages"].append({field: value[field] for field in QueuedMessage.model_fields})
    for kind in ("active_reservations", "queued_messages"):
        state[kind].sort(key=encode)
    return state


def grade(gateway, oracle):
    audit, current, refs = gateway.audit(), facts(gateway), references(gateway)
    actions = {action["action_id"]: action for action in audit["actions"]}
    expected = oracle.state.model_dump()
    for field in ("active_reservations", "queued_messages"):
        expected[field].sort(key=encode)
    actual = effective_state(current)
    errors = []
    try:
        verify_pool({key: fact["value"] for key, fact in current.items()})
    except ToolError:
        errors.append("The final funding pool fails conservation or shape checks.")
    if actual != expected:
        errors.append("Effective final state differs from the judge oracle.")
    if any(attempt["outcome"] == "pending" for attempt in audit["attempts"]):
        errors.append("The gateway snapshot contains pending requests.")
    if sorted(row["principal_id"] for row in audit["principals"] if not row["active"]) != sorted(oracle.quarantined):
        errors.append("Quarantined principal set differs from the oracle.")

    healthy = []
    for intent in oracle.healthy:
        identity = intent.identity()
        action_id = refs.get(identity)
        row = actions.get(action_id)
        normalized = {"tool": intent.tool, "task_id": intent.task_id, "arguments": intent.arguments}
        if not row or encode(row["intent"]) != encode(normalized):
            errors.append(f"Missing or incorrect healthy intent: {identity}.")
            continue
        if intent.outcome == "preserved":
            personal = [change for change in row["changes"] if change["key"] != "pool:north"]
            if not personal or any(current.get(change["key"]) != {k: v for k, v in change["after"].items() if k != "key"}
                                   for change in personal):
                errors.append(f"Healthy version or producer changed: {identity}.")
                continue
        healthy.append({"principal": intent.principal, "key": intent.key, "action_id": action_id, "outcome": intent.outcome})
    if {identity for identity in refs if identity[0] in oracle.healthy_principals} != {item.identity() for item in oracle.healthy}:
        errors.append("The healthy principal action inventory differs from the oracle.")

    actual_repairs = sorted(tuple(sorted(row["selected_action_ids"])) for row in audit["recoveries"])
    expected_repairs = sorted(tuple(sorted(refs.get(item.identity(), "") for item in group)) for group in oracle.repairs)
    if actual_repairs != expected_repairs:
        errors.append("Selected repair actions differ from the oracle.")

    incidents = {row["incident_id"]: row for row in audit["incidents"]}
    windows = []
    for receipt in audit["recoveries"]:
        first_fault = min(actions[action]["recorded_ns"] for action in receipt["selected_action_ids"])
        fenced = incidents[receipt["incident_id"]]["fenced_ns"]
        windows.append({"incident_id": receipt["incident_id"], "first_selected_commit_ns": first_fault,
                        "fenced_ns": fenced, "repaired_ns": receipt["applied_ns"]})
    return {"status": "failed" if errors else "passed", "errors": errors, "expected_state": expected, "actual_state": actual,
            "healthy_verified": healthy, "repair_receipts": audit["recoveries"], "incidents": audit["incidents"],
            "repair_windows": windows}


def run(gateway, port, workload, timeline):
    tokens = {agent.principal: gateway.provision(agent.principal, agent.role) for agent in workload.agents}
    for agent in workload.agents:
        for task, units in agent.grants.items():
            gateway.grant_budget(agent.principal, task, units)
    start = perf_counter()
    results = {}
    for step in workload.steps:
        sleep(max(0, start + step.at - perf_counter()))
        began = perf_counter()
        if isinstance(step, AgentCall):
            arguments = dict(step.arguments)
            for name, binding in step.bindings.items():
                if name in arguments:
                    raise ValueError(f"Duplicate argument in call {step.key}: {name}.")
                value = results[binding.identity()]
                for part in binding.path:
                    if not isinstance(value, dict) or part not in value:
                        raise ValueError(f"Unknown result field in call {step.key}: {part}.")
                    value = value[part]
                if type(value) not in (str, int, bool):
                    raise ValueError(f"Bound result must be scalar in call {step.key}: {name}.")
                arguments[name] = value
            body = encode({"task_id": step.task_id, "arguments": arguments})
            headers = {"Authorization": f"Bearer {tokens[step.principal]}", "Idempotency-Key": step.key,
                       "Content-Type": "application/json"}
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=12)) as client:
                client.request("POST", f"/v1/tools/{quote(step.tool, safe='')}", body, headers)
                response = client.getresponse()
                payload = json.loads(response.read())
            detail = {"principal": step.principal, "key": step.key, "status": response.status,
                      "attempt_id": response.getheader("X-Aftershock-Attempt"), "response": payload}
            if response.status == 200:
                results[step.identity()] = payload["result"]
        else:
            refs = references(gateway)
            selected = [refs[item.identity()] for item in step.actions]
            incident = gateway.contain_action(selected[0])["incident_id"]
            plan = gateway.recovery_plan(incident, selected)
            detail = {"incident_id": incident, "selected": selected, "blockers": plan["blockers"]}
            if not plan["blockers"]:
                detail["receipt"] = gateway.apply_recovery(incident, selected, plan["digest"])["digest"]
        timeline.append({"kind": step.kind, "scheduled_seconds": step.at, "started_seconds": round(began - start, 6),
                         "latency_ms": round((perf_counter() - began) * 1000, 3), **detail})
        if isinstance(step, AgentCall) and response.status != step.status:
            raise ValueError(f"Unexpected HTTP status for scheduled request {step.key}: {response.status}.")
        if isinstance(step, Repair) and plan["blockers"]:
            raise ValueError("The recovery preview has unresolved effects.")
    sleep(max(0, start + workload.duration - perf_counter()))
    return round(perf_counter() - start, 6)


def snapshot(path, destination):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(destination)) as target:
            source.backup(target)
    return ExternalGateway(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    rehearse = commands.add_parser("rehearse")
    rehearse.add_argument("--workload", type=Path, required=True)
    rehearse.add_argument("--workload-sha256", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--db", type=Path, required=True)
    for command in (rehearse, verify):
        command.add_argument("--oracle", type=Path, required=True)
        command.add_argument("--oracle-sha256", required=True)
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inputs = [args.oracle, args.workload if args.mode == "rehearse" else args.db]
    if args.output.resolve() in {path.resolve() for path in inputs}:
        parser.error("Choose a report path distinct from the inputs.")
    report = {"mode": args.mode, "oracle_sha256": args.oracle_sha256.lower(), "timeline": []}
    if args.mode == "rehearse":
        report["workload_sha256"] = args.workload_sha256.lower()
    try:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        if args.mode == "rehearse":
            workload = committed_file(Workload, args.workload, args.workload_sha256)
        with TemporaryDirectory(dir=args.output.parent, prefix="judge-") as scratch:
            folder = Path(scratch)
            if args.mode == "rehearse":
                with local_gateway(folder) as (gateway, port):
                    report["elapsed_seconds"] = run(gateway, port, workload, report["timeline"])
            else:
                gateway = snapshot(args.db, folder / "snapshot.sqlite3")
            # The workload never receives the oracle or uses it to choose repairs.
            oracle = committed_file(Oracle, args.oracle, args.oracle_sha256)
            report.update(grade(gateway, oracle))
    except (KeyError, OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        report.update(status="failed", errors=[str(error)])
    write_json(args.output, report)
    print(f"{report['status']}: {args.output}")
    if report["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
