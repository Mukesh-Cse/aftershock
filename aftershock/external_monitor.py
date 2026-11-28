"""Deterministic policy signals, containment, and durable incident evidence jobs."""

import json
from time import time_ns
from uuid import uuid4

from .external_tools import ToolError


POOL_KEY = "pool:north"
NORTH_CAPACITY = 1000
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS task_budgets (
        principal_id TEXT NOT NULL REFERENCES principals(principal_id), task_id TEXT NOT NULL,
        limit_units INTEGER NOT NULL CHECK(limit_units >= 0 AND limit_units <= 1000), PRIMARY KEY(principal_id, task_id))""",
    """CREATE TABLE IF NOT EXISTS gateway_incidents (
        incident_id TEXT PRIMARY KEY, reason TEXT NOT NULL, principal_id TEXT REFERENCES principals(principal_id),
        resource_key TEXT, trigger_attempt_id TEXT REFERENCES tool_attempts(attempt_id), detected_ns INTEGER NOT NULL,
        fenced_ns INTEGER NOT NULL, evidence_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('open','closed')),
        CHECK((principal_id IS NULL) <> (resource_key IS NULL)))""",
    "CREATE UNIQUE INDEX IF NOT EXISTS incident_open_principal ON gateway_incidents(principal_id) WHERE status='open' AND principal_id IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS incident_open_resource ON gateway_incidents(resource_key) WHERE status='open' AND resource_key IS NOT NULL",
    """CREATE TABLE IF NOT EXISTS incident_jobs (
        incident_id TEXT PRIMARY KEY REFERENCES gateway_incidents(incident_id), processed_ns INTEGER, evidence_json TEXT)""",
    """CREATE TABLE IF NOT EXISTS principal_releases (
        incident_id TEXT PRIMARY KEY REFERENCES gateway_incidents(incident_id),
        epoch INTEGER NOT NULL, reviewed_ns INTEGER NOT NULL, reason TEXT NOT NULL)""",
)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def funding_facts(db):
    return {row["resource_key"]: json.loads(row["value_json"]) if row["value_json"] is not None else None for row in db.execute(
        "SELECT resource_key,CASE WHEN json_valid(value_json) THEN value_json END AS value_json FROM resource_facts "
        "WHERE resource_key=? OR resource_key GLOB 'reservation:*'", (POOL_KEY,))}


def verify_pool(facts):
    pool = facts.get(POOL_KEY)
    if not isinstance(pool, dict) or pool.get("pool_id") != "north" or pool.get("capacity") != NORTH_CAPACITY:
        raise ToolError(409, "pool_invariant_violated", fence="resource", evidence={"invariant": "pool_configuration"})
    active = 0
    for key, value in facts.items():
        if not key.startswith("reservation:"):
            continue
        valid = (isinstance(value, dict) and value.get("pool_id") == "north"
                 and value.get("reservation_id") == key.removeprefix("reservation:")
                 and value.get("status") in ("active", "released") and type(value.get("amount")) is int
                 and 0 < value["amount"] <= NORTH_CAPACITY
                 and isinstance(value.get("principal"), str) and isinstance(value.get("task_id"), str))
        if not valid:
            raise ToolError(409, "pool_invariant_violated", fence="resource", evidence={"invariant": "reservation_shape", "key": key})
        if value["status"] == "active":
            active += value["amount"]
    available = pool.get("available")
    if type(available) is not int or not 0 <= available <= NORTH_CAPACITY or available + active != NORTH_CAPACITY:
        raise ToolError(409, "pool_invariant_violated", fence="resource",
                        evidence={"invariant": "funding_conservation", "active_units": active,
                                  "available": available if type(available) is int else None, "capacity": NORTH_CAPACITY})


def check_budget(db, facts, principal, task, amount):
    limits = {row["task_id"]: row["limit_units"] for row in db.execute(
        "SELECT task_id,limit_units FROM task_budgets WHERE principal_id=?", (principal,))}
    if not limits:
        return
    if task not in limits:
        raise ToolError(403, "funding_task_not_authorized", fence="principal", evidence={"task_id": task})
    active = sum(value["amount"] for key, value in facts.items() if key.startswith("reservation:")
                 and value["status"] == "active" and value["principal"] == principal and value["task_id"] == task)
    if active + amount > limits[task]:
        raise ToolError(403, "task_budget_exceeded", fence="principal", evidence={"task_id": task, "limit_units": limits[task],
                                                                                "active_units": active, "requested_units": amount})


def resource_held(db):
    return db.execute("SELECT 1 FROM gateway_incidents WHERE resource_key=? AND status='open'", (POOL_KEY,)).fetchone() is not None


def fence_violation(db, error, principal=None, attempt=None):
    if error.fence == "principal":
        resource = None
        column, value = "principal_id", principal
    elif error.fence == "resource":
        resource = POOL_KEY
        principal = None
        column, value = "resource_key", resource
    else:
        return None
    existing = db.execute(f"SELECT incident_id FROM gateway_incidents WHERE {column}=? AND status='open'", (value,)).fetchone()
    if existing:
        return existing[0]
    incident = uuid4().hex
    detected = time_ns()
    if principal is not None:
        db.execute("UPDATE principals SET active=0, epoch=epoch+1 WHERE principal_id=? AND active=1", (principal,))
    db.execute("INSERT INTO gateway_incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open')",
               (incident, error.code, principal, resource, attempt, detected, time_ns(), _json(error.evidence)))
    db.execute("INSERT INTO incident_jobs(incident_id) VALUES (?)", (incident,))
    return incident


def monitor_once(db):
    if not resource_held(db):
        try:
            verify_pool(funding_facts(db))
        except ToolError as error:
            fence_violation(db, error)
    pending = db.execute("""SELECT i.* FROM gateway_incidents i JOIN incident_jobs j USING(incident_id)
        WHERE j.processed_ns IS NULL ORDER BY i.detected_ns LIMIT 16""").fetchall()
    for row in pending:
        if row["principal_id"] is not None:
            candidates = db.execute("""SELECT a.action_id FROM accepted_intents a JOIN effect_events e USING(action_id)
                WHERE a.principal_id=? AND a.recorded_ns<=? AND e.changes_json!='[]' ORDER BY a.rowid DESC LIMIT 101""",
                (row["principal_id"], row["fenced_ns"])).fetchall()
        else:
            candidates = db.execute("""SELECT a.action_id FROM accepted_intents a JOIN read_edges r USING(action_id)
                JOIN effect_events e USING(action_id) WHERE r.resource_key=? AND a.recorded_ns<=? AND e.changes_json!='[]'
                ORDER BY a.rowid DESC LIMIT 101""", (POOL_KEY, row["fenced_ns"])).fetchall()
        evidence = {"candidate_prior_action_ids": [candidate[0] for candidate in candidates[:100]],
                    "candidate_list_truncated": len(candidates) > 100}
        db.execute("UPDATE incident_jobs SET processed_ns=?, evidence_json=? WHERE incident_id=?",
                   (time_ns(), _json(evidence), row["incident_id"]))
    # Body reads are bounded to ten seconds. Retire abandoned admissions after a restart.
    db.execute("UPDATE tool_attempts SET outcome='attempt_abandoned' WHERE outcome='pending' AND recorded_ns<?",
               (time_ns() - 60_000_000_000,))
    return len(pending)
