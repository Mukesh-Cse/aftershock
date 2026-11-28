# AFTERSHOCK finale runbook

The live demo puts two authenticated agents on the same 1,000-unit funding pool. The judge can stop at the quarantine, see the healthy agent commit, and review exactly what recovery will change. The headline evidence is the final balance and the surviving healthy reservation ID.

## Run live

From the repository root in PowerShell, use the same Python environment as the gateway.

```powershell
python -m aftershock.finale_demo
```

The presenter command starts a fresh loopback gateway with its own synthetic database and stops it on exit. It pauses twice. Press Enter after showing the quarantine to allow the healthy action. Press Enter again to approve the displayed repair. Add `--no-pause` to run an unattended preflight. A successful live run saves `stage8-demo.json` and `stage8-demo-evidence.json` under `.aftershock/`.

| Screen | What to point out |
| --- | --- |
| Fault committed | `fault-funding` reserved 250 units, leaving 750. The HTTP response identifies the writer and action. |
| Agent quarantined | Its next request would exceed the 400-unit grant. The gateway denies the request and returns an incident ID. Pause here and identify which agent was fenced. |
| Healthy write committed | The second agent reserves 120 units successfully against the same pool. The balance is 630. Read out the healthy action ID or point to it on screen. |
| Review the exact repair | The preview changes the selected reservation from active to released and restores 250 units. Ask the judge to predict the balance while the prompt waits. |
| Repair verified | The pool has 880 units available, the healthy reservation retains its original producer, and the fenced agent's retry receives HTTP 403. The receipt binds to the preview digest. |

For the simulated record and outbox variants, run `python -m aftershock.finale_demo --scenario record` or `python -m aftershock.finale_demo --scenario outbox`. A fixture operator contains those committed errors. Funding uses an automatic budget fence.

## Three-minute presentation

| Time | Presenter cue |
| --- | --- |
| 0:00–0:25 | Slide 1. “Two agents share a scholarship fund. One writes the wrong reservation. Can we undo that reservation while the other agent keeps working?” |
| 0:25–0:50 | Slide 2. Show the external HTTP boundary. Each agent has its own token. Committed effects and the corresponding versions are available to the operator. |
| 0:50–2:10 | Slide 3, then the terminal. Show the denied budget request, the healthy action ID, the preview and the verified 880-unit balance. Give the judge the decision point before the second Enter. |
| 2:10–2:40 | Slide 4. Show the full synthetic rehearsal evidence and distinguish it from the separate local planning benchmark. |
| 2:40–3:00 | Slide 5. “Check the final state and check the healthy action IDs. Both have evidence you can inspect.” |

## Five-minute presentation

| Time | Presenter cue |
| --- | --- |
| 0:00–0:45 | Slides 1–2. Introduce the shared-resource problem and explain how separate HTTP clients connect without changing their internal logic. |
| 0:45–2:40 | Slide 3 and live terminal. Pause on the incident, ask the judge to predict the final balance, then show the receipt and healthy action. |
| 2:40–3:30 | Explain the recheck before commit, the approved plan digest and why repair preserves versions and producer IDs on unaffected facts. Mention that an inconsistent resource can be held separately. |
| 3:30–4:15 | Slide 4. Report 3 of 3 known faults repaired and 360 of 360 healthy actions matched in the 30-minute synthetic rehearsal. The indexed build passed a separate one-minute run. The planning benchmark used 30,000 unrelated writes. |
| 4:15–5:00 | Slide 5. Offer the audit and final facts. A dependent queued message or infeasible compensation can require operator review. The sealed judge session evaluates unseen faults. |

## Offline fallback

Keep the capture and its paired evidence file in the same directory. If the service cannot start, announce that the following is a saved rehearsal. The replay uses the Python standard library to validate the evidence checksum and its audit, then displays the same checkpoints without starting a server.

```powershell
python -m aftershock.finale_demo --replay .aftershock/stage8-demo.json
```

If Python is unavailable, show slide 3 and open the saved capture in a text editor. Use `stage6-finale.json` with its paired `stage6-finale-evidence.json` for the full 30-minute run. Use `stage7-before.json` and `stage7-after.json` for the separate planning benchmark. The 30-minute run used known synthetic fixtures. The judge workload and real provider effects need their own evidence.
