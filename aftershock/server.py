"""Local presentation and API entry points."""

import argparse
import multiprocessing
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from contextlib import asynccontextmanager
from enum import Enum
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .core import Conflict, Gateway, journal_mode
from .dispute import DisputeService
from .workers import FIXTURES, STEPS, VERIFIED, propose


WEB = Path(__file__).parent / "web"


class Command(str, Enum):
    reset = "reset"
    cascade = "cascade"
    contain = "contain"
    independent = "independent"
    contact = "contact"
    correction = "correction"
    denied = "denied"
    preview = "preview"
    apply = "apply"
    shared_setup = "shared_setup"
    candidate = "candidate"
    dispatch = "dispatch"
    evidence = "evidence"
    legacy_delivery = "legacy_delivery"
    contain_delivered = "contain_delivered"
    resolve = "resolve"
    dispute_setup = "dispute_setup"
    dispute_begin = "dispute_begin"


class Action(BaseModel):
    command: Command
    incident_id: int | None = Field(default=None, gt=0)
    plan_id: str | None = Field(default=None, max_length=32)
    case: Literal["A-104", "B-207", "C-318"] = "A-104"
    mode: Literal["standard", "shared", "counterfactual"] = "standard"
    evidence: Literal["verified", "missing", "ambiguous"] = "verified"


class Approval(BaseModel):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class EvidenceChange(BaseModel):
    change: Literal["recheck", "unavailable", "complete"]


class SourceChoice(BaseModel):
    source: Literal["registrar", "exam_office"]


def create_app(database: Path, processes: bool = False, scan: bool = False, public_host: str | None = None) -> FastAPI:
    executors = {}

    def run_proposal(task, injected_score=None):
        if processes:
            return executors[task.tool].submit(propose, task, injected_score, scan).result(timeout=20)
        return propose(task, injected_score, scan)

    gateway = Gateway(database, run_proposal)
    dispute = DisputeService(gateway)

    @asynccontextmanager
    async def lifespan(app):
        if processes:
            executors.update({role: ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
                              for role in STEPS})
        try:
            yield
        finally:
            for executor in executors.values():
                executor.shutdown(cancel_futures=True)

    app = FastAPI(title="AFTERSHOCK", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[public_host] if public_host else ["127.0.0.1", "localhost", "testserver"])
    app.mount("/assets", StaticFiles(directory=WEB), name="assets")

    def require_local_origin(request: Request):
        origin = request.headers.get("origin")
        expected = f"https://{public_host}" if public_host else str(request.base_url).rstrip("/")
        if (public_host or origin) and origin != expected:
            raise HTTPException(403, "Cross-origin actions are disabled.")

    def current_state():
        with gateway.transaction(write=False) as db:
            state = gateway._state(db)
            return {**state, "dispute": dispute._view(db) if state["mode"] == "counterfactual" else None}

    @app.exception_handler(Conflict)
    async def conflict_handler(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/transcripts/{case}.png")
    def transcript(case: str):
        if case not in VERIFIED:
            return JSONResponse({"detail": "Unknown synthetic transcript."}, status_code=404)
        return FileResponse(FIXTURES / f"{case}.png", media_type="image/png")

    @app.get("/api/state")
    def state():
        return current_state()

    @app.get("/api/receipt")
    def receipt():
        return JSONResponse(gateway.receipt(), headers={"Content-Disposition": 'attachment; filename="aftershock-incident.json"'})

    def denied_demo():
        try:
            gateway.claim(gateway.credential("extract"), "A-104", "allocate")
        except Conflict:
            return {"status": "denied"}
        raise RuntimeError("The permission check failed to deny the request.")

    actions = {
        Command.cascade: lambda: gateway.run_case("A-104", injected_score=98),
        Command.contain: gateway.contain_demo,
        Command.independent: lambda: gateway.run_case("C-318" if gateway.state()["mode"] in {"shared", "counterfactual"} else "B-207"),
        Command.contact: gateway.contact_edit,
        Command.correction: gateway.correct_score,
        Command.denied: denied_demo,
        Command.shared_setup: lambda: gateway.reset("shared", only_pristine=True),
        Command.candidate: lambda: gateway.run_case("B-207", compact=True),
        Command.legacy_delivery: gateway.record_legacy_delivery,
        Command.contain_delivered: lambda: gateway.detect("A-104"),
        Command.dispute_setup: lambda: gateway.reset("counterfactual", only_pristine=True),
        Command.dispute_begin: dispute.begin,
    }

    @app.post("/api/action")
    def action(body: Action, request: Request):
        require_local_origin(request)
        if body.command == Command.reset:
            result = gateway.reset(body.mode)
        elif body.command == Command.dispatch:
            result = gateway.dispatch(body.case)
        elif body.command == Command.evidence:
            result = gateway.set_demo_evidence(body.case, body.evidence)
        elif body.command == Command.resolve:
            if body.incident_id is None:
                raise Conflict("Choose the incident with the corrective action.")
            result = gateway.resolve_follow_up(body.incident_id, body.case)
        elif body.command == Command.preview:
            if body.incident_id is None:
                raise Conflict("Choose a contained incident before rehearsing.")
            result = gateway.preview(body.incident_id)
        elif body.command == Command.apply:
            if body.plan_id is None:
                raise Conflict("Rehearse a plan before applying it.")
            result = gateway.apply(body.plan_id)
        else:
            result = actions[body.command]()
        return {"result": result, "state": current_state()}

    @app.post("/api/incidents/{incident_id}/analyze")
    def analyze(incident_id: int, request: Request):
        require_local_origin(request)
        return {"result": dispute.analyze(incident_id), "state": current_state()}

    @app.post("/api/incidents/{incident_id}/source")
    def select_source(incident_id: int, body: SourceChoice, request: Request):
        require_local_origin(request)
        return {"result": dispute.choose_source(incident_id, body.source), "state": current_state()}

    @app.post("/api/incidents/{incident_id}/evidence")
    def revise_evidence(incident_id: int, body: EvidenceChange, request: Request):
        require_local_origin(request)
        dispute.change_evidence(incident_id, body.change)
        return {"state": current_state()}

    @app.get("/api/plans/{plan_id}")
    def checked_plan(plan_id: str):
        return dispute.plan(plan_id)

    @app.post("/api/plans/{plan_id}/approve")
    def approve(plan_id: str, body: Approval, request: Request):
        require_local_origin(request)
        return {"result": dispute.approve(plan_id, body.digest), "state": current_state()}

    @app.get("/api/plans/{plan_id}/receipt")
    def verified_receipt(plan_id: str):
        return JSONResponse(dispute.plan(plan_id), headers={"Content-Disposition": 'attachment; filename="aftershock-checked-plan.json"'})

    return app


def main():
    parser = argparse.ArgumentParser(description="Run the AFTERSHOCK incident console on loopback.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=Path(".aftershock") / "demo.sqlite3")
    parser.add_argument("--inline-workers", action="store_true", help="Run bounded worker logic in the gateway process.")
    parser.add_argument("--fixture-text", action="store_true", help="Use the deterministic text fixture for document input.")
    parser.add_argument("--require-patched-sqlite", action="store_true", help="Require a SQLite build with the WAL reset fix.")
    options = parser.parse_args()
    if options.require_patched_sqlite and journal_mode() != "WAL":
        parser.error(f"SQLite {sqlite3.sqlite_version} is outside the accepted WAL fix versions.")
    uvicorn.run(create_app(options.db, processes=not options.inline_workers, scan=not options.fixture_text),
                host="127.0.0.1", port=options.port)
