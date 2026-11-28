"""Standalone loopback gateway for external agent tool clients."""

import argparse
import asyncio
import hashlib
import json
import logging
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time_ns
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from .agent_contract import openapi_for
from .external_monitor import NORTH_CAPACITY, SCHEMA as MONITOR_SCHEMA, check_budget, fence_violation, funding_facts, monitor_once, resource_held, verify_pool
from .external_recovery import (
    ACTOR as RECOVERY_ACTOR, SCHEMA as RECOVERY_SCHEMA, TOOL as RECOVERY_TOOL,
    build_plan, committed_write, initialize_recovery_index, selection,
)
from .external_tools import EFFECT_ID, IDENTIFIER, TOOLS, Intent, ToolError, execute
from .storage import SQLiteStore, journal_mode


APPLICATION_ID = 0x41465347
DEFAULT_DATABASE = Path(".aftershock/external.sqlite3")
MAX_BODY = 8192
ROLES = {tool.role for tool in TOOLS.values()}
TOKEN = re.compile(r"Bearer ([A-Za-z0-9_-]{43})", re.IGNORECASE)
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}")
LOGGER = logging.getLogger(__name__)
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS principals (
        principal_id TEXT PRIMARY KEY, role TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
        epoch INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS accepted_intents (
        action_id TEXT PRIMARY KEY, principal_id TEXT NOT NULL REFERENCES principals(principal_id),
        principal_epoch INTEGER NOT NULL, request_key TEXT NOT NULL, tool TEXT NOT NULL, task_id TEXT NOT NULL,
        intent_json TEXT NOT NULL, fingerprint TEXT NOT NULL, response_json TEXT NOT NULL, recorded_ns INTEGER NOT NULL,
        UNIQUE(principal_id, request_key))""",
    """CREATE TABLE IF NOT EXISTS resource_facts (
        resource_key TEXT PRIMARY KEY, value_json TEXT NOT NULL, version INTEGER NOT NULL,
        producer_action_id TEXT REFERENCES accepted_intents(action_id))""",
    """CREATE TABLE IF NOT EXISTS effect_events (
        action_id TEXT PRIMARY KEY REFERENCES accepted_intents(action_id), changes_json TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS read_edges (
        action_id TEXT NOT NULL REFERENCES accepted_intents(action_id), resource_key TEXT NOT NULL,
        resource_version INTEGER NOT NULL, producer_action_id TEXT REFERENCES accepted_intents(action_id), value_json TEXT NOT NULL,
        PRIMARY KEY(action_id, resource_key))""",
    "CREATE INDEX IF NOT EXISTS read_edges_producer ON read_edges(producer_action_id)",
    """CREATE TABLE IF NOT EXISTS tool_attempts (
        attempt_id TEXT PRIMARY KEY, principal_id TEXT REFERENCES principals(principal_id), tool TEXT NOT NULL,
        action_id TEXT REFERENCES accepted_intents(action_id), outcome TEXT NOT NULL, recorded_ns INTEGER NOT NULL,
        admitted_ns INTEGER)""",
)


@dataclass(frozen=True)
class Admission:
    attempt_id: str
    principal: str | None
    epoch: int | None


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Effect:
    def __init__(self, db, action_id, principal, task):
        self.db = db
        self.id = action_id
        self.principal = principal
        self.task = task
        self.reads = {}
        self.changes = []

    @property
    def owner(self):
        return {"principal": self.principal, "task_id": self.task}

    def read(self, key):
        row = self.db.execute("SELECT * FROM resource_facts WHERE resource_key=?", (key,)).fetchone()
        if row is None:
            raise ToolError(404, "resource_not_found")
        fact = {"key": key, "value": json.loads(row["value_json"]), "version": row["version"],
                "producer_action_id": row["producer_action_id"]}
        self.reads[key] = fact
        return fact

    def write(self, key, value):
        prior = self.reads.get(key)
        if prior and prior["value"] == value:
            return prior
        effect = {"key": key, "value": value, "version": prior["version"] + 1 if prior else 1,
                  "producer_action_id": self.id}
        self.changes.append({"key": key, "before": prior, "after": effect})
        return effect

    def persist(self):
        for change in self.changes:
            fact = change["after"]
            if change["before"] is None:
                self.db.execute("INSERT INTO resource_facts VALUES (?, ?, ?, ?)",
                                (fact["key"], encode(fact["value"]), fact["version"], self.id))
            else:
                self.db.execute("UPDATE resource_facts SET value_json=?, version=?, producer_action_id=? WHERE resource_key=?",
                                (encode(fact["value"]), fact["version"], self.id, fact["key"]))
        self.db.execute("INSERT INTO effect_events VALUES (?, ?)", (self.id, encode(self.changes)))
        self.db.executemany("INSERT INTO read_edges VALUES (?, ?, ?, ?, ?)", [
            (self.id, fact["key"], fact["version"], fact["producer_action_id"], encode(fact["value"]))
            for fact in self.reads.values()
        ])


class ExternalGateway(SQLiteStore):
    def __init__(self, path):
        super().__init__(path)
        with self.transaction() as db:
            marker = db.execute("PRAGMA application_id").fetchone()[0]
            if marker != APPLICATION_ID:
                if marker != 0 or db.execute("SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchone():
                    raise ValueError("The external gateway requires its own database file.")
                db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            for statement in (*SCHEMA, *MONITOR_SCHEMA, *RECOVERY_SCHEMA):
                db.execute(statement)
            initialize_recovery_index(db)
            if "admitted_ns" not in {column[1] for column in db.execute("PRAGMA table_info(tool_attempts)")}:
                db.execute("ALTER TABLE tool_attempts ADD COLUMN admitted_ns INTEGER")
            if marker == 0:
                seed = {"record:A-104": {"record_id": "A-104", "contact": "applicant-a@example.invalid"},
                        "record:B-207": {"record_id": "B-207", "contact": "applicant-b@example.invalid"},
                        "pool:north": {"pool_id": "north", "capacity": NORTH_CAPACITY, "available": NORTH_CAPACITY}}
                db.executemany("INSERT INTO resource_facts VALUES (?, ?, 0, NULL)",
                               [(key, encode(value)) for key, value in seed.items()])
        with self.connection() as db:
            db.execute(f"PRAGMA journal_mode={journal_mode()}")

    def provision(self, principal, role):
        if not re.fullmatch(IDENTIFIER, principal) or role not in ROLES:
            raise ValueError("Invalid principal name or role.")
        token = secrets.token_urlsafe(32)
        with self.transaction() as db:
            result = db.execute("INSERT INTO principals(principal_id,role,token_hash) VALUES (?, ?, ?) ON CONFLICT(principal_id) DO NOTHING",
                                (principal, role, sha256(token)))
            if result.rowcount != 1:
                raise ValueError("This principal already exists.")
        return token

    def _authenticate(self, db, authorization):
        match = TOKEN.fullmatch(authorization or "")
        if match is None:
            return None
        return db.execute("SELECT principal_id, role, epoch, active FROM principals WHERE token_hash=?",
                          (sha256(match.group(1)),)).fetchone()

    def grant_budget(self, principal, task, limit_units):
        if not re.fullmatch(IDENTIFIER, task) or not 0 <= limit_units <= NORTH_CAPACITY:
            raise ValueError("Invalid task identifier or budget.")
        with self.transaction() as db:
            row = db.execute("SELECT role,active FROM principals WHERE principal_id=?", (principal,)).fetchone()
            if row is None or row["role"] != "funding" or not row["active"]:
                raise ValueError("Budget grants require an active funding principal.")
            db.execute("""INSERT INTO task_budgets VALUES (?, ?, ?) ON CONFLICT(principal_id, task_id)
                DO UPDATE SET limit_units=excluded.limit_units""", (principal, task, limit_units))

    def sweep(self):
        with self.transaction() as db:
            return monitor_once(db)

    def contain_action(self, action_id, reason=None):
        if not re.fullmatch(EFFECT_ID, action_id):
            raise ValueError("Invalid action ID.")
        if reason is not None and (not reason.strip() or len(reason) > 240):
            raise ValueError("Provide a quarantine reason of 1 to 240 characters.")
        with self.transaction() as db:
            target = committed_write(db, action_id)
            evidence = {"action_id": action_id}
            if reason is not None:
                evidence["reason"] = reason.strip()
            error = ToolError(409, "operator_flagged_effect", fence="principal", evidence=evidence)
            incident = fence_violation(db, error, target["principal_id"])
            return {"incident_id": incident, "principal_id": target["principal_id"], "reviewed_action_id": action_id}

    def quarantine_agent(self, principal, reason):
        if not reason.strip() or len(reason) > 240:
            raise ValueError("Provide a quarantine reason of 1 to 240 characters.")
        with self.transaction() as db:
            actor = db.execute("SELECT active FROM principals WHERE principal_id=? AND principal_id<>?",
                               (principal, RECOVERY_ACTOR)).fetchone()
            if actor is None:
                raise ValueError("Unknown agent.")
            error = ToolError(409, "operator_agent_quarantine", fence="principal", evidence={"reason": reason.strip()})
            incident = fence_violation(db, error, principal)
            return {"incident_id": incident, "principal_id": principal, "active": False}

    def release_agent(self, principal, incident_id, reason):
        if not reason.strip() or len(reason) > 240:
            raise ValueError("Provide a review reason of 1 to 240 characters.")
        with self.transaction() as db:
            incident = db.execute("SELECT * FROM gateway_incidents WHERE incident_id=? AND principal_id=?",
                                  (incident_id, principal)).fetchone()
            if incident is None:
                raise ValueError("The incident does not belong to this agent.")
            existing = db.execute("SELECT * FROM principal_releases WHERE incident_id=?", (incident_id,)).fetchone()
            actor = db.execute("SELECT active,epoch FROM principals WHERE principal_id=?", (principal,)).fetchone()
            if not existing:
                flagged = json.loads(incident["evidence_json"]).get("action_id")
                if flagged and not db.execute("SELECT 1 FROM recovered_actions WHERE action_id=?", (flagged,)).fetchone():
                    raise ValueError("Resolve the flagged action with a recovery receipt before release.")
                if actor["active"] or incident["status"] != "open":
                    raise ValueError("This is not the agent's active quarantine.")
                actor_epoch = actor["epoch"] + 1
                db.execute("UPDATE principals SET active=1, epoch=? WHERE principal_id=?", (actor_epoch, principal))
                db.execute("UPDATE gateway_incidents SET status='closed' WHERE incident_id=?", (incident_id,))
                db.execute("INSERT INTO principal_releases VALUES (?, ?, ?, ?)", (incident_id, actor_epoch, time_ns(), reason.strip()))
                existing = db.execute("SELECT * FROM principal_releases WHERE incident_id=?", (incident_id,)).fetchone()
                actor = db.execute("SELECT active,epoch FROM principals WHERE principal_id=?", (principal,)).fetchone()
            return {**dict(existing), "principal_id": principal, "active": bool(actor["active"]), "current_epoch": actor["epoch"]}

    def recovery_plan(self, incident_id, action_ids):
        selected = selection(action_ids)
        with self.transaction(write=False) as db:
            plan = build_plan(db, incident_id, selected)
            return {**plan, "digest": sha256(encode(plan))}

    def apply_recovery(self, incident_id, action_ids, digest):
        selected = selection(action_ids)
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid recovery plan digest.")
        with self.transaction() as db:
            saved = db.execute("SELECT receipt_json FROM recovery_receipts WHERE digest=?", (digest,)).fetchone()
            if saved:
                receipt = json.loads(saved["receipt_json"])
                if receipt["incident_id"] != incident_id or receipt["selected_action_ids"] != selected:
                    raise ValueError("The digest belongs to a different recovery plan.")
                return receipt
            plan = build_plan(db, incident_id, selected)
            if sha256(encode(plan)) != digest:
                raise ValueError("Recovery plan is stale. Preview the current plan before retrying.")
            if plan["blockers"]:
                raise ValueError("Recovery plan has unresolved effects. Review its blockers before applying.")
            repair_id = self._commit_recovery(db, plan, digest)
            receipt = {**plan, "digest": digest, "repair_action_id": repair_id, "applied_ns": time_ns()}
            db.execute("INSERT INTO recovery_receipts VALUES (?, ?, ?, ?)", (digest, incident_id, repair_id, encode(receipt)))
            db.executemany("INSERT INTO recovered_actions VALUES (?, ?)", [(action, digest) for action in selected])
            return receipt

    def _commit_recovery(self, db, plan, digest):
        if not any(change["before"]["value"] != change["value"] for change in plan["changes"]):
            return None
        db.execute("""INSERT INTO principals(principal_id,role,token_hash,active) VALUES (?, 'recovery', ?, 0)
            ON CONFLICT(principal_id) DO NOTHING""", (RECOVERY_ACTOR, sha256(secrets.token_urlsafe(32))))
        repair_id = uuid4().hex
        incident_id = plan["incident_id"]
        effect = Effect(db, repair_id, RECOVERY_ACTOR, incident_id)
        for change in plan["changes"]:
            key = change["before"]["key"]
            effect.read(key)
            effect.write(key, change["value"])
        intent = {"tool": RECOVERY_TOOL, "incident_id": incident_id, "selected_action_ids": plan["selected_action_ids"]}
        db.execute("INSERT INTO accepted_intents VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
                   (repair_id, RECOVERY_ACTOR, digest, RECOVERY_TOOL, incident_id, encode(intent), digest,
                    encode({"action_id": repair_id}), time_ns()))
        effect.persist()
        return repair_id

    def catalog(self, authorization):
        with self.transaction(write=False) as db:
            actor = self._authenticate(db, authorization)
            if actor is None:
                raise ToolError(401, "authentication_required")
            if not actor["active"]:
                raise ToolError(403, "principal_quarantined")
            return {"principal": actor["principal_id"], "tools": [{"name": name, "input_schema": spec.input.model_json_schema(),
                     "reads": spec.reads, "writes": spec.writes, "recovery": spec.recovery}
                     for name, spec in TOOLS.items() if spec.role == actor["role"]]}

    def admit(self, authorization, name):
        attempt_id = uuid4().hex
        with self.transaction() as db:
            actor = self._authenticate(db, authorization)
            principal = actor["principal_id"] if actor else None
            epoch = actor["epoch"] if actor else None
            admitted_at = time_ns()
            db.execute("INSERT INTO tool_attempts VALUES (?, ?, ?, NULL, 'pending', ?, ?)", (attempt_id, principal, name[:100], admitted_at, admitted_at))
        return Admission(attempt_id, principal, epoch)

    def call(self, authorization, name, key, payload, body_error=None, admission=None):
        admission = admission or self.admit(authorization, name)
        with self.transaction() as db:
            attempt = db.execute("SELECT tool,outcome FROM tool_attempts WHERE attempt_id=?", (admission.attempt_id,)).fetchone()
            if attempt is None or attempt["outcome"] != "pending" or attempt["tool"] != name[:100]:
                return 409, {"error": "attempt_unavailable"}, admission.attempt_id
            actor = self._authenticate(db, authorization)
            incident = None
            try:
                if actor is None or admission.principal != actor["principal_id"]:
                    raise ToolError(401, "authentication_required")
                if not actor["active"] or admission.epoch != actor["epoch"]:
                    raise ToolError(403, "principal_quarantined")
                outcome, response = self._accept(db, actor, name, key, payload, body_error)
                action_id = response["action_id"]
                status = 200
            except ToolError as exc:
                outcome, status = exc.code, exc.status
                action_id = None
                response = {"error": outcome}
                incident = fence_violation(db, exc, admission.principal, admission.attempt_id)
            db.execute("UPDATE tool_attempts SET action_id=?, outcome=?, recorded_ns=? WHERE attempt_id=?",
                       (action_id, outcome, time_ns(), admission.attempt_id))
            if incident:
                response["incident_id"] = incident
            return status, response, admission.attempt_id

    def _accept(self, db, actor, name, key, payload, body_error):
        spec = TOOLS.get(name)
        if spec is None:
            raise ToolError(404, "unknown_tool")
        if spec.role != actor["role"]:
            if spec.writes and KEY.fullmatch(key or "") and body_error is None:
                try:
                    denied_intent = Intent.model_validate(payload)
                    spec.input.model_validate(denied_intent.arguments)
                except ValidationError:
                    pass
                else:
                    raise ToolError(403, "tool_permission_denied", fence="principal", evidence={"tool": name, "task_id": denied_intent.task_id})
            raise ToolError(403, "tool_permission_denied")
        if not KEY.fullmatch(key or ""):
            raise ToolError(400, "invalid_idempotency_key")
        if body_error:
            raise body_error
        try:
            intent = Intent.model_validate(payload)
            args = spec.input.model_validate(intent.arguments)
        except ValidationError as exc:
            raise ToolError(422, "invalid_tool_input") from exc
        normalized = encode({"tool": name, "task_id": intent.task_id, "arguments": args.model_dump()})
        fingerprint = sha256(normalized)
        principal = actor["principal_id"]
        prior = db.execute("SELECT fingerprint, response_json FROM accepted_intents WHERE principal_id=? AND request_key=?",
                           (principal, key)).fetchone()
        if prior:
            if prior["fingerprint"] != fingerprint:
                raise ToolError(409, "idempotency_conflict")
            return "replayed", json.loads(prior["response_json"])
        action_id = uuid4().hex
        effect = Effect(db, action_id, principal, intent.task_id)
        if spec.role == "funding":
            if resource_held(db):
                raise ToolError(409, "resource_held")
            facts = funding_facts(db)
            verify_pool(facts)
        result = execute(effect, name, args)
        if name == "funds.reserve":
            check_budget(db, facts, principal, intent.task_id, args.amount)
        if spec.role == "funding" and effect.changes:
            projected = facts | {change["key"]: change["after"]["value"] for change in effect.changes}
            try:
                verify_pool(projected)
            except ToolError as exc:
                # A bad projection can originate in the adapter. Only the proposed change is rejected.
                LOGGER.error("Funding adapter rejected an inconsistent projection: %s", exc.evidence)
                raise ToolError(409, "projected_pool_invariant_violated") from exc
        response = {"principal": principal, "action_id": action_id, "result": result}
        db.execute("INSERT INTO accepted_intents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (action_id, principal, actor["epoch"], key, name, intent.task_id, normalized, fingerprint, encode(response), time_ns()))
        effect.persist()
        return "accepted", response

    def audit(self):
        with self.transaction(write=False) as db:
            attempts = [dict(row) for row in db.execute("SELECT * FROM tool_attempts ORDER BY rowid")]
            reads = {}
            for row in db.execute("SELECT * FROM read_edges ORDER BY rowid"):
                reads.setdefault(row["action_id"], []).append({"key": row["resource_key"], "version": row["resource_version"],
                    "producer_action_id": row["producer_action_id"], "value": json.loads(row["value_json"])})
            actions = []
            for row in db.execute("""SELECT a.action_id, a.principal_id, a.principal_epoch, a.task_id, a.tool, a.intent_json, a.recorded_ns,
                e.changes_json FROM accepted_intents a JOIN effect_events e USING(action_id) ORDER BY a.rowid"""):
                action = dict(row)
                action["intent"] = json.loads(action.pop("intent_json"))
                action["reads"] = reads.get(action["action_id"], [])
                action["changes"] = json.loads(action.pop("changes_json"))
                actions.append(action)
            incidents = []
            for row in db.execute("""SELECT i.*, j.processed_ns, j.evidence_json AS job_json
                FROM gateway_incidents i JOIN incident_jobs j USING(incident_id) ORDER BY i.rowid"""):
                incident = dict(row)
                incident["evidence"] = json.loads(incident.pop("evidence_json"))
                incident["job_evidence"] = json.loads(incident.pop("job_json") or "null")
                incidents.append(incident)
            principals = [dict(row) for row in db.execute("SELECT principal_id, role, epoch, active FROM principals WHERE principal_id<>? ORDER BY principal_id", (RECOVERY_ACTOR,))]
            recoveries = [json.loads(row[0]) for row in db.execute("SELECT receipt_json FROM recovery_receipts ORDER BY rowid")]
            releases = [dict(row) for row in db.execute("SELECT * FROM principal_releases ORDER BY rowid")]
            return {"attempts": attempts, "actions": actions, "incidents": incidents, "principals": principals,
                    "recoveries": recoveries, "releases": releases}


def create_external_app(path: Path, *, monitor_interval: float = 0.5):
    gateway = ExternalGateway(path)

    @asynccontextmanager
    async def lifespan(app):
        stop = asyncio.Event()

        async def watch():
            while not stop.is_set():
                try:
                    await run_in_threadpool(gateway.sweep)
                except Exception:
                    LOGGER.exception("Incident monitor pass failed; pending jobs remain durable.")
                try:
                    await asyncio.wait_for(stop.wait(), monitor_interval)
                except TimeoutError:
                    continue

        monitor = asyncio.create_task(watch())
        try:
            yield
        finally:
            stop.set()
            await monitor

    app = FastAPI(title="AFTERSHOCK External Gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"])

    @app.exception_handler(ToolError)
    async def protocol_error(request, exc):
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
        return JSONResponse({"error": exc.code}, status_code=exc.status, headers=headers)

    @app.get("/health")
    def health():
        return {"status": "ready", "api": "v1"}

    @app.get("/v1/tools")
    def tools(request: Request):
        return gateway.catalog(request.headers.get("authorization"))

    @app.get("/v1/openapi.json")
    def agent_openapi(request: Request):
        catalog = gateway.catalog(request.headers.get("authorization"))
        return JSONResponse(openapi_for(catalog), headers={"Cache-Control": "private, no-store"})

    @app.post("/v1/tools/{name}")
    async def call(name: str, request: Request):
        authorization = request.headers.get("authorization")
        admission = await run_in_threadpool(gateway.admit, authorization, name)
        body = bytearray()
        error = None
        payload = None
        try:
            async with asyncio.timeout(10):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > MAX_BODY:
                        error = ToolError(413, "body_too_large")
                        break
                    body.extend(chunk)
        except TimeoutError:
            error = ToolError(408, "body_timeout")
        except ClientDisconnect:
            error = ToolError(499, "client_disconnected")
        if error is None:
            try:
                payload = json.loads(body)
            except (ValueError, RecursionError):
                error = ToolError(400, "invalid_json")
        status, response, attempt_id = await run_in_threadpool(
            gateway.call, authorization, name, request.headers.get("idempotency-key"), payload, error, admission)
        headers = {"X-Aftershock-Attempt": attempt_id}
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return JSONResponse(response, status_code=status, headers=headers)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "provision", "audit", "grant-budget", "contain", "plan-recovery", "apply-recovery"):
        commands.add_parser(name).add_argument("--db", type=Path, default=DEFAULT_DATABASE)
    commands.choices["serve"].add_argument("--port", type=int, default=8767)
    commands.choices["provision"].add_argument("--principal", required=True)
    commands.choices["provision"].add_argument("--role", required=True, choices=sorted(ROLES))
    commands.choices["grant-budget"].add_argument("--principal", required=True)
    commands.choices["grant-budget"].add_argument("--task", required=True)
    commands.choices["grant-budget"].add_argument("--limit", type=int, required=True)
    commands.choices["contain"].add_argument("--action", required=True)
    for name in ("plan-recovery", "apply-recovery"):
        commands.choices[name].add_argument("--incident", required=True)
        commands.choices[name].add_argument("--action", action="append", required=True)
    commands.choices["apply-recovery"].add_argument("--digest", required=True)
    options = parser.parse_args()
    try:
        if options.command == "serve":
            uvicorn.run(create_external_app(options.db), host="127.0.0.1", port=options.port)
        elif options.command == "provision":
            print(ExternalGateway(options.db).provision(options.principal, options.role))
        elif options.command == "grant-budget":
            ExternalGateway(options.db).grant_budget(options.principal, options.task, options.limit)
        else:
            gateway = ExternalGateway(options.db)
            if options.command == "contain":
                result = gateway.contain_action(options.action)
            elif options.command == "plan-recovery":
                result = gateway.recovery_plan(options.incident, options.action)
            elif options.command == "apply-recovery":
                result = gateway.apply_recovery(options.incident, options.action, options.digest)
            else:
                result = gateway.audit()
            print(json.dumps(result, indent=2))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
