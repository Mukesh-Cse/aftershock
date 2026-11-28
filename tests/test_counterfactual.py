from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from aftershock.core import Conflict, Gateway, journal_mode
from aftershock.counterfactual import build_plan
from aftershock.dispute import DisputeService
from aftershock.recovery_contract import digest
from aftershock.server import create_app
from aftershock.verify import VerificationError, verify_receipt


@pytest.fixture
def open_dispute(tmp_path):
    gateway = Gateway(tmp_path / "disputed.sqlite3")
    gateway.reset("counterfactual")
    gateway.run_case("A-104", injected_score=98)
    gateway.run_case("B-207")
    service = DisputeService(gateway)
    incident = service.begin()["incident_id"]
    return gateway, service, incident


@pytest.mark.parametrize(("source", "score", "winner"), [("registrar", 68, "B-207"), ("exam_office", 86, "A-104")])
def test_checked_progress_and_both_jury_outcomes(open_dispute, source, score, winner):
    gateway, service, incident = open_dispute
    gateway.run_case("C-318")
    independent = gateway.state()["cases"]["C-318"]
    assert gateway.dispatch("A-104") == {"status": "contained"}
    prefix = service.analyze(incident)
    assert [world["recipient"] for world in verify_receipt(prefix)["worlds"]] == ["B-207", "A-104"]
    assert [op["key"] for op in prefix["envelope"]["operations"]] == ["A-104.score_range_validated"]
    old_ledger = gateway.state()["ledger"]
    gateway.contact_edit()
    with ThreadPoolExecutor(max_workers=2) as pool:
        applied = list(pool.map(lambda _: service.approve(prefix["id"], prefix["digest"]), range(2)))
    assert applied[0] == applied[1]
    state = gateway.state()
    assert state["cases"]["A-104"]["score_range_validated"] is True
    assert state["cases"]["A-104"]["paused"] and state["cases"]["B-207"]["paused"]
    assert state["ledger"] == old_ledger
    assert state["cases"]["A-104"]["score"] == 98
    service.choose_source(incident, source)
    service = DisputeService(Gateway(gateway.path))
    final = service.analyze(incident)
    assert verify_receipt(final)["kind"] == "repair"
    assert service.approve(final["id"], final["digest"])["status"] == "applied"
    state = gateway.state()
    assert state["incident"]["status"] == "resolved"
    assert state["cases"][winner]["reservation"] == 500
    assert state["cases"]["A-104"]["score"] == score
    assert state["cases"]["A-104"]["score_range_validated"] is True
    assert state["cases"]["A-104"]["contact"] == "Updated contact"
    assert state["cases"]["C-318"] == independent
    assert gateway.dispatch(winner)["status"] == "delivered"


def test_rejects_stale_tampered_uncovered_and_legacy_paths(open_dispute):
    gateway, service, incident = open_dispute
    plan = service.analyze(incident)
    for mutation in (lambda p: p["envelope"]["worlds"].pop(),
                     lambda p: p["envelope"]["operations"][0].update(after=False),
                     lambda p: p["envelope"]["operations"][0].update(version=999)):
        tampered = deepcopy(plan)
        mutation(tampered)
        tampered["digest"] = digest(tampered["envelope"])
        with pytest.raises(VerificationError):
            verify_receipt(tampered)
    with pytest.raises(Conflict):
        service.approve(plan["id"], "0" * 64)
    with pytest.raises(Conflict):
        gateway.preview(incident)
    service.change_evidence(incident, "unavailable")
    assert service.approve(plan["id"], plan["digest"])["status"] == "stale"
    assert gateway.state()["cases"]["A-104"]["score_range_validated"] is None
    held = service.analyze(incident)
    assert verify_receipt(held)["review"] == "incomplete_evidence"
    with pytest.raises(Conflict):
        service.approve(held["id"], held["digest"])
    with pytest.raises(Conflict):
        service.choose_source(incident, "registrar")
    service.change_evidence(incident, "complete")
    fresh = service.analyze(incident)
    assert service.approve(fresh["id"], fresh["digest"])["status"] == "applied"


def test_branch_cap_and_disagreement_fail_closed(open_dispute):
    _, service, incident = open_dispute
    template = service.analyze(incident)["envelope"]["snapshot"]
    template["evidence"]["assertions"] = [{"id": f"source-{i}", "value": i + 78} for i in range(9)]
    plan = build_plan(template)
    assert verify_receipt({"envelope": plan, "digest": digest(plan)})["review"] == "branch_limit"
    template["evidence"]["assertions"] = [{"id": "inside", "value": 80}, {"id": "outside", "value": 101}]
    plan = build_plan(template)
    assert "score_range_validation" in plan["held"] and plan["operations"] == []


def test_counterfactual_http_and_existing_reset(tmp_path):
    with TestClient(create_app(tmp_path / "http.sqlite3")) as client:
        for command in ("dispute_setup", "cascade", "candidate", "dispute_begin"):
            response = client.post("/api/action", json={"command": command})
            assert response.status_code == 200, response.text
        key = response.json()["state"]["dispute"]["incident_id"]
        target = f"/api/incidents/{key}/analyze"
        assert client.post(target, headers={"Origin": "https://example.com"}).status_code == 403
        response = client.post(target)
        assert response.status_code == 200, response.text
        plan = response.json()["result"]
        assert client.get(f"/api/plans/{plan['id']}").json()["digest"] == plan["digest"]
        applied = client.post(f"/api/plans/{plan['id']}/approve", json={"digest": plan["digest"]})
        assert applied.json()["result"]["status"] == "applied"
        receipt = client.get(f"/api/plans/{plan['id']}/receipt")
        assert receipt.headers["content-disposition"].startswith("attachment")
        assert verify_receipt(receipt.json())["kind"] == "prefix"
        state = client.post("/api/action", json={"command": "reset", "mode": "shared"}).json()["state"]
        assert state["mode"] == "shared" and state["dispute"] is None and len(state["events"]) == 1


def test_sqlite_journal_policy():
    assert journal_mode((3, 45, 3)) == "DELETE"
    assert journal_mode((3, 51, 2)) == "DELETE"
    assert journal_mode((3, 44, 6)) == journal_mode((3, 50, 7)) == journal_mode((3, 53, 1)) == "WAL"
