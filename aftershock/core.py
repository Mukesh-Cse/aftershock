"""SQLite tool gateway, lineage, containment, and selective recovery."""

import json
import secrets
from collections import deque
from pathlib import Path
from time import time_ns

from .storage import SQLiteStore, journal_mode

from .workers import AWARD, CASES, POOL_CAPACITY, SHARED_CASES, STEPS, VERIFIED, Extraction, Task, evaluate, offer_status, propose


SIMULATOR_DATABASE_ID = 0x4146534C
SCHEMA = """
CREATE TABLE IF NOT EXISTS demo_settings (id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL);
INSERT OR IGNORE INTO demo_settings VALUES (1, 'standard');
CREATE TABLE IF NOT EXISTS workflow (
    case_id TEXT PRIMARY KEY, step INTEGER NOT NULL, epoch INTEGER NOT NULL,
    paused INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, time_ns INTEGER NOT NULL, actor TEXT NOT NULL,
    scope TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL, changes TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    scope TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL,
    version INTEGER NOT NULL, producer INTEGER REFERENCES events(id),
    PRIMARY KEY (scope, field)
);
CREATE TABLE IF NOT EXISTS event_reads (
    consumer INTEGER NOT NULL REFERENCES events(id),
    scope TEXT NOT NULL, field TEXT NOT NULL, version INTEGER NOT NULL,
    producer INTEGER REFERENCES events(id), PRIMARY KEY (consumer, scope, field)
);
CREATE INDEX IF NOT EXISTS by_producer ON event_reads(producer, consumer);
CREATE TABLE IF NOT EXISTS funding_entries (
    event_id INTEGER NOT NULL REFERENCES events(id), case_id TEXT NOT NULL,
    pool TEXT NOT NULL, delta INTEGER NOT NULL, PRIMARY KEY (event_id, case_id)
);
CREATE TABLE IF NOT EXISTS source_stops (case_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY, case_id TEXT NOT NULL, root INTEGER NOT NULL REFERENCES events(id),
    detection INTEGER NOT NULL REFERENCES events(id), containment INTEGER REFERENCES events(id),
    affected TEXT NOT NULL, status TEXT NOT NULL, paused_cases TEXT NOT NULL DEFAULT '[]'
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_incident ON incidents(case_id) WHERE status = 'open';
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY, incident_id INTEGER NOT NULL REFERENCES incidents(id),
    details TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT
);
CREATE TABLE IF NOT EXISTS follow_ups (
    incident_id INTEGER NOT NULL REFERENCES incidents(id), case_id TEXT NOT NULL,
    action TEXT NOT NULL, status TEXT NOT NULL, opened_event INTEGER NOT NULL REFERENCES events(id),
    resolved_event INTEGER REFERENCES events(id), PRIMARY KEY (incident_id, case_id)
);
CREATE TABLE IF NOT EXISTS disputes (
    incident_id INTEGER PRIMARY KEY REFERENCES incidents(id), revision INTEGER NOT NULL,
    assertions TEXT NOT NULL, selected TEXT, coverage INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS dispute_plans (
    id TEXT PRIMARY KEY, incident_id INTEGER NOT NULL REFERENCES disputes(incident_id),
    envelope TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL, commit_event INTEGER REFERENCES events(id)
);
"""

READS = {
    "extract": (),
    "eligibility": ("score",),
    "allocate": ("eligible", "reservation", "available"),
    "message": ("eligible", "reservation", "message", "dispatch_reviewed"),
}


class Conflict(Exception):
    """The requested action cannot proceed in the current state."""


def now() -> int:
    return time_ns()


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Gateway(SQLiteStore):
    def __init__(self, path: Path, run_proposal=propose):
        super().__init__(path)
        self._run_proposal = run_proposal
        self._credentials = {secrets.token_urlsafe(32): tool for tool in STEPS}
        with self.transaction() as db:
            marker = db.execute("PRAGMA application_id").fetchone()[0]
            if marker != SIMULATOR_DATABASE_ID:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                if marker != 0 or (tables and not {"workflow", "events", "facts"} <= tables):
                    raise Conflict("Use a separate database for the original simulator.")
                db.execute(f"PRAGMA application_id={SIMULATOR_DATABASE_ID}")
        with self.connection() as db:
            db.execute(f"PRAGMA journal_mode={journal_mode()}")
            db.executescript(SCHEMA)
        with self.transaction() as db:
            columns = {column[1] for column in db.execute("PRAGMA table_info(incidents)")}
            if "paused_cases" not in columns:
                db.execute("ALTER TABLE incidents ADD COLUMN paused_cases TEXT NOT NULL DEFAULT '[]'")
            if db.execute("SELECT 1 FROM workflow LIMIT 1").fetchone() is None:
                self._seed(db)
            for case in self._cases(db):
                db.execute("INSERT OR IGNORE INTO facts VALUES (?, 'dispatch_reviewed', 'false', 0, NULL)", (case,))
                db.execute("INSERT OR IGNORE INTO facts VALUES (?, 'verified_source', ?, 0, NULL)", (case, encode(VERIFIED[case])))

    def credential(self, role: str) -> str:
        return next(token for token, allowed in self._credentials.items() if allowed == role)

    def _mode(self, db):
        return db.execute("SELECT mode FROM demo_settings WHERE id=1").fetchone()[0]

    def _cases(self, db):
        return SHARED_CASES if self._mode(db) in {"shared", "counterfactual"} else CASES

    def _capacity(self, db, pool):
        return AWARD if pool == "north" and self._mode(db) in {"shared", "counterfactual"} else POOL_CAPACITY

    def _seed(self, db):
        cases = self._cases(db)
        for case in cases:
            db.execute("INSERT INTO workflow VALUES (?, 0, ?, 0)", (case, secrets.randbits(60)))
            fields = {"score": None, "eligible": None, "reservation": 0, "message": "none", "contact": "Original contact",
                      "dispatch_reviewed": False, "verified_source": VERIFIED[case]}
            if case == "A-104" and self._mode(db) == "counterfactual":
                fields["score_range_validated"] = None
            for field, value in fields.items():
                db.execute("INSERT INTO facts VALUES (?, ?, ?, 0, NULL)", (case, field, encode(value)))
        for pool in sorted(set(cases.values())):
            db.execute("INSERT INTO facts VALUES (?, 'available', ?, 0, NULL)", (pool, encode(self._capacity(db, pool))))
        detail = "A-104 and B-207 share the last 500 North units. C-318 is independent." if "C-318" in cases else "Synthetic applicants and independent pools seeded."
        self._event(db, "system", "all", "session_started", detail)

    def reset(self, mode="standard", *, only_pristine=False):
        if mode not in {"standard", "shared", "counterfactual"}:
            raise Conflict("Unknown demo configuration.")
        with self.transaction() as db:
            if only_pristine and db.execute("SELECT COUNT(*) FROM events").fetchone()[0] != 1:
                raise Conflict("Export or reset the current demo before switching pools.")
            for table in ("dispute_plans", "disputes", "follow_ups", "plans", "incidents", "event_reads", "funding_entries", "source_stops", "facts", "events", "workflow"):
                db.execute(f"DELETE FROM {table}")
            db.execute("UPDATE demo_settings SET mode=? WHERE id=1", (mode,))
            self._seed(db)

    def _fact(self, db, scope: str, field: str) -> dict:
        row = dict(db.execute("SELECT * FROM facts WHERE scope=? AND field=?", (scope, field)).fetchone())
        row["value"] = json.loads(row["value"])
        return row

    def _event(self, db, actor, scope, kind, detail, reads=(), updates=(), *, touch=()) -> int:
        changes = []
        for fact, value in updates:
            if fact["value"] != value or fact["field"] in touch:
                changes.append({"scope": fact["scope"], "field": fact["field"], "before": fact["value"],
                                "after": value, "version": fact["version"] + 1})
        event = db.execute(
            "INSERT INTO events(time_ns, actor, scope, kind, detail, changes) VALUES (?, ?, ?, ?, ?, ?)",
            (now(), actor, scope, kind, detail, encode(changes)),
        ).lastrowid
        db.executemany("INSERT INTO event_reads VALUES (?, ?, ?, ?, ?)", [
            (event, fact["scope"], fact["field"], fact["version"], fact["producer"]) for fact in reads
        ])
        for change in changes:
            db.execute("UPDATE facts SET value=?, version=?, producer=? WHERE scope=? AND field=?",
                       (encode(change["after"]), change["version"], event, change["scope"], change["field"]))
            if change["field"] == "reservation" and change["after"] != change["before"]:
                db.execute("INSERT INTO funding_entries VALUES (?, ?, ?, ?)", (event, change["scope"],
                           self._cases(db)[change["scope"]], change["after"] - change["before"]))
        return event

    def _workflow(self, db, case):
        wf = db.execute("SELECT * FROM workflow WHERE case_id=?", (case,)).fetchone()
        if wf is None:
            raise Conflict("This applicant is outside the current demo.")
        return wf

    def _source_stopped(self, db, case, tool):
        return tool == "extract" and db.execute("SELECT 1 FROM source_stops WHERE case_id=?", (case,)).fetchone() is not None

    def claim(self, credential: str, case: str, tool: str, refresh: bool = False, compact: bool = False) -> Task:
        with self.transaction() as db:
            actor = self._credentials.get(credential)
            if actor != tool or tool not in READS or self._source_stopped(db, case, tool):
                self._event(db, actor or "unknown", case, "write_denied", f"Role cannot request the {tool} tool.")
            else:
                wf = self._workflow(db, case)
                if wf["paused"]:
                    raise Conflict("The workflow is paused for review.")
                step = wf["step"]
                is_next = step < len(STEPS) and STEPS[step] == tool
                is_refresh = refresh and tool == "message" and step == len(STEPS)
                if is_next or is_refresh:
                    reads = tuple(self._fact(db, self._cases(db)[case] if field == "available" else case, field)
                                  for field in READS[tool])
                    return Task(case, tool, wf["epoch"], reads, compact)
                raise Conflict("This tool is not the next task for the application.")
        raise Conflict("The gateway denied the tool request. No business state changed.")

    def _check_versions(self, db, reads):
        return [f"{fact['scope']}.{fact['field']}" for fact in reads
                if self._fact(db, fact["scope"], fact["field"])["version"] != fact["version"]]

    def commit(self, credential: str, task: Task, result, refresh: bool = False) -> int | None:
        with self.transaction() as db:
            actor = self._credentials.get(credential)
            wf = self._workflow(db, task.case)
            if actor != task.tool or self._source_stopped(db, task.case, task.tool):
                self._event(db, actor or "unknown", task.case, "write_denied", "Credential cannot commit this tool.")
                return None
            if wf["paused"] or wf["epoch"] != task.epoch:
                detail = "Permission epoch changed or workflow is paused."
                if refresh and task.tool == "message":
                    detail += " The offer was not marked reviewed for dispatch."
                self._event(db, actor, task.case, "late_write_rejected", detail, task.reads)
                return None
            step = wf["step"]
            is_refresh = refresh and task.tool == "message" and step == len(STEPS)
            if not is_refresh and (step >= len(STEPS) or STEPS[step] != task.tool):
                self._event(db, actor, task.case, "stale_write_rejected", "The workflow has already advanced.", task.reads)
                return None
            if self._check_versions(db, task.reads):
                self._event(db, actor, task.case, "stale_write_rejected", "A read version changed before commit.", task.reads)
                return None
            updates, detail = self._tool_changes(db, task, result, is_refresh)
            kind = "dispatch_reviewed" if is_refresh else task.tool
            event = self._event(db, actor, task.case, kind, detail, task.reads, updates,
                                touch=("reservation",) if kind == "allocate" else ())
            if not is_refresh:
                db.execute("UPDATE workflow SET step=step+1 WHERE case_id=?", (task.case,))
            return event

    def _tool_changes(self, db, task, result, refresh):
        case = task.case
        if task.tool == "extract":
            if not isinstance(result, Extraction) or type(result.score) is not int or not 0 <= result.score <= 100:
                raise Conflict("The extractor must return a score between 0 and 100.")
            detail = f"{result.source} read {result.observed}."
            if result.score != result.observed:
                detail += f" Injected fault changed the proposal to {result.score}."
            return [(self._fact(db, case, "score"), result.score)], detail
        expected = propose(task)
        if type(result) is not type(expected) or result != expected:
            raise Conflict("The worker proposal does not satisfy tool policy.")
        if task.tool == "eligibility":
            return [(self._fact(db, case, "eligible"), result)], f"Eligibility evaluated as {'eligible' if result else 'ineligible'}."
        if task.tool == "allocate":
            remaining = task.value("available") - result + task.value("reservation")
            return [(self._fact(db, case, "reservation"), result),
                    (self._fact(db, self._cases(db)[case], "available"), remaining)], f"Reserved {result} funding units."
        if refresh:
            if task.value("message") != "queued" or result != "queued":
                raise Conflict("Only a queued offer can be marked reviewed for dispatch.")
            return [(self._fact(db, case, "dispatch_reviewed"), True)], "Queued offer marked reviewed for dispatch."
        return [(self._fact(db, case, "message"), result)], f"Offer outbox disposition: {result}."

    def run_case(self, case: str, injected_score: int | None = None, *, through: str = "message", compact: bool = False):
        with self.transaction(write=False) as db:
            step = self._workflow(db, case)["step"]
        for tool in STEPS[step:STEPS.index(through) + 1]:
            token = self.credential(tool)
            task = self.claim(token, case, tool, compact=compact)
            result = self._run_proposal(task, injected_score if tool == "extract" else None)
            if self.commit(token, task, result) is None:
                raise Conflict("The workflow changed while the worker was running.")

    def _impact(self, db, root: int) -> list[int]:
        affected, queue = {root}, deque([root])
        while queue:
            for row in db.execute("""SELECT DISTINCT r.consumer FROM event_reads r
                JOIN events e ON e.id=r.consumer WHERE r.producer=?
                AND e.kind IN ('extract', 'eligibility', 'allocate', 'message', 'dispatch_reviewed', 'dispatch_delivered', 'legacy_delivery')""", (queue.popleft(),)):
                if row[0] not in affected:
                    affected.add(row[0])
                    queue.append(row[0])
        return sorted(affected)

    def detect(self, case: str, contain: bool = True) -> int | None:
        with self.transaction() as db:
            return self._detect(db, case, contain)

    def _detect(self, db, case, contain=True):
        if self._mode(db) == "counterfactual":
            raise Conflict("Use the counterfactual evidence workflow in this scenario.")
        self._workflow(db, case)
        existing = db.execute("SELECT * FROM incidents WHERE case_id=? AND status='open'", (case,)).fetchone()
        if existing:
            if contain and existing["containment"] is None:
                paused_at, paused = self._pause(db, case)
                db.execute("UPDATE incidents SET containment=?, affected=?, paused_cases=? WHERE id=?", (paused_at,
                           encode(self._impact(db, existing["root"])), encode(paused), existing["id"]))
            return existing["id"]
        current = self._fact(db, case, "score")
        evidence = self._fact(db, case, "verified_source")
        if current["value"] is None or type(evidence["value"]) is not int or current["value"] == evidence["value"]:
            return None
        root = current["producer"]
        affected = self._impact(db, root)
        alert = self._event(db, "verifier", case, "mismatch_detected",
                            f"Recorded {current['value']}. Verified reference {evidence['value']}.", (current, evidence))
        containment, paused = self._pause(db, case) if contain else (None, [])
        return db.execute("""INSERT INTO incidents(case_id, root, detection, containment, affected, status, paused_cases)
            VALUES (?, ?, ?, ?, ?, 'open', ?)""", (case, root, alert, containment, encode(affected), encode(paused))).lastrowid

    def _pause(self, db, case):
        cases = self._cases(db)
        paused = [member for member, pool in cases.items() if pool == cases[case]]
        if any(self._workflow(db, member)["paused"] for member in paused):
            raise Conflict("The pool is already contained by an open incident.")
        db.executemany("UPDATE workflow SET paused=1, epoch=epoch+1 WHERE case_id=?", [(member,) for member in paused])
        event = self._event(db, "gateway", case, "contained", "Paused and fenced: " + ", ".join(paused) + ".")
        return event, paused

    def contain_demo(self):
        token = self.credential("message")
        pending = self.claim(token, "A-104", "message", refresh=True)
        proposal = self._run_proposal(pending)
        incident = self.detect("A-104")
        if incident is None:
            raise Conflict("The verifier found no mismatch.")
        self.commit(token, pending, proposal, refresh=True)
        return incident

    def stop_source(self, case):
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO source_stops VALUES (?)", (case,))
            return self._event(db, "gateway", case, "source_stopped", "Source worker alone was stopped for this case.")

    def contact_edit(self, case="A-104"):
        with self.transaction() as db:
            fact = self._fact(db, case, "contact")
            self._event(db, "operator", case, "contact_saved", "Independent contact preference edited.",
                        (fact,), [(fact, "Updated contact")])

    def correct_score(self, case="A-104", *, require_contained=True):
        with self.transaction() as db:
            if self._mode(db) == "counterfactual":
                raise Conflict("Use the counterfactual evidence workflow in this scenario.")
            if require_contained and not self._workflow(db, case)["paused"]:
                raise Conflict("Open a contained incident before recording verified evidence.")
            fact = self._fact(db, case, "score")
            evidence = self._fact(db, case, "verified_source")
            if type(evidence["value"]) is not int:
                raise Conflict("The score requires verified source evidence.")
            self._event(db, "operator", case, "human_correction", "Operator saved the score from the verified reference.",
                        (fact, evidence), [(fact, evidence["value"])])

    def set_demo_evidence(self, case, status):
        values = {"verified": VERIFIED.get(case), "missing": None, "ambiguous": "ambiguous"}
        if status not in values:
            raise Conflict("Unknown evidence state.")
        with self.transaction() as db:
            self._workflow(db, case)
            if self._mode(db) == "counterfactual":
                raise Conflict("Use the counterfactual evidence workflow in this scenario.")
            fact = self._fact(db, case, "verified_source")
            self._event(db, "operator", case, "evidence_updated", f"Source evidence: {status}.", (fact,), [(fact, values[status])])

    def dispatch(self, case):
        with self.transaction() as db:
            wf = self._workflow(db, case)
            score, evidence, message = [self._fact(db, case, key) for key in ("score", "verified_source", "message")]
            reads = (score, evidence, message)
            if wf["paused"]:
                return {"status": "contained"}
            if message["value"] == "delivered":
                return {"status": "delivered"}
            if message["value"] != "queued":
                raise Conflict("This applicant has no queued offer.")
            if type(evidence["value"]) is not int:
                reason = "missing" if evidence["value"] is None else "ambiguous"
                self._event(db, "verifier", case, "dispatch_held", f"Source evidence is {reason}. Operator review required.", reads)
                return {"status": "held", "reason": reason}
            if score["value"] != evidence["value"]:
                self._event(db, "verifier", case, "dispatch_held", "Score mismatch blocked delivery.", reads)
                return {"status": "contained", "incident_id": self._detect(db, case)}
            self._event(db, "dispatcher", case, "dispatch_delivered", "Verified offer delivered in the simulator.", reads,
                        [(message, "delivered")])
            return {"status": "delivered"}

    def record_legacy_delivery(self):
        with self.transaction() as db:
            if self._mode(db) == "counterfactual":
                raise Conflict("Historical delivery imports belong to the delivered-offer scenario.")
            case = "A-104"
            message = self._fact(db, case, "message")
            if self._workflow(db, case)["paused"] or message["value"] != "queued":
                raise Conflict("The legacy fixture requires an uncontained queued offer.")
            self._event(db, "fixture", case, "legacy_delivery", "Imported fictional delivery that happened before the dispatch gate.",
                        (message,), [(message, "delivered")])

    def resolve_follow_up(self, incident_id, case):
        with self.transaction() as db:
            item = db.execute("SELECT * FROM follow_ups WHERE incident_id=? AND case_id=?", (incident_id, case)).fetchone()
            if item is None:
                raise Conflict("There is no corrective action for this applicant.")
            if item["status"] == "resolved":
                return {"status": "resolved", "event_id": item["resolved_event"]}
            message = self._fact(db, case, "message")
            event = self._event(db, "operator", case, "follow_up_resolved", "Corrective offer notice recorded in the simulator.", (message,))
            db.execute("UPDATE follow_ups SET status='resolved', resolved_event=? WHERE incident_id=? AND case_id=?",
                       (event, incident_id, case))
            if not db.execute("SELECT 1 FROM follow_ups WHERE incident_id=? AND status='open'", (incident_id,)).fetchone():
                db.execute("UPDATE incidents SET status='resolved' WHERE id=?", (incident_id,))
            return {"status": "resolved", "event_id": event}

    def _incident(self, db, incident_id):
        row = db.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()
        if row is None:
            raise Conflict("Incident does not exist in this session.")
        return row

    def _repair(self, db, incident):
        source = incident["case_id"]
        pool = self._cases(db)[source]
        affected = set(json.loads(incident["affected"]))
        ordered = list(dict.fromkeys(row["scope"] for row in db.execute(
            "SELECT id, scope FROM events WHERE kind='allocate' ORDER BY id") if row["id"] in affected))
        if source not in ordered:
            ordered.append(source)
        fields = ("score", "verified_source", "eligible", "reservation", "message", "dispatch_reviewed")
        members = [case for case, case_pool in self._cases(db).items() if case_pool == pool]
        if any(case not in members for case in ordered):
            raise Conflict("An affected workflow is outside the supported funding pool.")
        facts = {(case, key): self._fact(db, case, key) for case in ordered for key in fields}
        for case in members:
            if case not in ordered:
                facts[case, "reservation"] = self._fact(db, case, "reservation")
        facts[pool, "available"] = self._fact(db, pool, "available")
        current = {key: fact["value"] for key, fact in facts.items()}
        projected = current.copy()
        reserved = sum(current[case, "reservation"] for case in members)
        available = current[pool, "available"] + sum(current[case, "reservation"] for case in ordered)
        follow_up = []
        for case in ordered:
            verified = current[case, "verified_source"]
            if type(verified) is not int or (case != source and current[case, "score"] != verified):
                raise Conflict(f"Verify source evidence for {case} before rehearsing.")
            eligible = evaluate(verified)
            award = AWARD if eligible and available >= AWARD else 0
            available -= award
            message = current[case, "message"]
            desired = offer_status(eligible, award)
            if message == "delivered" and desired == "none":
                follow_up.append({"case_id": case, "action": "Record a corrective offer notice."})
            elif message != "delivered":
                if desired == "queued":
                    message = "queued"
                elif message == "queued":
                    message = "cancelled"
            projected.update({(case, "score"): verified, (case, "eligible"): eligible, (case, "reservation"): award,
                              (case, "message"): message, (case, "dispatch_reviewed"): current[case, "dispatch_reviewed"] and message == "queued"})
        projected[pool, "available"] = available
        ledger = db.execute("SELECT COALESCE(SUM(delta), 0) FROM funding_entries WHERE pool=?", (pool,)).fetchone()[0]
        operations = [{"scope": scope, "field": field, "before": current[scope, field], "after": value,
                       "version": facts[scope, field]["version"]} for (scope, field), value in projected.items()
                      if value != current[scope, field]]
        capacity = self._capacity(db, pool)
        checks = {
            "Funding conserved": available >= 0 and reserved + current[pool, "available"] == capacity
                and available + sum(projected[case, "reservation"] for case in members) == capacity,
            "Reservation reconciles to ledger": ledger == reserved,
            "Reservation matches eligibility": all(projected[case, "eligible"] or projected[case, "reservation"] == 0 for case in ordered),
            "Outbox state reviewed": all(projected[case, "message"] in {"none", "queued", "cancelled", "delivered"} for case in ordered),
            "Independent facts outside write set": all(op["scope"] in ordered or (op["scope"], op["field"]) == (pool, "available")
                                                       for op in operations),
        }
        if not all(checks.values()):
            raise Conflict("Rehearsal failed a business invariant.")
        return {"operations": operations, "reads": list(facts.values()), "checks": checks, "follow_up": follow_up,
                "repaired_cases": ordered}

    def preview(self, incident_id: int) -> dict:
        with self.transaction() as db:
            if self._mode(db) == "counterfactual":
                raise Conflict("Use the counterfactual planner in this scenario.")
            incident = self._incident(db, incident_id)
            if incident["status"] != "open" or incident["containment"] is None:
                raise Conflict("Only a contained incident can be rehearsed.")
            case = incident["case_id"]
            plan = {"id": secrets.token_hex(8), "incident_id": incident_id, **self._repair(db, incident)}
            db.execute("UPDATE plans SET status='superseded' WHERE incident_id=? AND status='ready'", (incident_id,))
            db.execute("INSERT INTO plans VALUES (?, ?, ?, 'ready', NULL)", (plan["id"], incident_id, encode(plan)))
            self._event(db, "planner", case, "rehearsed", f"Checked {len(plan['operations'])} changes in isolated state.", plan["reads"])
            return plan

    def apply(self, plan_id: str) -> dict:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
            if row is None:
                raise Conflict("Repair plan does not exist in this session.")
            if row["status"] == "applied":
                return json.loads(row["receipt"])
            if row["status"] != "ready":
                raise Conflict("This plan is no longer active. Rehearse a fresh plan.")
            plan = json.loads(row["details"])
            incident = self._incident(db, row["incident_id"])
            case = incident["case_id"]
            changed = self._check_versions(db, plan["reads"]) if "repaired_cases" in plan else ["rehearsal format"]
            if changed:
                db.execute("UPDATE plans SET status='stale' WHERE id=?", (plan_id,))
                self._event(db, "gateway", case, "stale_plan_rejected", "Changed since rehearsal: " + ", ".join(changed))
                return {"status": "stale", "changed": changed}
            paused_cases = json.loads(incident["paused_cases"]) or [case]
            if incident["status"] != "open" or not all(self._workflow(db, member)["paused"] for member in paused_cases):
                raise Conflict("The incident is no longer contained and open.")
            read_map = {(fact["scope"], fact["field"]): fact for fact in plan["reads"]}
            updates = [(read_map[(op["scope"], op["field"])], op["after"]) for op in plan["operations"]]
            event_id = self._event(db, "operator", case, "repair_applied", "Approved repair committed atomically.", plan["reads"], updates)
            status = "follow_up" if plan["follow_up"] else "resolved"
            db.executemany("INSERT INTO follow_ups VALUES (?, ?, ?, 'open', ?, NULL)",
                           [(incident["id"], item["case_id"], item["action"], event_id) for item in plan["follow_up"]])
            db.execute("UPDATE incidents SET status=? WHERE id=?", (status, incident["id"]))
            db.executemany("UPDATE workflow SET step=? WHERE case_id=?", [(len(STEPS), member) for member in plan.get("repaired_cases", [case])])
            db.executemany("UPDATE workflow SET paused=0 WHERE case_id=?", [(member,) for member in paused_cases])
            receipt = {"status": "applied", "case": case, "plan": plan, "event_id": event_id,
                       "incident_status": status}
            db.execute("UPDATE plans SET status='applied', receipt=? WHERE id=?", (encode(receipt), plan_id))
            return receipt

    def state(self, *, include_initial_reads=False) -> dict:
        with self.transaction(write=False) as db:
            return self._state(db, include_initial_reads=include_initial_reads)

    def _state(self, db, *, include_initial_reads=False) -> dict:
        cases = {}
        evidence = {}
        for case, pool in self._cases(db).items():
            wf = self._workflow(db, case)
            facts = {row[0]: self._fact(db, case, row[0])["value"]
                     for row in db.execute("SELECT field FROM facts WHERE scope=? AND field!='verified_source'", (case,))}
            source = self._fact(db, case, "verified_source")["value"]
            evidence[case] = "verified" if type(source) is int else "missing" if source is None else "ambiguous"
            cases[case] = {**facts, "pool": pool, "available": self._fact(db, pool, "available")["value"],
                           "verified": source if type(source) is int else None, "step": wf["step"], "paused": bool(wf["paused"])}
        events = [{**dict(row), "time_ns": str(row["time_ns"]), "changes": json.loads(row["changes"])}
                  for row in db.execute("SELECT * FROM events ORDER BY id")]
        reads = [dict(row) for row in db.execute("SELECT * FROM event_reads ORDER BY consumer, producer, field")]
        edges = reads if include_initial_reads else [read for read in reads if read["producer"] is not None]
        incident = db.execute("SELECT * FROM incidents ORDER BY id DESC LIMIT 1").fetchone()
        if incident:
            incident = {**dict(incident), "affected": json.loads(incident["affected"]), "paused_cases": json.loads(incident["paused_cases"])}
        plan = db.execute("SELECT * FROM plans WHERE incident_id=? ORDER BY rowid DESC LIMIT 1",
                          (incident["id"],)).fetchone() if incident else None
        plan = {**json.loads(plan["details"]), "status": plan["status"]} if plan else None
        ledger = [dict(row) for row in db.execute("SELECT * FROM funding_entries ORDER BY event_id")]
        follow_ups = [dict(row) for row in db.execute("SELECT * FROM follow_ups ORDER BY incident_id, case_id")]
        return {"mode": self._mode(db), "cases": cases, "evidence": evidence, "events": events, "edges": edges,
                "incident": incident, "plan": plan, "ledger": ledger, "follow_ups": follow_ups}

    def receipt(self) -> dict:
        state = self.state(include_initial_reads=True)
        incident = state["incident"]
        if incident is None:
            raise Conflict("There is no incident to export.")
        return {"version": 2, "incident": incident, "plan": state["plan"], "events": state["events"],
                "dependencies": state["edges"], "verified_reference": state["cases"][incident["case_id"]]["verified"],
                "case_state": state["cases"], "funding_ledger": state["ledger"],
                "follow_ups": [item for item in state["follow_ups"] if item["incident_id"] == incident["id"]]}
