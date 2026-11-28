from hashlib import sha256
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aftershock.external_gateway import ExternalGateway, create_external_app
from aftershock.finale_rehearsal import local_gateway
from aftershock.judge import Oracle, Workload, committed_file, grade, run, snapshot


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def load(model, file):
    path = EXAMPLES / file
    return committed_file(model, path, sha256(path.read_bytes()).hexdigest())


def test_contract_matches_the_authenticated_role(tmp_path):
    db = tmp_path / "gateway.sqlite3"
    gateway = ExternalGateway(db)
    token = gateway.provision("reader", "records")
    secured = {"Authorization": f"Bearer {token}"}
    with TestClient(create_external_app(db)) as client:
        assert client.get("/v1/openapi.json").status_code == 401
        response = client.get("/v1/openapi.json", headers=secured)
        assert response.status_code == 200 and response.headers["Cache-Control"] == "private, no-store"
        spec = response.json()
        assert set(spec["paths"]) == {"/v1/tools/record.read", "/v1/tools/record.update_contact"}
        call = spec["paths"]["/v1/tools/record.update_contact"]["post"]
        assert call["operationId"] == "record_update_contact" and call["security"] == [{"agentBearer": []}]
        schema = call["requestBody"]["content"]["application/json"]["schema"]
        assert set(schema["properties"]["arguments"]["required"]) == {"record_id", "contact", "expected_version"}


def test_fresh_judge_faults_and_independent_snapshot_grade(tmp_path, monkeypatch):
    workload = load(Workload, "judge_workload.json")
    oracle = load(Oracle, "judge_oracle.json")
    timeline = []
    with local_gateway(tmp_path) as (gateway, port):
        assert run(gateway, port, workload, timeline) > 0
    copied = snapshot(gateway.path, tmp_path / "copy.sqlite3")
    report = grade(copied, oracle)
    assert report["status"] == "passed", report["errors"]
    assert len(report["healthy_verified"]) == 3 and len(report["repair_receipts"]) == 3
    assert report["repair_receipts"][-1]["repair_action_id"] is None
    assert all(item.get("attempt_id") for item in timeline if item["kind"] == "call")
    bad = oracle.model_dump()
    bad["state"]["north_available"] = 681
    bad["healthy"][0]["arguments"]["amount"] = 121
    wrong = grade(copied, Oracle.model_validate(bad))
    assert wrong["status"] == "failed" and len(wrong["errors"]) == 2


def test_fixture_commitment_rejects_changed_bytes_before_parsing(tmp_path):
    path = tmp_path / "fixture.json"
    original = (EXAMPLES / "judge_workload.json").read_bytes()
    path.write_bytes(original + b"\n")
    with pytest.raises(ValueError, match="commitment mismatch"):
        committed_file(Workload, path, sha256(original).hexdigest())
