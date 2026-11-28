from copy import deepcopy

import pytest

from aftershock.external_gateway import ExternalGateway
from aftershock.finale_demo import verify_capture
from aftershock.finale_rehearsal import Rehearsal, facts


def test_offline_capture_checks_the_displayed_values_against_committed_evidence(tmp_path, monkeypatch):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    rehearsal = Rehearsal(gateway, None)

    def local_call(principal, tool, **arguments):
        rehearsal.sequence += 1
        status, reply, _ = gateway.call(f"Bearer {rehearsal.tokens[principal]}", tool, f"fixture-{rehearsal.sequence}",
                                       {"task_id": "fixture", "arguments": arguments})
        return status, reply

    monkeypatch.setattr(rehearsal, "call", local_call)
    report = {"status": "passed", "scenario": "funding", "steps": []}
    rehearsal.exercise("funding", lambda name, detail: report["steps"].append({"name": name, "detail": detail}))
    evidence = {"audit": gateway.audit(), "final_facts": facts(gateway)}
    verify_capture(report, evidence)

    wrong_reservation = deepcopy(report)
    wrong_reservation["steps"][0]["detail"]["result"]["reservation"]["value"]["amount"] = 999
    with pytest.raises(RuntimeError, match="displayed fault"):
        verify_capture(wrong_reservation, evidence)

    wrong_balance = deepcopy(report)
    wrong_balance["steps"][2]["detail"]["pool_available"] = 1000
    with pytest.raises(RuntimeError, match="displayed funding balance"):
        verify_capture(wrong_balance, evidence)
