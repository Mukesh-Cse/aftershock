from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from aftershock.core import Conflict, Gateway
from aftershock.server import create_app
from aftershock.workers import propose


@pytest.fixture
def gateway(tmp_path):
    return Gateway(tmp_path / "demo.sqlite3")


def test_cascade_repairs_and_preserves_latest_valid_work(gateway):
    gateway.run_case("A-104", injected_score=98)
    initial = gateway.state()
    assert initial["cases"]["A-104"]["message"] == "queued"
    incident_id = gateway.contain_demo()
    state = gateway.state()
    affected = state["incident"]["affected"]
    assert [event["kind"] for event in state["events"] if event["id"] in affected] == ["extract", "eligibility", "allocate", "message"]
    assert state["events"][-1]["kind"] == "late_write_rejected"
    before_preview = gateway.state()["cases"]
    plan = gateway.preview(incident_id)
    assert all(plan["checks"].values())
    assert gateway.state()["cases"] == before_preview
    gateway.contact_edit()
    gateway.run_case("B-207")
    independent = gateway.state()["cases"]["B-207"]
    with ThreadPoolExecutor(max_workers=2) as workers:
        receipt, duplicate = list(workers.map(gateway.apply, [plan["id"], plan["id"]]))
    assert duplicate == receipt
    final = gateway.state()
    assert final["cases"]["A-104"] == {
        "available": 1000, "contact": "Updated contact", "eligible": False, "message": "cancelled",
        "reservation": 0, "score": 68, "pool": "north", "verified": 68, "step": 4, "paused": False, "dispatch_reviewed": False,
    }
    assert final["cases"]["B-207"] == independent
    north_entries = [entry["delta"] for entry in final["ledger"] if entry["pool"] == "north"]
    assert north_entries == [500, -500]
    assert gateway.apply(plan["id"]) == receipt
    assert gateway.state() == final


def test_stale_rehearsal_preserves_correction_and_fresh_plan_skips_score(gateway):
    gateway.run_case("A-104", injected_score=98)
    incident_id = gateway.contain_demo()
    original = gateway.preview(incident_id)
    gateway.correct_score()
    corrected = gateway.state()["cases"]
    assert gateway.apply(original["id"]) == {"status": "stale", "changed": ["A-104.score"]}
    assert gateway.state()["cases"] == corrected
    fresh = gateway.preview(incident_id)
    assert not any(op["field"] == "score" for op in fresh["operations"])
    assert gateway.apply(fresh["id"])["status"] == "applied"


def test_reopen_mid_incident_and_recover_missing_award(gateway):
    gateway.run_case("B-207", injected_score=40)
    incident_id = gateway.detect("B-207")
    rehearsal = gateway.preview(incident_id)
    assert {op["field"]: op["after"] for op in rehearsal["operations"]} == {
        "score": 92, "eligible": True, "reservation": 500, "available": 500, "message": "queued",
    }
    reopened = Gateway(gateway.path)
    assert reopened.state()["cases"]["B-207"]["paused"] is True
    result = reopened.apply(rehearsal["id"])
    assert result["status"] == "applied"
    assert Gateway(gateway.path).apply(rehearsal["id"]) == result
    receipt = reopened.receipt()
    assert receipt["case_state"]["B-207"]["score"] == 92
    assert receipt["case_state"]["A-104"]["step"] == 0
    assert [entry["delta"] for entry in receipt["funding_ledger"]] == [500]
    with reopened.connection() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_repair_preserves_unchanged_downstream_outcomes(gateway):
    gateway.run_case("A-104", injected_score=69)
    incident_id = gateway.detect("A-104")
    state = gateway.state()
    assert len(state["incident"]["affected"]) == 4
    plan = gateway.preview(incident_id)
    assert [op["field"] for op in plan["operations"]] == ["score"]
    gateway.apply(plan["id"])
    assert gateway.state()["ledger"] == []


def test_shared_pool_repairs_missed_award_and_preserves_independent_case(gateway):
    gateway.reset("shared")
    gateway.run_case("A-104", injected_score=98)
    gateway.run_case("B-207", compact=True)
    funded = gateway.state()
    assert funded["cases"]["B-207"]["eligible"] and funded["cases"]["B-207"]["reservation"] == 0
    result = gateway.dispatch("A-104")
    assert result["status"] == "contained"
    state = gateway.state()
    assert state["incident"]["paused_cases"] == ["A-104", "B-207"]
    events = {event["id"]: event for event in state["events"]}
    assert {(events[i]["scope"], events[i]["kind"]) for i in state["incident"]["affected"] if events[i]["scope"] == "B-207"} == {
        ("B-207", "allocate"), ("B-207", "message"),
    }
    gateway.run_case("C-318")
    independent = gateway.state()["cases"]["C-318"]
    plan = gateway.preview(result["incident_id"])
    assert plan["repaired_cases"] == ["A-104", "B-207"]
    assert gateway.apply(plan["id"])["status"] == "applied"
    state = gateway.state()
    a, b, c = (state["cases"][key] for key in ("A-104", "B-207", "C-318"))
    assert (a["reservation"], a["message"], b["reservation"], b["message"], b["available"]) == (0, "cancelled", 500, "queued", 0)
    assert not a["paused"] and not b["paused"] and c == independent
    assert [entry["delta"] for entry in state["ledger"] if entry["pool"] == "north"] == [500, -500, 500]


def test_pre_dispatch_holds_missing_or_ambiguous_evidence_and_delivers_once(gateway):
    gateway.run_case("B-207", compact=True)
    for reason in ("missing", "ambiguous"):
        gateway.set_demo_evidence("B-207", reason)
        assert gateway.dispatch("B-207") == {"status": "held", "reason": reason}
        assert gateway.state()["cases"]["B-207"]["message"] == "queued"
    gateway.set_demo_evidence("B-207", "verified")
    assert gateway.dispatch("B-207") == gateway.dispatch("B-207") == {"status": "delivered"}
    assert sum(event["kind"] == "dispatch_delivered" for event in gateway.state()["events"]) == 1


def test_legacy_delivery_creates_idempotent_follow_up_and_keeps_delivery_history(gateway):
    gateway.run_case("A-104", injected_score=98)
    gateway.record_legacy_delivery()
    incident = gateway.detect("A-104")
    plan = gateway.preview(incident)
    assert gateway.apply(plan["id"])["incident_status"] == "follow_up"
    receipt = gateway.receipt()
    assert receipt["case_state"]["A-104"]["message"] == "delivered"
    assert receipt["case_state"]["A-104"]["reservation"] == 0
    assert receipt["follow_ups"][0]["status"] == "open"
    result = gateway.resolve_follow_up(incident, "A-104")
    assert gateway.resolve_follow_up(incident, "A-104") == result
    receipt = gateway.receipt()
    assert receipt["incident"]["status"] == "resolved"
    assert receipt["follow_ups"][0]["resolved_event"] == result["event_id"]


def test_evidence_change_invalidates_plan_and_fences_shared_pool(gateway):
    gateway.reset("shared")
    gateway.run_case("A-104", injected_score=98)
    gateway.run_case("B-207", through="eligibility")
    token = gateway.credential("allocate")
    pending = gateway.claim(token, "B-207", "allocate")
    incident = gateway.dispatch("A-104")["incident_id"]
    assert gateway.commit(token, pending, propose(pending)) is None
    plan = gateway.preview(incident)
    gateway.set_demo_evidence("A-104", "ambiguous")
    assert gateway.apply(plan["id"]) == {"status": "stale", "changed": ["A-104.verified_source"]}
    with pytest.raises(Conflict):
        gateway.preview(incident)
    gateway.set_demo_evidence("A-104", "verified")
    assert gateway.apply(gateway.preview(incident)["id"])["status"] == "applied"
    gateway.run_case("B-207")
    assert gateway.state()["cases"]["B-207"]["reservation"] == 500


def test_worker_on_separate_thread_is_fenced_and_other_case_progresses(gateway):
    gateway.run_case("A-104", injected_score=98)
    claimed = Event()
    proceed = Event()
    token = gateway.credential("message")

    def in_flight():
        task = gateway.claim(token, "A-104", "message", refresh=True)
        claimed.set()
        assert proceed.wait(5)
        return gateway.commit(token, task, propose(task), refresh=True)

    with ThreadPoolExecutor() as workers:
        future = workers.submit(in_flight)
        try:
            assert claimed.wait(5)
            gateway.detect("A-104")
            workers.submit(gateway.run_case, "B-207").result(timeout=5)
        finally:
            proceed.set()
        assert future.result(timeout=5) is None
    assert gateway.state()["cases"]["B-207"]["message"] == "queued"
    assert gateway.state()["cases"]["A-104"]["dispatch_reviewed"] is False
    independent_ticket = gateway.claim(token, "B-207", "message", refresh=True)
    assert gateway.commit(token, independent_ticket, propose(independent_ticket), refresh=True) is not None
    assert gateway.state()["cases"]["B-207"]["dispatch_reviewed"] is True


def test_reset_fences_preexisting_claims_and_denied_roles_leave_state_intact(gateway):
    token = gateway.credential("extract")
    stale = gateway.claim(token, "A-104", "extract")
    gateway.reset()
    before = gateway.state()["cases"]
    assert gateway.commit(token, stale, 98) is None
    with pytest.raises(Conflict):
        gateway.claim(token, "A-104", "allocate")
    assert gateway.state()["cases"] == before


def test_http_scenarios_and_receipt(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as client:
        def act(command, **kwargs):
            response = client.post("/api/action", json={"command": command, **kwargs})
            assert response.status_code == 200, response.text
            return response.json()

        assert client.get("/").status_code == 200
        assert client.get("/assets/app.js").status_code == 200
        assert client.get("/transcripts/A-104.png").content.startswith(b"\x89PNG")
        assert client.get("/api/receipt").status_code == 409
        assert client.post("/api/action", headers={"Origin": "https://example.com"}, json={"command": "reset"}).status_code == 403
        assert act("denied")["result"]["status"] == "denied"
        act("cascade")
        incident_id = act("contain")["state"]["incident"]["id"]
        plan = act("preview", incident_id=incident_id)["result"]
        assert act("apply", plan_id=plan["id"])["result"]["status"] == "applied"
        receipt = client.get("/api/receipt")
        assert receipt.status_code == 200
        assert receipt.json()["incident"]["status"] == "resolved"
        assert receipt.headers["content-disposition"].startswith("attachment")
