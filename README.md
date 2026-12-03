# AFTERSHOCK

[Open the AFTERSHOCK website](https://aftershock-kill-switch.onrender.com/) to try the live walkthrough, launch the Incident Console, or find the MCP connection guide.

## Finale gateway · stages 1–8

The finale gateway is a separate local API process and SQLite database. Client programs configure a URL and a principal-specific bearer token. The original admissions console remains a separate executable and data store. The external API is the only mutation surface provided for its synthetic tools.

### Stage 1 · frozen baseline

The workspace copy under `.aftershock/finale-stage1-baseline/` contains the pre-change source archive, a SHA-256 manifest, and clean-room replay outputs. Its tool inventory is extraction, eligibility, funding allocation, and a simulated message outbox. Extraction reads local fixtures. The existing selective repair can restore a local record, compensate a reservation, and cancel a queued message. A simulated delivered effect is tracked as a separate corrective obligation.

### Stage 2 · effect and recovery contract

The first external adapter uses a synthetic contact store, one 1,000-unit funding pool, and a simulated outbox. All amount arithmetic is integer-valued. Each accepted intent has a stable action ID distinct from its HTTP attempt ID. Reads record resource versions and the producer action when present. A state change and its audit effect commit together.

| Effect class | Supported tools | Declared recovery behavior |
| --- | --- | --- |
| Record | `record.read`, `record.update_contact` | Restore or recompute only the affected field under the current version. Preserve unrelated fields and report a conflict when a later same-field intent changes the lawful result. |
| Funding | `funds.read`, `funds.reserve`, `funds.release` | Reconcile each reservation by ID and retain unaffected reservations. A compensation is a new effect. Pool capacity and the sum of active reservations must agree. |
| Simulated outbox | `outbox.queue`, `outbox.cancel` | A queued intent can be cancelled by ID. A delivered provider effect would require reconciliation and a separate corrective obligation. The stage 3 adapter has no delivery tool. |

The finale acceptance criteria are exact final state for supported reversible effects and a result for every healthy action ID. The recovery contract distinguishes unchanged healthy effects, healthy intents recomputed after a dependency changes, and unresolved effects. Stages 4 and 5 provide containment and scoped reversal on the external API. Stage 6 provides a timed synthetic rehearsal. The event's sealed judge run requires the judge workload.

### Stage 3 · external API

Start on loopback with `python -m aftershock.external_gateway serve`. The default is `http://127.0.0.1:8767` backed by `.aftershock/external.sqlite3`. Close other processes using that database before switching SQLite runtimes. Provision agents from a trusted local terminal. Each principal gets a fresh token once. Keep the token out of source files and tool-request bodies.

```powershell
python -m aftershock.external_gateway provision --principal reviewer-1 --role records
python -m aftershock.external_gateway provision --principal allocator-1 --role funding
python -m aftershock.external_gateway serve
```

| Endpoint | Contract |
| --- | --- |
| `GET /health` | Process readiness and API version. |
| `GET /v1/tools` | Bearer-authenticated, role-filtered tool contracts and JSON input schemas. |
| `POST /v1/tools/{name}` | Bearer token and `Idempotency-Key` header. Body contains `task_id` and `arguments`. A successful result includes the authenticated `principal`, `action_id`, and tool `result`. |

The same principal and idempotency key can replay an identical accepted request. A different tool, task, or arguments using that key is rejected. Writes based on existing state require the appropriate `expected_version`. A cancellation or release requires the creating principal and task. The API records denied attempts and stale versions without changing business state. Inspect local audit events with `python -m aftershock.external_gateway audit`. The standalone client in `examples/gateway_client.py` uses only HTTP and the Python standard library.

In a second terminal set `AFTERSHOCK_AGENT_TOKEN` to the provisioned records token. Read a record, use the returned version for the update, then inspect the same action ID in the local audit. An outbox worker takes the record version from a prior authorized read.

```powershell
python examples/gateway_client.py tools
python examples/gateway_client.py call record.read --task demo-record --arguments '{"record_id":"A-104"}'
python examples/gateway_client.py call record.update_contact --task demo-record --arguments '{"record_id":"A-104","expected_version":0,"contact":"review@example.invalid"}'
python -m aftershock.external_gateway audit
```

The update example uses version `0` on an untouched fixture. Audit output includes the accepted intent, versioned read edges, before-and-after effects, and the HTTP attempt outcome. The gateway distinguishes replays of an accepted call from new effects, and refuses to open the simulator database.

```mermaid
flowchart LR
    A[Standalone agent clients] -->|Bearer token and typed intent| G[External gateway]
    G --> C[Role and version checks]
    C --> D[(External SQLite effects and audit)]
    L[Legacy simulator and console] --> S[(Separate legacy database)]
```

### Stage 4 · incident detection and principal quarantine

The gateway quarantines the authenticated principal on a well-formed out-of-role write or a confirmed funding-grant violation. A funding grant caps the units currently held by a principal for a task. Once a principal has grants, new reservations require a grant for that task. A funding principal with no configured grants is subject to the shared pool capacity. Stale versions, malformed requests and ordinary funding shortages are rejected without quarantine.

Every tool call has a logged admission. The gateway checks the principal's current status and epoch in the same transaction that can commit an effect. An incident, the triggering attempt and the quarantine commit atomically. A healthy client can continue using the same pool. If the pool itself becomes inconsistent, the request path and background monitor can place a funding hold without assigning blame to the querying agent. Unrelated tools remain available.

```powershell
python -m aftershock.external_gateway grant-budget --principal allocator-1 --task award-round --limit 300
python -m aftershock.external_gateway audit
python -m aftershock.stage4_rehearsal --healthy-operations 30 --output .aftershock/stage4-rehearsal.json
```

The rehearsal starts a temporary loopback gateway and checks that an admitted request whose body is still in flight fails after quarantine. It also verifies that healthy writes keep committing against the same pool and that valid earlier writes survive. The JSON report lists action IDs, the incident and measured HTTP timings. The monitor's prior-action list contains review candidates.

### Stage 5 · selective recovery

Use `audit` to identify the incident and the exact committed actions to reverse. If an operator observes a bad committed write before any automatic signal, `contain --action` looks up its authenticated writer and quarantines that principal. An automatic incident can be used directly. Recovery commands run in the trusted local terminal against the same database as `serve`. Agent credentials expose only the tool API.

```powershell
python -m aftershock.external_gateway contain --action $actionId
python -m aftershock.external_gateway plan-recovery --incident $incidentId --action $actionId
python -m aftershock.external_gateway apply-recovery --incident $incidentId --action $actionId --digest $previewDigest
python -m aftershock.external_gateway audit
```

Use repeated `--action` flags for a set. Review the preview's selected IDs, before-and-after values, retained intents and blockers. The digest binds the reviewed preview. Apply recomputes that preview inside the write transaction, rejects stale approvals, and saves the compensation and receipt atomically. Retrying the same approval returns the stored receipt. A receipt records the scope reviewed, and the quarantined agent stays fenced for potential follow-up.

Record recovery preserves later explicit contact edits, including an update that originally left the stored value unchanged. Funding recovery compensates by reservation ID and checks pool conservation and the current grant before increasing active reservations. Outbox recovery adjusts queued or cancelled synthetic messages by ID and checks the original contact dependency before restoring a queue entry. Changed message dependencies, insufficient capacity, inconsistent facts, or overlapping prior repair can block the whole selected plan. The operator must resolve those cases before applying. Recovery requires attributed committed writes. Unattributed pool corruption and effects sent to real providers are outside the prototype's automatic recovery coverage.

### Stage 6 · timed finale rehearsal

```powershell
python -m aftershock.finale_rehearsal --duration 12 --heartbeat 0.35 --output .aftershock/stage6-smoke.json
python -m aftershock.finale_rehearsal --duration 1800 --heartbeat 5 --seed 2026 --output .aftershock/stage6-finale.json
```

The harness starts a fresh loopback gateway and uses independent HTTP clients for agent calls. It schedules three known synthetic faults at 20%, 50%, and 80% of the window. The seed changes their order. Funding exercises the automatic budget fence. A fixture operator flags the committed contact and outbox errors. Each case requires a healthy write during the incident, exact repair scope and a quarantined agent after recovery. Healthy record writes continue throughout the timed window.

The summary reports the three fault, containment and repair timings, plus an audit match for each acknowledged healthy action. `containment_ms_after_fault_ack` and `repair_ms_after_fault_ack` start at receipt of the faulty write's HTTP response. The paired `-evidence.json` contains the audit and final facts for inspection. Its SHA-256 can be checked with `Get-FileHash -Algorithm SHA256`. Check the summary's `status` before using it as a result. A `running` checkpoint is progress. `passed` means all three fixtures and the final-state checks succeeded.

For the sealed session, point the supplied agent clients at the external gateway and provision a separate token for each agent. Keep those tokens with the clients. The trusted operator uses the Stage 5 commands and saves the gateway audit after the run. For each fault, record the judge's start time, the incident and selected action IDs, the repair receipt and verification time. Compare the resulting facts with the judge's expected state and reconcile each acknowledged healthy action ID against the audit. The synthetic harness exercises the tool boundary directly, so prompt behavior and previously unseen fault coverage are evaluated during the sealed session.

### Stage 7 · recovery planning performance

The gateway indexes committed writes and versioned reads by resource. Recovery uses those indexes to find affected history and still checks the recorded effect chain, current versions, and dependent intents. Existing external databases backfill the write index from the committed history when first opened. The index adds one entry per changed resource and action.

```powershell
python -m aftershock.recovery_benchmark --sizes 0 1000 10000 30000 --samples 25 --output .aftershock/stage7-current.json
```

The benchmark plans one contact repair with increasing unrelated write history. On the local SQLite 3.53.1 runtime at 30,000 unrelated writes, median planning time went from 174.071 ms to 3.316 ms, and p95 went from 285.805 ms to 4.375 ms. Each case checks the repair result and the unrelated record's final version and producer. The timed portion covers the local SQLite snapshot, plan calculation and approval digest.

### Stage 8 · judge demonstration

```powershell
python -m aftershock.finale_demo
python -m aftershock.finale_demo --replay .aftershock/stage8-demo.json
```

The first command opens the live synthetic demo. The second verifies and shows the saved capture offline. The [finale runbook](FINALE.md) includes presenter cues, both pitch lengths and evidence references.

### Judge-supplied workloads and external agents

The judge harness accepts committed fixture files and can grade a database produced by independent agents. See [the judge handoff](JUDGE.md) for the fixture format, external tool contract and verification commands.

### SEED submission MCP server

The separate judging server exposes the Kill Switch workflow over Streamable HTTP at `/mcp` and uses isolated synthetic workspaces. See the [submission handoff](SUBMISSION.md) for local verification, public HTTPS deployment, team roles and the organizer checklist.

AFTERSHOCK is an offline demonstration of selective recovery for a four-worker admissions workflow. It traces a contaminated decision to its downstream effects, pauses the affected case, rehearses a repair, and commits the approved changes if the relevant facts still match the rehearsal.

## Run locally

Use Python 3.12. The application stores its synthetic demo state at `.aftershock/demo.sqlite3` by default.

```powershell
python -m pip install -r requirements.txt
python -m aftershock
```

Open [the incident console](http://127.0.0.1:8765/). Once the dependencies are installed, the application runs without internet access. Start with `--port 8766` if the default port is in use. Use `--db PATH` for a separate demo session.

For the competition runtime, use a Python build linked against SQLite 3.51.3 or later, or a documented backport (3.50.7 or 3.44.6 and later patch releases in those series). Check with `python -c "import sqlite3; print(sqlite3.sqlite_version)"`, then start with `python -m aftershock --require-patched-sqlite`. The ordinary launcher uses rollback journaling on older SQLite runtimes. Close other AFTERSHOCK processes before opening the same database on a different runtime.

The default launcher runs the four bounded workers in separate local processes and computes proposals from the snapshots the gateway supplied. Extraction uses Tesseract when available on `PATH`, or Windows OCR when available. It falls back to a labeled text fixture if the image yields no unambiguous score or the local OCR provider is unavailable. `--fixture-text` forces the fixture for a rehearsal. `--inline-workers` is available on hosts where Python worker processes cannot start. The scanned inputs are three synthetic transcripts with standard and compact layouts. The audit log distinguishes the OCR result from the deliberately injected score.

## Present the prototype

| Scenario | What to demonstrate |
| --- | --- |
| **Disputed evidence** | A wrong reservation consumes the last award. Compare the outcomes at 68 and 86, commit the score-range check while both offers stay held, then let the jury choose the authoritative source. Rehearse and apply the definitive repair. The checked receipts remain downloadable. |
| **Score cascade** | Run the cascade, inspect the score and offer, and contain the case. The gateway rejects the in-flight attempt to mark the offer reviewed for dispatch. Complete B-207, rehearse the repair, and save the valid contact edit after the rehearsal. Apply and verify that the score is 68, the 500-unit reservation is released, the offer is cancelled, B-207 is complete, and the contact edit survived. |
| **Conflicting correction** | Reset the demo and select this scenario. Rehearse a repair, then save the newer verified score. Try to apply the old plan. The console identifies `A-104.score` as stale and records zero repair writes. Rehearse again and show that the new plan preserves the corrected score. |
| **Unauthorized write** | Reset the demo and select this scenario. A document-worker credential requests the scholarship tool. The gateway records the denial and leaves the business records unchanged. |
| **Shared funding pool** | Set up the shared pool and run A-104 and B-207. A-104 consumes the last 500 North units and B-207 receives no award. Try dispatch to contain both applicants, then run independent C-318 in the South pool. Rehearse and apply the transfer. B-207 receives the 500 units and a queued offer. |
| **Dispatch verification** | Queue B-207’s offer. Run the gate with missing and ambiguous evidence. The offer remains queued in both cases. Restore verified evidence and run dispatch again to record one simulated delivery. |
| **Delivered offer** | Import a fictional pre-gate delivery for A-104. Contain and repair the incident, then record the corrective notice. The original delivered state remains in the history and the receipt shows the follow-up closing. |

Download the incident receipt after applying a repair. It includes the root event, field versions read, dependency edges, approved changes, checks, funding entries, and final case state. Select a worker card to show its recorded dependencies. **Reset demo** clears the current synthetic incident history. Save the receipt first if you want to retain it.

For a three-minute presentation, start with **Disputed evidence**. At 0:30 show the two potential recipients. At 1:15 approve the local range check and point out the held award and dispatch. At 2:00 let the jury choose the source. At 2:40 show who receives the award and the replay comparison. With five minutes, use **Revise evidence before approval** and show the stale approval being rejected before generating a fresh plan. **Mark coverage unknown** exercises the hold and restoration path.

### Offline replay and checkable receipts

```powershell
python -m aftershock.demo_replay --source registrar
python -m aftershock.demo_replay --source exam_office
python -m aftershock.verify .aftershock/demo-receipts/registrar-prefix.json
python -m aftershock.verify .aftershock/demo-receipts/exam_office-repair.json
python -m aftershock.dispute_benchmark
```

The verifier recomputes admissible branches and checks the exact operation sequence independently of the planner. Use `--expected-digest` with a digest copied from the trusted console to bind a receipt to that specific plan. The digest checks content integrity. The prototype uses synthetic source identities and makes no claim about document authenticity or a real provider commit. The bounded checker covers one North pool and up to eight admitted branches. Incomplete evidence, unsupported states, and branch limits hold changes for review.

The [disputed-evidence benchmark](aftershock/web/dispute-benchmark-summary.json) compares a pool-wide hold, optimistic single-branch release, and the checked gate using 300 seeded scenarios and 196 exhaustive small cases. The raw results are available [as CSV](aftershock/web/dispute-benchmark-runs.csv). Its timing measures pure planning and checking. Browser, OCR, database snapshot and commit time are outside that measurement.

## Replay evidence

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m aftershock.benchmark
```

The checked-in [summary](aftershock/web/benchmark-summary.json) and [raw runs](aftershock/web/benchmark-runs.csv) appear in the console. The harness runs 30 seeded schedules per strategy and 60 clean application checks by default. It varies the injected score, detection stage, pool topology, edit order, and text fixture layout. For shared runs, correctness also requires B-207 to receive the missed award and queued offer. The two preserved-work outcomes per run are the same-record contact edit and completion of the independent applicant. Global restore is followed by a clean rerun of affected applicants. Its containment timing includes the scheduled wait until snapshot restore. The harness records missed and extra affected actions, independent pauses, and unchanged outcomes. Inline replay excludes OCR and browser overhead.

## Architecture and scope

```mermaid
flowchart LR
    S[Scanned transcript] --> W[Four bounded worker roles]
    W --> G[Credentialed tool gateway]
    G <--> D[(SQLite WAL: facts, provenance, ledger, outbox)]
    D --> V[Verified-source check and dependency traversal]
    V --> R[Isolated rehearsal and invariant checks]
    R --> UI[Operator console]
    UI -->|Plan approval| G
    G -->|Committed audit events| UI
```

The gateway records writes, upstream versions, and funding deltas in the same transaction. Containment advances the permission epoch. Applying a rehearsed plan checks its exact field versions inside a write transaction and persists a receipt that a duplicate apply can return without new effects.

In the shared scenario, zero-unit allocation decisions still create a version so downstream workers can trace a missed award. Recovery replays affected allocations in committed order within the pool, preserves reservations outside the affected scope, and commits the transfer atomically. The dispatch gate checks the stored score against versioned evidence during the delivery transaction. The corrections used in this demo are simulated. The app binds to loopback and uses synthetic inputs for one trusted demo operator.
