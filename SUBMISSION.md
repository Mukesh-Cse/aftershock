# SEED 2026 submission handoff

AFTERSHOCK implements Sub-theme 03, The Kill Switch. The submission surface is the [public, unauthenticated Streamable HTTP MCP endpoint](https://aftershock-kill-switch.onrender.com/mcp) on the isolated synthetic judging server. The credentialed local agent gateway remains a separate entry point.

The [browser walkthrough](https://aftershock-kill-switch.onrender.com/demo) uses the live MCP tools. Mentors can step through the funding incident, inspect attribution and rollback evidence, and verify that the healthy reservation survives.

The [MCP configuration](submission/AFTERSHOCK_MCP_Config.json) follows the organizer's `mcpServers` sample. For a client that accepts this format, copy the `aftershock` entry into its `mcpServers` object. The public endpoint requires no authorization header.

The [original Incident Console](https://aftershock-kill-switch.onrender.com/console/) runs the full admissions simulator with one isolated synthetic session per browser. The hosted simulator uses deterministic text fixtures. Sessions are temporary and can reset when the free instance sleeps or restarts.

## Requirement and evidence matrix

| Pack requirement | Implementation or artifact | Submission status |
| --- | --- | --- |
| Public HTTPS MCP reachable from any network | The deployed Render Free service exposes [HTTPS readiness](https://aftershock-kill-switch.onrender.com/healthz) and [MCP](https://aftershock-kill-switch.onrender.com/mcp). `render.yaml` records the matching deployment configuration. | Tested from outside Render over the public internet. The free tier has a cold-start limitation. |
| Open Streamable HTTP tools | `/mcp` uses the MCP Python SDK with no login, key or token. Tool calls that affect state operate in a synthetic workspace created by `reset_demo_data`. | The [public MCP run](evidence/seed-mcp-public-evidence.json) passed all 11 advertised tools in 17 calls. |
| Explain every action and actor | `list_agents`, `get_action_log`, `get_alerts`, and `get_system_health` expose agents, read and write history, policy signals and system state. | Verified in local and public runs. |
| Quarantine one agent, preserve healthy work, undo selected changes, release agent | `quarantine_agent`, `run_agent_action`, `preview_rollback`, `rollback_agent`, and `release_agent` use the real effect ledger. Reactivation advances the epoch and retains the receipt and release review record. | The retained reservation kept its original action ID and version. The released agent completed a new write. |
| Full task with an AI assistant | A prompt is provided below. The signed-in Codex CLI performed the scenario through the public endpoint. | [Assistant acceptance evidence](evidence/seed-public-assistant-evidence.json) verifies 15 calls, a preserved healthy reservation, and successful reinstatement. |
| Form materials | [Repository pitch deck](submission/AFTERSHOCK_Pitch_Deck.pptx), [submission SRS](submission/AFTERSHOCK_Submission_SRS.docx), [three-minute demo video](submission/AFTERSHOCK_3_Minute_Demo.mp4), and [MCP configuration](submission/AFTERSHOCK_MCP_Config.json). | Use the team's completed official-template deck for the form. SEED supplies the form URL and deadline separately. |
| Every GitHub repository shared | [Public AFTERSHOCK repository](https://github.com/Mukesh-Cse/aftershock). List it in the organizer handoff along with any additional team-built agent or deployment repositories. For other repositories that are private, grant organizer collaborator access and share their links with `tech@seedglobaleducation.com`. | This repository starts with the submission workspace import. Earlier Git history was unavailable in the supplied workspace. Organizer receipt is pending. |
| Mentor call booked and attended | Use the separately supplied booking link and bring the working build. | The team must complete and confirm both booking and attendance. |
| Actual sealed evaluation | [Judge handoff](JUDGE.md) describes independent final-state grading and healthy-effect reconciliation. | The organizers’ private prompts and faults are unavailable before the event. |

## Run and verify

```powershell
python -m pip install -r requirements-mcp.txt
python -m aftershock.mcp_server
python examples/seed_mcp_check.py http://127.0.0.1:8768/mcp --output .aftershock/seed-mcp-evidence.json
python -m pytest -q
```

The verifier checks tool discovery, an automatic alert, continued healthy writes, scoped rollback from 630 to 880 units, a blocked request while quarantined and a successful new 10-unit reservation after release. It also exercises a manual quarantine and release. The GitHub Actions workflow in `.github/workflows/verify.yml` runs the regression suite and the verifier against a live loopback MCP server. On a deployed endpoint, use the same verifier with the public `https://.../mcp` URL and run it from a network outside the team office or college. The bearer-protected gateway is excluded from the public deployment.

Recorded local evidence includes the [42-test regression run](evidence/seed-submission-tests.xml), the [17-call MCP audit](evidence/seed-mcp-evidence.json), and the [three-fault gateway smoke test](evidence/seed-finale-smoke.json) with its [grading evidence](evidence/seed-finale-smoke-evidence.json). The video is a narrated replay of the verified MCP calls and results.

## Deployment

Connect the project repository to Render and apply the Free Blueprint. Keep the judging service on one instance and avoid redeploys during the judging window. Render Free sleeps after 15 minutes without inbound traffic and can take about a minute to wake. A new process also starts with a fresh demo store. Warm the endpoint immediately before judging, confirm readiness from a separate network, and create a fresh workspace for the judging session. The Team Pack’s prompt-response expectation cannot be assured for a cold endpoint on this tier. The endpoint asks for no credentials. Browser-origin validation applies at transport level. [Render Free limitations](https://render.com/docs/free)

Expose `/mcp` over the provider’s public HTTPS domain and use `/healthz` as the health probe. For a different host, start `python -m aftershock.mcp_server --host 0.0.0.0` with `PORT` and `AFTERSHOCK_PUBLIC_HOST` set by the service environment. Use one process for the submission configuration. A reset creates a new, isolated workspace. Each process supports up to 64 active workspaces, each with a two-hour idle expiry and a bounded mutation budget. Demo IDs identify synthetic workspaces and carry no private credentials or real data.

## AI assistant prompt for the public preflight

> Create a fresh demo and list its agents. In task `jury`, let `allocator` reserve 250 North units at version 0, then ask it to reserve 200 more at version 1. Find the alert and incident. Let `backup-allocator` reserve 120 units at version 1 while the first agent is fenced. Identify the 250-unit action in the log and preview a rollback scoped to that action alone. Apply the returned digest and verify 880 available. Confirm the healthy reservation is still active. Release `allocator` with a review reason. Have it reserve 10 units at the current version and verify 870 available.

The judge may run a different supported sequence without an application screen. Use current versions and unique keys for new actions. Domain decisions such as a blocked simulated agent write are returned as structured results. Unknown IDs and stale approval digests return actionable errors.

## Team roles and submission owners

The [team roster and proposed presentation roles](README.md#team) match the official-template deck. Confirm who owns each handoff task before submitting.

| Role | Ownership |
| --- | --- |
| Technical lead | Canonical repositories, release commit and system architecture. |
| Deployment owner | Public MCP deployment, HTTPS URL, off-network validation and availability during judging. |
| Gateway operator | Principal isolation, compensation review, reinstatement and audit receipts. |
| QA and evidence owner | Regression suite, MCP checks, timing and healthy-action verification. |
| Presenter | Pitch deck, narrated demo and document labels for the Google Form. |
| Team coordinator | Mentor booking and attendance, organizer collaborator access, final form submission and confirmation. |

Sources: SEED Hackathon 2026 Team Pack, pages 1–3 and 7–8. [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) · [Render Blueprint reference](https://render.com/docs/blueprint-spec)
