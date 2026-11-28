from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from aftershock.core import Conflict, Gateway
from aftershock.external_gateway import ExternalGateway, create_external_app


@pytest.fixture
def gateway_and_client(tmp_path):
    gateway = ExternalGateway(tmp_path / "external.sqlite3")
    with TestClient(create_external_app(gateway.path)) as client:
        yield gateway, client


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def call(client, token, tool, key, arguments, task="task-1"):
    return client.post(f"/v1/tools/{tool}", headers={**bearer(token), "Idempotency-Key": key},
                       json={"task_id": task, "arguments": arguments})


def test_external_identity_versioned_read_write_and_replays(gateway_and_client):
    gateway, client = gateway_and_client
    token = gateway.provision("reviewer", "records")
    catalog = client.get("/v1/tools", headers=bearer(token)).json()
    assert catalog["principal"] == "reviewer"
    assert {tool["name"] for tool in catalog["tools"]} == {"record.read", "record.update_contact"}
    before = call(client, token, "record.read", "read", {"record_id": "A-104"}).json()
    args = {"record_id": "A-104", "expected_version": before["result"]["version"], "contact": "review@example.invalid"}
    applied = call(client, token, "record.update_contact", "update", args)
    assert applied.status_code == 200
    assert applied.json()["principal"] == "reviewer"
    assert applied.json()["result"]["version"] == 1
    replay = call(client, token, "record.update_contact", "update", args)
    assert replay.json() == applied.json()
    assert replay.headers["X-Aftershock-Attempt"] != applied.headers["X-Aftershock-Attempt"]
    changed = {**args, "contact": "other@example.invalid"}
    assert call(client, token, "record.update_contact", "update", changed).json() == {"error": "idempotency_conflict"}
    assert call(client, token, "record.update_contact", "stale", changed).json() == {"error": "stale_version"}
    after = call(client, token, "record.read", "after", {"record_id": "A-104"}).json()
    audit = gateway.audit()
    assert after["result"]["producer_action_id"] == applied.json()["action_id"]
    assert audit["actions"][1]["changes"][0]["before"] == before["result"]
    assert audit["actions"][2]["reads"] == [after["result"]]
    assert [attempt["outcome"] for attempt in audit["attempts"]] == ["accepted", "accepted", "replayed", "idempotency_conflict", "stale_version", "accepted"]
    assert token not in str(audit)


def test_untrusted_actor_and_bad_requests_do_not_create_effects(gateway_and_client):
    gateway, client = gateway_and_client
    token = gateway.provision("reviewer", "records")
    path = "/v1/tools/record.update_contact"
    assert client.post(path, json={}).status_code == 401
    assert call(client, token, "funds.reserve", "deny", {}).json() == {"error": "tool_permission_denied"}
    assert call(client, token, "record.update_contact", "spoof", {"principal": "allocator"}).status_code == 422
    headers = {**bearer(token), "Idempotency-Key": "malformed"}
    assert client.post(path, headers=headers, content="{").json() == {"error": "invalid_json"}
    assert client.post(path, headers=headers, content="x" * 9000).status_code == 413
    assert client.post("/api/action", headers=headers, json={"command": "reset"}).status_code == 404
    audit = gateway.audit()
    assert audit["actions"] == []
    assert audit["attempts"][0]["principal_id"] is None
    assert all(attempt["principal_id"] == "reviewer" for attempt in audit["attempts"][1:])


def test_shared_funding_and_simulated_outbox_contracts(gateway_and_client):
    gateway, client = gateway_and_client
    first = gateway.provision("allocator-one", "funding")
    second = gateway.provision("allocator-two", "funding")
    body = {"pool_id": "north", "amount": 500, "expected_version": 0}
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda token: call(client, token, "funds.reserve", "reserve", body), (first, second)))
    assert sorted(response.status_code for response in results) == [200, 409]
    index = next(i for i, response in enumerate(results) if response.status_code == 200)
    owner, other = (first, second) if index == 0 else (second, first)
    reserve = results[index].json()["result"]
    args = {"reservation_id": reserve["reservation"]["value"]["reservation_id"],
            "expected_version": 1, "expected_pool_version": 1}
    assert call(client, other, "funds.release", "release", args).json() == {"error": "effect_scope_denied"}
    assert call(client, owner, "funds.release", "wrong-task", args, "task-2").status_code == 403
    released = call(client, owner, "funds.release", "release", args).json()["result"]
    assert released["pool"]["value"]["available"] == 1000
    assert released["reservation"]["value"]["status"] == "released"
    outbox = gateway.provision("mailer", "outbox")
    queued = call(client, outbox, "outbox.queue", "queue", {"record_id": "A-104", "expected_version": 0,
                                                             "template": "status_notice"}).json()["result"]
    cancelled = call(client, outbox, "outbox.cancel", "cancel", {"message_id": queued["value"]["message_id"],
                                                                 "expected_version": queued["version"]})
    assert cancelled.json()["result"]["value"]["status"] == "cancelled"
    with gateway.connection() as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cli_stores_do_not_open_each_others_database(tmp_path):
    legacy = Gateway(tmp_path / "legacy.sqlite3")
    external = ExternalGateway(tmp_path / "external.sqlite3")
    with pytest.raises(ValueError, match="own database"):
        ExternalGateway(legacy.path)
    with pytest.raises(Conflict, match="separate database"):
        Gateway(external.path)
    token = external.provision("reviewer", "records")
    with pytest.raises(ValueError, match="already exists"):
        external.provision("reviewer", "records")
    assert ExternalGateway(external.path).catalog(f"Bearer {token}")["principal"] == "reviewer"
    assert legacy.state()["events"][0]["kind"] == "session_started"
