import pytest
from fastapi.testclient import TestClient

from aftershock.external_gateway import ExternalGateway, create_external_app


def invoke(gateway, token, tool, key, task="award", **arguments):
    status, result, _ = gateway.call(f"Bearer {token}", tool, key, {"task_id": task, "arguments": arguments})
    assert status == 200, result
    return result


def approved(gateway, action, *more):
    actions = [action, *more]
    incident = gateway.contain_action(action)["incident_id"]
    return gateway.recovery_plan(incident, actions)


def apply(gateway, plan):
    return gateway.apply_recovery(plan["incident_id"], plan["selected_action_ids"], plan["digest"])


def test_http_agent_funding_compensation_preserves_healthy_and_valid_suspect_work(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    suspect = gateway.provision("suspect", "funding")
    healthy = gateway.provision("healthy", "funding")
    gateway.grant_budget("suspect", "award", 500)
    with TestClient(create_external_app(gateway.path)) as client:
        def reserve(token, key, amount, version):
            return client.post("/v1/tools/funds.reserve", headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key},
                               json={"task_id": "award", "arguments": {"pool_id": "north", "amount": amount, "expected_version": version}})

        prior = reserve(suspect, "valid", 100, 0).json()
        damage = reserve(suspect, "incorrect", 250, 1).json()
        trigger = reserve(suspect, "over-budget", 200, 2)
        assert trigger.status_code == 403
        incident = trigger.json()["incident_id"]
        before_apply = reserve(healthy, "healthy-before", 300, 2).json()
        with pytest.raises(ValueError, match="another principal"):
            gateway.recovery_plan(incident, [damage["action_id"], before_apply["action_id"]])
        plan = gateway.recovery_plan(incident, [damage["action_id"]])
        during = reserve(healthy, "healthy-during", 70, 3).json()
        with pytest.raises(ValueError, match="stale"):
            apply(gateway, plan)
        assert gateway.audit()["recoveries"] == []
        plan = gateway.recovery_plan(incident, [damage["action_id"]])
        receipt = apply(gateway, plan)
        assert apply(ExternalGateway(gateway.path), plan) == receipt
        assert reserve(suspect, "still-fenced", 10, 5).status_code == 403
        after = reserve(healthy, "healthy-after", 50, 5)
        assert after.status_code == 200 and after.json()["result"]["pool"]["value"]["available"] == 480
    audit = gateway.audit()
    repair = next(action for action in audit["actions"] if action["action_id"] == receipt["repair_action_id"])
    assert repair["principal_id"] == "@recovery"
    assert {change["key"] for change in repair["changes"]} == {"pool:north", damage["result"]["reservation"]["key"]}
    with gateway.transaction(write=False) as db:
        for unchanged in (prior, before_apply, during, after.json()):
            reservation = unchanged["result"]["reservation"]
            row = db.execute("SELECT producer_action_id,version FROM resource_facts WHERE resource_key=?", (reservation["key"],)).fetchone()
            assert tuple(row) == (unchanged["action_id"], reservation["version"])


def test_contact_recovery_retains_later_explicit_noop_and_restores_other_record(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    suspect = gateway.provision("suspect", "records")
    healthy = gateway.provision("healthy", "records")
    bad_a = invoke(gateway, suspect, "record.update_contact", "bad-a", record_id="A-104", expected_version=0, contact="shared@example.invalid")
    bad_b = invoke(gateway, suspect, "record.update_contact", "bad-b", record_id="B-207", expected_version=0, contact="bad@example.invalid")
    legitimate = invoke(gateway, healthy, "record.update_contact", "valid", record_id="A-104", expected_version=1, contact="shared@example.invalid")
    plan = approved(gateway, bad_a["action_id"], bad_b["action_id"])
    assert plan["blockers"] == [] and plan["retained_actions"] == {legitimate["action_id"]: "preserved_explicit_intent"}
    assert [change["before"]["key"] for change in plan["changes"]] == ["record:B-207"]
    apply(gateway, plan)
    a = invoke(gateway, healthy, "record.read", "audit-a", record_id="A-104")["result"]
    b = invoke(gateway, healthy, "record.read", "audit-b", record_id="B-207")["result"]
    assert a["value"]["contact"] == "shared@example.invalid" and a["version"] == 1
    assert b["value"]["contact"] == "applicant-b@example.invalid" and b["version"] == 2


def test_contact_recovery_blocks_live_dependent_message_then_restores_after_cancel(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    suspect = gateway.provision("suspect", "records")
    sender = gateway.provision("sender", "outbox")
    bad = invoke(gateway, suspect, "record.update_contact", "bad", record_id="A-104", expected_version=0, contact="bad@example.invalid")
    message = invoke(gateway, sender, "outbox.queue", "queue", record_id="A-104", expected_version=1, template="status_notice")
    plan = approved(gateway, bad["action_id"])
    assert plan["blockers"] == [{"key": "record:A-104", "action_id": message["action_id"], "reason": "dependent_message_requires_review"}]
    with pytest.raises(ValueError, match="unresolved"):
        apply(gateway, plan)
    assert gateway.audit()["recoveries"] == []
    invoke(gateway, sender, "outbox.cancel", "review-cancel", message_id=message["result"]["value"]["message_id"], expected_version=1)
    refreshed = gateway.recovery_plan(plan["incident_id"], [bad["action_id"]])
    assert refreshed["blockers"] == []
    apply(gateway, refreshed)


def test_outbox_rollback_cancels_selected_queue_and_reverses_selected_cancel(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    suspect = gateway.provision("suspect", "outbox")
    healthy = gateway.provision("healthy", "outbox")
    queued = invoke(gateway, suspect, "outbox.queue", "valid-queue", record_id="A-104", expected_version=0, template="status_notice")
    wrongly_cancelled = invoke(gateway, suspect, "outbox.cancel", "bad-cancel", message_id=queued["result"]["value"]["message_id"], expected_version=1)
    wrong_queue = invoke(gateway, suspect, "outbox.queue", "bad-queue", record_id="B-207", expected_version=0, template="status_notice")
    unaffected = invoke(gateway, healthy, "outbox.queue", "healthy", record_id="B-207", expected_version=0, template="status_notice")
    plan = approved(gateway, wrongly_cancelled["action_id"], wrong_queue["action_id"])
    receipt = apply(gateway, plan)
    assert {change["before"]["key"]: change["value"]["status"] for change in receipt["changes"]} == {
        queued["result"]["key"]: "queued", wrong_queue["result"]["key"]: "cancelled"}
    with gateway.transaction(write=False) as db:
        assert db.execute("SELECT producer_action_id FROM resource_facts WHERE resource_key=?",
                          (unaffected["result"]["key"],)).fetchone()[0] == unaffected["action_id"]


def test_reversing_a_release_does_not_displace_healthy_funding(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    suspect = gateway.provision("suspect", "funding")
    healthy = gateway.provision("healthy", "funding")
    initial = invoke(gateway, suspect, "funds.reserve", "reserve", pool_id="north", amount=700, expected_version=0)
    release = invoke(gateway, suspect, "funds.release", "bad-release", reservation_id=initial["result"]["reservation"]["value"]["reservation_id"],
                     expected_version=1, expected_pool_version=1)
    other = invoke(gateway, healthy, "funds.reserve", "healthy", pool_id="north", amount=400, expected_version=2)
    plan = approved(gateway, release["action_id"])
    assert plan["blockers"] == [{"key": "pool:north", "reason": "funding_compensation_infeasible"}]
    with pytest.raises(ValueError, match="unresolved"):
        apply(gateway, plan)
    assert gateway.audit()["actions"][-1]["action_id"] == other["action_id"]
    invoke(gateway, healthy, "funds.release", "voluntary-release", reservation_id=other["result"]["reservation"]["value"]["reservation_id"],
           expected_version=1, expected_pool_version=3)
    refreshed = gateway.recovery_plan(plan["incident_id"], [release["action_id"]])
    receipt = apply(gateway, refreshed)
    assert receipt["changes"][-1]["value"]["available"] == 300


def test_recovery_index_backfills_existing_effects_and_tracks_new_compensations(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    funding = gateway.provision("funding", "funding")
    reservation = invoke(gateway, funding, "funds.reserve", "prior", pool_id="north", amount=175, expected_version=0)
    reservation_key = reservation["result"]["reservation"]["key"]
    original = approved(gateway, reservation["action_id"])
    with gateway.transaction() as db:
        db.execute("DROP TRIGGER record_write_edges")
        db.execute("DROP TABLE write_edges")
        db.execute("DROP INDEX read_edges_resource")

    reopened = ExternalGateway(gateway.path)
    with reopened.transaction(write=False) as db:
        assert {tuple(row) for row in db.execute("SELECT resource_key, action_id FROM write_edges")} == {
            ("pool:north", reservation["action_id"]), (reservation_key, reservation["action_id"])}
    assert reopened.recovery_plan(original["incident_id"], original["selected_action_ids"]) == original
    receipt = apply(reopened, original)
    reopened = ExternalGateway(gateway.path)
    with reopened.transaction(write=False) as db:
        assert {row[0] for row in db.execute("SELECT resource_key FROM write_edges WHERE action_id=?", (receipt["repair_action_id"],))} == {
            "pool:north", reservation_key}
    assert apply(reopened, original) == receipt


def test_missing_index_entry_blocks_incomplete_history(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    suspect = gateway.provision("suspect", "outbox")
    message = invoke(gateway, suspect, "outbox.queue", "wrong-message", record_id="A-104", expected_version=0, template="status_notice")
    action_id = message["action_id"]
    incident = gateway.contain_action(action_id)["incident_id"]
    with gateway.transaction() as db:
        db.execute("DELETE FROM write_edges WHERE action_id=?", (action_id,))
    plan = gateway.recovery_plan(incident, [action_id])
    assert plan["blockers"] == [{"key": message["result"]["key"], "reason": "effect_chain_mismatch"}]
    with pytest.raises(ValueError, match="unresolved"):
        apply(gateway, plan)


def test_funding_recovery_respects_grant_after_other_valid_reservation(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    funding = gateway.provision("allocator", "funding")
    gateway.grant_budget("allocator", "award", 100)
    original = invoke(gateway, funding, "funds.reserve", "original", pool_id="north", amount=100, expected_version=0)
    release = invoke(gateway, funding, "funds.release", "incorrect-release", expected_version=1, expected_pool_version=1,
                     reservation_id=original["result"]["reservation"]["value"]["reservation_id"])
    later = invoke(gateway, funding, "funds.reserve", "valid-later", pool_id="north", amount=100, expected_version=2)
    plan = approved(gateway, release["action_id"])
    assert [blocker["reason"] for blocker in plan["blockers"]] == ["funding_grant_conflict"]
    with pytest.raises(ValueError, match="unresolved"):
        apply(gateway, plan)
    assert gateway.audit()["actions"][-1]["action_id"] == later["action_id"]


def test_cancel_recovery_cannot_requeue_message_with_repaired_contact_dependency(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    records = gateway.provision("records", "records")
    sender = gateway.provision("sender", "outbox")
    wrong_contact = invoke(gateway, records, "record.update_contact", "wrong", record_id="A-104", expected_version=0,
                           contact="wrong@example.invalid")
    message = invoke(gateway, sender, "outbox.queue", "queued", record_id="A-104", expected_version=1, template="status_notice")
    cancel = invoke(gateway, sender, "outbox.cancel", "cancelled", expected_version=1, message_id=message["result"]["value"]["message_id"])
    previous = approved(gateway, cancel["action_id"])
    assert previous["blockers"] == []
    apply(gateway, approved(gateway, wrong_contact["action_id"]))
    with pytest.raises(ValueError, match="stale"):
        apply(gateway, previous)
    plan = gateway.recovery_plan(previous["incident_id"], [cancel["action_id"]])
    assert plan["blockers"] == [{"key": message["result"]["key"], "action_id": message["action_id"],
                                  "reason": "message_contact_dependency_changed"}]
    with pytest.raises(ValueError, match="unresolved"):
        apply(gateway, plan)
    assert len(gateway.audit()["recoveries"]) == 1
