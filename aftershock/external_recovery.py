"""Selective repair for the external gateway's reversible synthetic effects."""

import json
import re

from .external_monitor import POOL_KEY, check_budget, funding_facts, resource_held, verify_pool
from .external_tools import EFFECT_ID, ToolError


ACTOR = "@recovery"
TOOL = "recovery.apply"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS recovery_receipts (
        digest TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES gateway_incidents(incident_id),
        repair_action_id TEXT UNIQUE REFERENCES accepted_intents(action_id), receipt_json TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS recovered_actions (
        action_id TEXT PRIMARY KEY REFERENCES accepted_intents(action_id),
        digest TEXT NOT NULL REFERENCES recovery_receipts(digest))""",
)


def initialize_recovery_index(db):
    db.execute("CREATE INDEX IF NOT EXISTS read_edges_resource ON read_edges(resource_key, action_id)")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='write_edges'").fetchone():
        return
    db.execute("""CREATE TABLE write_edges (
        resource_key TEXT NOT NULL, action_id TEXT NOT NULL REFERENCES effect_events(action_id) ON DELETE CASCADE,
        PRIMARY KEY(resource_key, action_id)) WITHOUT ROWID""")
    db.execute("""INSERT INTO write_edges(resource_key, action_id)
        SELECT json_extract(change.value, '$.key'), event.action_id
        FROM effect_events event, json_each(event.changes_json) AS change""")
    db.execute("""CREATE TRIGGER record_write_edges AFTER INSERT ON effect_events BEGIN
        INSERT INTO write_edges(resource_key, action_id)
        SELECT json_extract(change.value, '$.key'), NEW.action_id FROM json_each(NEW.changes_json) AS change;
        END""")


def selection(action_ids):
    ids = tuple(action_ids)
    if not 1 <= len(ids) <= 100 or any(not isinstance(item, str) or not re.fullmatch(EFFECT_ID, item) for item in ids):
        raise ValueError("Select between 1 and 100 valid action IDs.")
    if len(set(ids)) != len(ids):
        raise ValueError("Select each action ID once.")
    return sorted(ids)


def committed_write(db, action_id):
    row = db.execute("""SELECT a.rowid AS sequence, a.action_id, a.principal_id, a.tool, e.changes_json
        FROM accepted_intents a JOIN effect_events e USING(action_id)
        WHERE a.action_id=? AND a.tool<>? AND e.changes_json<>'[]'""", (action_id, TOOL)).fetchone()
    if row is None:
        raise ValueError(f"No committed agent write for action {action_id}.")
    return row


def tail_for_key(db, key, start, include_reads=False):
    # Reads retain consumers and explicit no-op record updates. Creations may have only a write edge.
    return db.execute("""WITH relevant(action_id) AS (
        SELECT action_id FROM write_edges WHERE resource_key=?
        UNION SELECT action_id FROM read_edges WHERE resource_key=? AND ?
    )
        SELECT a.rowid AS sequence, a.action_id, a.tool, a.intent_json, e.changes_json, r.value_json AS read_value
        FROM relevant JOIN accepted_intents a USING(action_id) JOIN effect_events e USING(action_id)
        LEFT JOIN read_edges r ON r.action_id=a.action_id AND r.resource_key=?
        WHERE a.rowid>=? ORDER BY a.rowid""", (key, key, include_reads, key, start)).fetchall()


def live_fact(db, key):
    row = db.execute("SELECT * FROM resource_facts WHERE resource_key=?", (key,)).fetchone()
    if row is None:
        return None
    return {"key": key, "value": json.loads(row["value_json"]), "version": row["version"],
            "producer_action_id": row["producer_action_id"]}


def key_change(row, key):
    return next((change for change in json.loads(row["changes_json"]) if change["key"] == key), None)


def check_message_contact(db, key, message, blockers):
    record_key = f"record:{message['record_id']}"
    source = db.execute("""SELECT a.action_id, r.value_json FROM write_edges w
        JOIN accepted_intents a USING(action_id) JOIN read_edges r USING(action_id)
        WHERE w.resource_key=? AND a.tool='outbox.queue' AND r.resource_key=?""", (key, record_key)).fetchone()
    if source is None:
        blockers.append({"key": key, "reason": "message_contact_dependency_missing"})
        return
    current = live_fact(db, record_key)
    if current is None or json.loads(source["value_json"])["contact"] != current["value"]["contact"]:
        blockers.append({"key": key, "action_id": source["action_id"], "reason": "message_contact_dependency_changed"})


def recover_key(db, key, start, excluded, blockers, retained):
    is_record = key.startswith("record:")
    is_reservation = key.startswith("reservation:")
    rows = tail_for_key(db, key, start, include_reads=is_record)
    first_change = key_change(rows[0], key) if rows and rows[0]["sequence"] == start else None
    if first_change is None:
        blockers.append({"key": key, "reason": "effect_chain_mismatch"})
        return None
    before = first_change["before"]
    original = before
    replayed = before["value"] if before else None
    for row in rows:
        change = key_change(row, key)
        action = row["action_id"]
        tool = row["tool"]
        if change:
            if change["before"] != original:
                blockers.append({"key": key, "action_id": action, "reason": "effect_chain_mismatch"})
                return None
            original = change["after"]
        if action in excluded:
            continue
        if tool == TOOL:
            blockers.append({"key": key, "action_id": action, "reason": "overlapping_prior_repair"})
            return None
        if is_record:
            if tool == "record.update_contact":
                contact = json.loads(row["intent_json"])["arguments"]["contact"]
                replayed = {**replayed, "contact": contact}
                retained[action] = "preserved_explicit_intent"
            elif tool == "outbox.queue" and change is None:
                historical = json.loads(row["read_value"])
                if historical["contact"] != replayed["contact"]:
                    # A queued message stores a record ID. A changed read still needs operator review.
                    message = next(iter(json.loads(row["changes_json"])), None)
                    current = live_fact(db, message["key"]) if message else None
                    if action not in excluded and (current is None or current["value"]["status"] != "cancelled"):
                        blockers.append({"key": key, "action_id": action, "reason": "dependent_message_requires_review"})
                        continue
                retained[action] = "preserved"
        elif change:
            if replayed is not None:
                replayed = change["after"]["value"]
                retained[action] = "preserved"
            else:
                # An ensuing release/cancel has the same effective outcome when creation is removed.
                retained[action] = "preserved_inactive"

    current = live_fact(db, key)
    if current != original:
        blockers.append({"key": key, "reason": "live_fact_mismatch"})
        return None
    if replayed is None:
        status = "released" if is_reservation else "cancelled"
        replayed = {**current["value"], "status": status}
    if key.startswith("message:") and current["value"]["status"] not in ("queued", "cancelled"):
        blockers.append({"key": key, "reason": "unsupported_message_state"})
        return None
    if key.startswith("message:") and current["value"]["status"] == "cancelled" and replayed["status"] == "queued":
        check_message_contact(db, key, replayed, blockers)
    return {"before": current, "value": replayed} if current["value"] != replayed else None


def reconcile_pool(db, reservation_changes, blockers):
    if resource_held(db):
        blockers.append({"key": POOL_KEY, "reason": "funding_pool_held"})
        return None
    facts = funding_facts(db)
    try:
        verify_pool(facts)
    except ToolError:
        blockers.append({"key": POOL_KEY, "reason": "funding_pool_inconsistent"})
        return None
    pool = live_fact(db, POOL_KEY)
    delta = 0
    grant_deltas = {}
    for change in reservation_changes:
        before, after = change["before"]["value"], change["value"]
        active_delta = before["amount"] * ((after["status"] == "active") - (before["status"] == "active"))
        delta -= active_delta
        grant = (before["principal"], before["task_id"])
        grant_deltas[grant] = grant_deltas.get(grant, 0) + active_delta
        facts[change["before"]["key"]] = after
    value = {**pool["value"], "available": pool["value"]["available"] + delta}
    facts[POOL_KEY] = value
    try:
        verify_pool(facts)
    except ToolError:
        blockers.append({"key": POOL_KEY, "reason": "funding_compensation_infeasible"})
        return None
    for (principal, task), active_delta in sorted(grant_deltas.items()):
        if active_delta > 0:
            try:
                check_budget(db, facts, principal, task, 0)
            except ToolError as error:
                blockers.append({"key": POOL_KEY, "reason": "funding_grant_conflict", "principal_id": principal,
                                 "task_id": task, "policy": error.code, "evidence": error.evidence})
    # Bind to the current pool version even when offsetting compensations have zero net balance change.
    return {"before": pool, "value": value}


def build_plan(db, incident_id, action_ids):
    incident = db.execute("SELECT * FROM gateway_incidents WHERE incident_id=? AND status='open'", (incident_id,)).fetchone()
    if incident is None or incident["principal_id"] is None:
        raise ValueError("Recovery requires an open incident attributed to an agent.")
    earliest = {}
    for action_id in action_ids:
        row = committed_write(db, action_id)
        if row["principal_id"] != incident["principal_id"]:
            raise ValueError(f"Action {action_id} belongs to another principal.")
        if db.execute("SELECT 1 FROM recovered_actions WHERE action_id=?", (action_id,)).fetchone():
            raise ValueError(f"Action {action_id} already has a recovery receipt.")
        for change in json.loads(row["changes_json"]):
            key = change["key"]
            if key != POOL_KEY:
                earliest[key] = min(earliest.get(key, row["sequence"]), row["sequence"])
    blockers, changes, retained = [], [], {}
    for key, start in sorted(earliest.items()):
        change = recover_key(db, key, start, set(action_ids), blockers, retained)
        if change:
            changes.append(change)
    reservations = [change for change in changes if change["before"]["key"].startswith("reservation:")]
    if reservations:
        pool = reconcile_pool(db, reservations, blockers)
        if pool:
            changes.append(pool)
    return {"incident_id": incident_id, "principal_id": incident["principal_id"], "selected_action_ids": action_ids,
            "changes": changes, "retained_actions": retained, "blockers": blockers}
