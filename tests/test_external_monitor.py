from time import monotonic, sleep

from fastapi.testclient import TestClient

from aftershock.external_gateway import ExternalGateway, create_external_app


def auth(token):
    return f"Bearer {token}"


def reserve(amount, version, task="award"):
    return {"task_id": task, "arguments": {"pool_id": "north", "amount": amount, "expected_version": version}}


def test_budget_quarantine_fences_pending_write_while_healthy_pool_continues(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    suspect = auth(gateway.provision("suspect", "funding"))
    healthy = auth(gateway.provision("healthy", "funding"))
    gateway.grant_budget("suspect", "award", 300)
    assert gateway.call(healthy, "funds.reserve", "healthy-before", reserve(300, 0))[0] == 200
    earlier = gateway.call(suspect, "funds.reserve", "earlier-valid", reserve(100, 1))[1]["action_id"]
    pending = gateway.admit(suspect, "funds.reserve")
    rejected, result, attempt = gateway.call(suspect, "funds.reserve", "over-budget", reserve(250, 2))
    assert rejected == 403 and result["error"] == "task_budget_exceeded"
    incident = gateway.audit()["incidents"][0]
    assert incident["incident_id"] == result["incident_id"] and incident["trigger_attempt_id"] == attempt
    assert incident["principal_id"] == "suspect" and incident["resource_key"] is None
    assert incident["evidence"] == {"active_units": 100, "limit_units": 300, "requested_units": 250, "task_id": "award"}
    assert incident["processed_ns"] is None
    assert gateway.call(suspect, "funds.reserve", "pending", reserve(40, 2), admission=pending)[:2] == (403, {"error": "principal_quarantined"})
    assert gateway.call(suspect, "funds.reserve", "new", reserve(40, 2))[0] == 403
    live = gateway.call(healthy, "funds.reserve", "healthy-during", reserve(200, 2))
    assert live[0] == 200 and live[1]["result"]["pool"]["value"]["available"] == 400
    reopened = ExternalGateway(gateway.path)
    assert reopened.sweep() == 1 and reopened.sweep() == 0
    audit = reopened.audit()
    assert len(audit["incidents"]) == 1
    assert audit["incidents"][0]["job_evidence"]["candidate_prior_action_ids"] == [earlier]
    assert [record["principal_id"] for record in audit["actions"]] == ["healthy", "suspect", "healthy"]
    assert audit["principals"][1]["active"] == 0 and audit["principals"][1]["epoch"] == 1


def test_valid_unauthorized_write_fences_only_caller_and_stale_retry_is_ordinary(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    reviewer = auth(gateway.provision("reviewer", "records"))
    allocator = auth(gateway.provision("allocator", "funding"))
    gateway.grant_budget("allocator", "award", 100)
    assert gateway.call(allocator, "funds.reserve", "stale", reserve(500, 1))[1] == {"error": "stale_version"}
    assert gateway.call(reviewer, "funds.reserve", "invalid", {})[1] == {"error": "tool_permission_denied"}
    assert gateway.audit()["incidents"] == []
    code, body, _ = gateway.call(reviewer, "funds.reserve", "denied", reserve(20, 0))
    assert code == 403 and body["error"] == "tool_permission_denied" and body["incident_id"]
    assert gateway.call(reviewer, "record.read", "fenced", {"task_id": "award", "arguments": {"record_id": "A-104"}})[0] == 403
    assert gateway.call(allocator, "funds.reserve", "legitimate", reserve(80, 0))[0] == 200


def test_background_monitor_holds_inconsistent_pool_without_blaming_reporter(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    funds = auth(gateway.provision("finance", "funding"))
    records = auth(gateway.provision("records", "records"))
    with TestClient(create_external_app(gateway.path, monitor_interval=0.02)):
        with gateway.transaction() as db:
            db.execute("UPDATE resource_facts SET value_json='invalid synthetic fixture' WHERE resource_key='pool:north'")
        deadline = monotonic() + 3
        while not (incidents := gateway.audit()["incidents"]) and monotonic() < deadline:
            sleep(0.02)
        assert len(incidents) == 1
        incident = incidents[0]
        assert incident["principal_id"] is None and incident["trigger_attempt_id"] is None
        assert incident["resource_key"] == "pool:north" and incident["reason"] == "pool_invariant_violated"
        assert gateway.call(funds, "funds.reserve", "held", reserve(1, 0))[:2] == (409, {"error": "resource_held"})
        result = gateway.call(records, "record.update_contact", "continue", {"task_id": "review", "arguments": {
            "record_id": "A-104", "expected_version": 0, "contact": "review@example.invalid"}})
        assert result[0] == 200
        assert all(principal["active"] for principal in gateway.audit()["principals"])


def test_stage_three_audit_migrates_without_rewriting_prior_attempts(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    token = auth(gateway.provision("allocator", "funding"))
    status, prior, attempt_id = gateway.call(token, "funds.reserve", "original", reserve(70, 0))
    assert status == 200
    recorded = gateway.audit()["attempts"][0]["recorded_ns"]
    with gateway.transaction() as db:
        db.execute("ALTER TABLE tool_attempts DROP COLUMN admitted_ns")
    reopened = ExternalGateway(gateway.path)
    first = reopened.audit()["attempts"][0]
    assert first["recorded_ns"] == recorded and first["admitted_ns"] is None
    assert first["attempt_id"] == attempt_id and first["action_id"] == prior["action_id"]
    assert reopened.call(token, "funds.reserve", "original", reserve(70, 0))[:2] == (200, prior)
    assert len(reopened.audit()["actions"]) == 1


def test_restart_does_not_reseed_a_missing_pool(tmp_path):
    gateway = ExternalGateway(tmp_path / "gateway.sqlite3")
    with gateway.transaction() as db:
        db.execute("DELETE FROM resource_facts WHERE resource_key='pool:north'")
    reopened = ExternalGateway(gateway.path)
    assert reopened.sweep() == 1
    assert reopened.audit()["incidents"][0]["evidence"] == {"invariant": "pool_configuration"}
