"""Integrate the counterfactual planner with incident fencing and the write gateway."""

import hmac
import json
import secrets

from .core import Conflict, encode
from .counterfactual import build_plan
from .recovery_contract import FIELDS, POLICY, digest
from .verify import VerificationError, validate


DEMO_ASSERTIONS = [{"id": "registrar", "value": 68}, {"id": "exam_office", "value": 86}]


class DisputeService:
    def __init__(self, gateway):
        self.gateway = gateway

    def begin(self):
        gw = self.gateway
        with gw.transaction() as db:
            if gw._mode(db) != "counterfactual":
                raise Conflict("Set up the disputed-evidence scenario first.")
            existing = db.execute("SELECT incident_id FROM disputes").fetchone()
            if existing:
                return {"incident_id": existing[0]}
            score = gw._fact(db, "A-104", "score")
            if score["value"] != 98 or any(gw._workflow(db, case)["step"] != 4 for case in POLICY["priority"]):
                raise Conflict("Run both North applicants before opening the evidence dispute.")
            root = score["producer"]
            affected = gw._impact(db, root)
            evidence = gw._fact(db, "A-104", "verified_source")
            alert = gw._event(db, "verifier", "A-104", "dispute_opened", "Registrar reports 68. Exam office reports 86. The score is disputed.",
                              (score, evidence), [(evidence, "ambiguous")])
            containment, cases = gw._pause(db, "A-104")
            incident = db.execute("""INSERT INTO incidents(case_id, root, detection, containment, affected, status, paused_cases)
                VALUES ('A-104', ?, ?, ?, ?, 'open', ?)""", (root, alert, containment, encode(affected), encode(cases))).lastrowid
            db.execute("INSERT INTO disputes VALUES (?, 1, ?, NULL, 1)", (incident, encode(DEMO_ASSERTIONS)))
            return {"incident_id": incident}

    def _dispute(self, db, incident_id):
        row = db.execute("SELECT * FROM disputes WHERE incident_id=?", (incident_id,)).fetchone()
        if row is None:
            raise Conflict("This incident has no counterfactual evidence register.")
        return row

    def _open(self, db, incident_id):
        incident = self.gateway._incident(db, incident_id)
        if incident["status"] != "open":
            raise Conflict("This evidence dispute is closed.")
        return self._dispute(db, incident_id)

    def _snapshot(self, db, incident_id):
        gw = self.gateway
        dispute = self._open(db, incident_id)
        epochs = {}
        for case in POLICY["priority"]:
            workflow = gw._workflow(db, case)
            if not workflow["paused"]:
                raise Conflict("The North pool must remain fenced during this incident.")
            epochs[case] = workflow["epoch"]
        facts = {f"{scope}.{field}": gw._fact(db, scope, field) for scope, fields in FIELDS.items() for field in fields}
        ledger = db.execute("SELECT COALESCE(SUM(delta), 0) FROM funding_entries WHERE pool='north'").fetchone()[0]
        return {"incident_id": incident_id, "policy": POLICY, "epochs": epochs, "facts": facts, "ledger_total": ledger,
                "evidence": {"revision": dispute["revision"], "assertions": json.loads(dispute["assertions"]),
                             "selected": dispute["selected"], "coverage": bool(dispute["coverage"])}}

    def change_evidence(self, incident_id, change):
        if change not in {"recheck", "unavailable", "complete"}:
            raise Conflict("Unknown evidence change.")
        gw = self.gateway
        with gw.transaction() as db:
            dispute = self._open(db, incident_id)
            if dispute["selected"] is not None:
                raise Conflict("The authoritative source has already been selected.")
            if change == "recheck":
                coverage = dispute["coverage"]
            else:
                coverage = int(change == "complete")
            db.execute("UPDATE disputes SET revision=revision+1, coverage=? WHERE incident_id=?", (coverage, incident_id))
            gw._event(db, "operator", "A-104", "dispute_revision", f"Evidence packet revised ({change}).")

    def choose_source(self, incident_id, source):
        gw = self.gateway
        with gw.transaction() as db:
            dispute = self._open(db, incident_id)
            if dispute["selected"] == source:
                return {"source": source}
            if dispute["selected"] is not None or not dispute["coverage"]:
                raise Conflict("The source cannot be selected with the current evidence state.")
            sources = {item["id"]: item["value"] for item in json.loads(dispute["assertions"])}
            if source not in sources:
                raise Conflict("Select a source in the evidence packet.")
            fact = gw._fact(db, "A-104", "verified_source")
            db.execute("UPDATE disputes SET selected=?, revision=revision+1 WHERE incident_id=?", (source, incident_id))
            gw._event(db, "operator", "A-104", "dispute_source_selected", f"Verified {source}: score {sources[source]}.",
                      (fact,), [(fact, sources[source])])
            return {"source": source}

    def analyze(self, incident_id):
        gw = self.gateway
        with gw.transaction(write=False) as db:
            snapshot = self._snapshot(db, incident_id)
        try:
            envelope = build_plan(snapshot)
            validate(envelope)
        except VerificationError as exc:
            raise Conflict(f"Hold for review. {exc}") from exc
        plan_id = secrets.token_hex(8)
        plan_digest = digest(envelope)
        with gw.transaction() as db:
            if snapshot != self._snapshot(db, incident_id):
                raise Conflict("Inputs changed during analysis. Rehearse a fresh plan.")
            db.execute("UPDATE dispute_plans SET status='superseded' WHERE incident_id=? AND status='ready'", (incident_id,))
            status = "review" if envelope["kind"] == "review" or (envelope["kind"] == "prefix" and not envelope["operations"]) else "ready"
            db.execute("INSERT INTO dispute_plans VALUES (?, ?, ?, ?, ?, NULL)", (plan_id, incident_id, encode(envelope), plan_digest, status))
            gw._event(db, "checker", "A-104", "dispute_checked", f"Checked {len(envelope['worlds'])} branches and {len(envelope['operations'])} operations.",
                      tuple(snapshot["facts"].values()))
        return self.plan(plan_id)

    def _plan(self, db, plan_id):
        row = db.execute("SELECT * FROM dispute_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            raise Conflict("The counterfactual plan does not exist in this session.")
        return {**dict(row), "envelope": json.loads(row["envelope"])}

    def plan(self, plan_id):
        with self.gateway.transaction(write=False) as db:
            return self._plan(db, plan_id)

    def approve(self, plan_id, approved_digest):
        plan = self.plan(plan_id)
        if not hmac.compare_digest(plan["digest"], approved_digest):
            raise Conflict("Approval digest does not match the checked plan.")
        envelope = plan["envelope"]
        if not hmac.compare_digest(digest(envelope), approved_digest):
            raise Conflict("The recorded plan does not match the approval.")
        try:
            validate(envelope)
        except VerificationError as exc:
            raise Conflict(f"The independent checker rejected this plan. {exc}") from exc

        gw = self.gateway
        with gw.transaction() as db:
            current = self._plan(db, plan_id)
            if current["status"] == "applied":
                return current
            if current["status"] != "ready" or current["digest"] != approved_digest:
                raise Conflict("This plan is no longer ready. Rehearse a fresh plan.")
            incident_id = current["incident_id"]
            snapshot = envelope["snapshot"]
            if snapshot != self._snapshot(db, incident_id):
                db.execute("UPDATE dispute_plans SET status='stale' WHERE id=?", (plan_id,))
                gw._event(db, "gateway", "A-104", "dispute_stale", "Approval rejected because its evidence or state version changed.")
                return self._plan(db, plan_id)
            reads = snapshot["facts"]
            updates = [(reads[op["key"]], op["after"]) for op in envelope["operations"]]
            kind = "dispute_repaired" if envelope["kind"] == "repair" else "dispute_prefix_applied"
            event = gw._event(db, "operator", "A-104", kind, "Approved checked operations committed.", tuple(reads.values()), updates)
            if kind == "dispute_repaired":
                db.execute("UPDATE incidents SET status='resolved' WHERE id=?", (incident_id,))
                db.executemany("UPDATE workflow SET paused=0, epoch=epoch+1 WHERE case_id=?", [(case,) for case in POLICY["priority"]])
            db.execute("UPDATE dispute_plans SET status='applied', commit_event=? WHERE id=?", (event, plan_id))
            return self._plan(db, plan_id)

    def view(self):
        with self.gateway.transaction(write=False) as db:
            return self._view(db)

    def _view(self, db):
        row = db.execute("SELECT * FROM disputes").fetchone()
        if row is None:
            return None
        plans = [dict(plan) for plan in db.execute("SELECT id, status, commit_event FROM dispute_plans ORDER BY rowid DESC")]
        return {"incident_id": row["incident_id"], "assertions": json.loads(row["assertions"]), "revision": row["revision"],
                "selected": row["selected"], "coverage": bool(row["coverage"]), "plans": plans,
                "latest": self._plan(db, plans[0]["id"]) if plans else None}
