# AFTERSHOCK

**SEED Hackathon 2026 · The Age of Autonomy · The Kill Switch**

AFTERSHOCK is a prototype kill switch and selective recovery gateway for AI agents. If one agent makes a bad change in a shared system, stopping it prevents new damage. AFTERSHOCK also records who made the change and lets an operator reverse specific actions while preserving healthy work.

**[Open the website](https://aftershock-kill-switch.onrender.com/)** · [Try the live demo](https://aftershock-kill-switch.onrender.com/demo) · [Open the Incident Console](https://aftershock-kill-switch.onrender.com/console/)

[Workflow](https://aftershock-kill-switch.onrender.com/workflow) · [Architecture](https://aftershock-kill-switch.onrender.com/architecture) · [Documentation and evidence](https://aftershock-kill-switch.onrender.com/docs)

## What it does

- **Trace changes.** See the agent, action, affected records, and versions in the audit history.
- **Contain an incident.** The gateway can quarantine an agent when a supported policy check fires. An operator can also flag an attributed bad action.
- **Review and apply a selective rollback.** Preview the effects to reverse. The gateway checks that the preview is current before applying it and records a receipt.
- **Verify healthy work and release the agent.** In the live demo, the gateway reverses a faulty 250-unit reservation, preserves the backup agent's original 120-unit reservation, and verifies that the released agent can write again.

The public demo uses synthetic data. The prototype supports versioned contact records, funding reservations, and a simulated message queue. Effects sent to real external providers and the organizers' sealed workload require separate verification.

## Try it in a browser

1. Open the **live demo** and choose **Start live demo**. Follow the buttons through quarantine, rollback, and release.
2. Open the **Incident Console** for seven admissions scenarios. For the default **Score cascade** scenario, choose **Run bad-score cascade** and follow the controls. The completed run offers an incident receipt.
3. See the [FAQ](https://aftershock-kill-switch.onrender.com/#faq) for setup and access questions. The free host can take about a minute to wake after inactivity. Public demo state is temporary.

## Connect an MCP client

1. Add the [public MCP endpoint](https://aftershock-kill-switch.onrender.com/mcp) to an MCP-compatible client and select **Streamable HTTP**. The endpoint requires no API key or token.
2. If the client accepts an `mcpServers` JSON configuration, copy the `aftershock` entry from the [sample-format configuration](submission/AFTERSHOCK_MCP_Config.json).
3. Use the [assistant walkthrough](SUBMISSION.md#ai-assistant-prompt-for-the-public-preflight) to create a fresh synthetic workspace and verify attribution, quarantine, selective rollback, and release.

## Run locally

Install [Python 3.12](https://www.python.org/downloads/) and [Git](https://git-scm.com/downloads). Run these commands in a terminal:

```text
git clone https://github.com/Mukesh-Cse/aftershock.git
cd aftershock
python -m venv .venv
```

Activate the environment on Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

On macOS or Linux:

```bash
source .venv/bin/activate
```

If PowerShell blocks activation, use `.\.venv\Scripts\python.exe` in place of `python` in the commands below.

Install the browser and MCP dependencies, then run the original Incident Console:

```text
python -m pip install -r requirements-mcp.txt
python -m aftershock --fixture-text
```

Open [the local console](http://127.0.0.1:8765/). The command uses built-in text fixtures so you can run the demo without OCR. Stop the server with **Ctrl+C**. Add `--port 8766` if port 8765 is already in use.

### Run the MCP walkthrough locally

With the same dependencies, start the MCP server in another terminal. Activate the same environment there first.

```text
python -m aftershock.mcp_server
```

Open [the local walkthrough](http://127.0.0.1:8768/demo). An MCP client can connect to `http://127.0.0.1:8768/mcp` via **Streamable HTTP**. Use `https://aftershock-kill-switch.onrender.com/mcp` for the public service. The [connection guide](SUBMISSION.md) includes an assistant prompt and hosted setup instructions.

For the separate authenticated gateway, start `python -m aftershock.external_gateway serve`. The [judge handoff](JUDGE.md) and [engineering guide](docs/engineering.md) explain how to provision agent tokens and use the example clients.

## Verify the project

Run the regression tests from the repository root:

```text
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

With the local MCP server running, run the end-to-end check in a second terminal:

```text
python examples/seed_mcp_check.py http://127.0.0.1:8768/mcp
```

GitHub Actions runs both checks. The [public MCP verification](evidence/seed-mcp-public-evidence.json) exercised all 11 advertised tools in 17 calls. It verified that the pool returned to 880 units, the backup agent kept its original reservation, and the released agent could make a new write. The [published evidence](evidence/) also includes an AI assistant walkthrough and a synthetic finale rehearsal. The [finale runbook](FINALE.md) explains how to reproduce the presenter demo and offline replay.

## Tech stack and repository layout

| Area | Technology or files |
| --- | --- |
| Website and demos | HTML, CSS, and vanilla JavaScript in `aftershock/web/`. The page uses the bundled test data and benchmark assets. |
| Application | Python, FastAPI, and Uvicorn. `aftershock/server.py` runs the admissions console. |
| Agent gateway | `aftershock/external_gateway.py` handles authenticated agent requests. The monitoring, recovery, and tool modules are beside it. |
| MCP and hosted pages | `aftershock/mcp_server.py` exposes the MCP interface and serves the homepage and walkthrough. `aftershock/public_console.py` isolates hosted console sessions. |
| Storage and inputs | SQLite for state, audit history, and receipts. `aftershock/fixtures/` contains the synthetic transcript inputs. Local runtime data goes in `.aftershock/`. |
| Verification and deployment | `tests/` contains pytest checks. `examples/` contains clients and judge fixtures. `.github/workflows/verify.yml` runs CI, and `render.yaml` describes hosting. |
| Documents and evidence | `docs/` contains the engineering guide and historical audits. `evidence/` contains published checks. `submission/` contains the configuration, specification, and demo materials. |

[Engineering guide](docs/engineering.md) · [Historical audit](docs/audit.md) · [Audit recheck](docs/audit_recheck.md) · [Submission checklist](SUBMISSION.md)

## Team

| Team member | Proposed presentation role |
| --- | --- |
| Mukesh Gangalapuram | Gateway and selective rollback |
| Sumwith Krishna Marla | Admissions workflow and conflict handling |
| Anjum Kalpi | Public MCP demo and verification |
