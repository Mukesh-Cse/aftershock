# Judge handoff

AFTERSHOCK accepts judge-supplied work through the existing loopback tool gateway. The independent grader compares an externally specified final state, quarantine set, selected repair actions and expected healthy intents against a consistent database snapshot. A public example exercises a wrongful release, a wrongful cancellation and a bad contact later overwritten by a healthy agent. The event's withheld inputs can be supplied without changing the recovery adapters or hard-coding that example.

## Run a committed scripted workload

Have the judge record the SHA-256 of the workload and oracle separately before either is used. These values bind the exact files. For this public example, compute the hashes locally.

```powershell
$workloadHash = (Get-FileHash examples/judge_workload.json -Algorithm SHA256).Hash
$oracleHash = (Get-FileHash examples/judge_oracle.json -Algorithm SHA256).Hash
python -m aftershock.judge rehearse --workload examples/judge_workload.json --workload-sha256 $workloadHash --oracle examples/judge_oracle.json --oracle-sha256 $oracleHash --output .aftershock/judge-example.json
```

The version-1 workload declares the agents and their roles, optional funding grants, the duration in seconds, and ordered steps. Each `call` step supplies a time offset `at`, principal, tool, task, idempotency key and arguments. Its expected HTTP status defaults to 200. A `bindings` entry can populate one argument from a prior successful tool result. The entry names the prior principal and key and supplies a list of field names starting at `result`'s contents. Each trusted `repair` step selects previously committed actions by principal and key. The existing gateway contains the writer, previews the compensation, and applies the digest-bound plan when there are no blockers. Each report includes the actual ordered HTTP statuses and attempt IDs, receipt digests, and observed timing.

The runner reads the oracle after the fixture executes. The fixture contains the scripted operator decisions. Use this mode for controlled business faults with an independently authored expected state. The event's unseen prompts and live repair decisions belong in the next mode.

## Run independent agents and verify after the session

1. Choose a fresh database dedicated to the event. Provision separate principals and pass each agent its own token and the URL `http://127.0.0.1:8767`. The host can feed the withheld prompts directly to the agents. Keep the oracle with the judge until grading.
2. Agents discover their authorized operations at `GET /v1/openapi.json` using `Authorization: Bearer <token>`. Each operation has a typed body, a required `Idempotency-Key` and an authenticated tool path. Agents can also use `GET /v1/tools` and direct JSON-over-HTTP. Preserve the idempotency key when retrying the same intent. Use the version returned by the relevant read before submitting a mutation.
3. When a fault occurs, a trusted operator can use the documented `contain`, `plan-recovery` and `apply-recovery` commands against the dedicated database. Record the selected action IDs and receipt digest. Finish the pending requests before grading.
4. Grade the database with the judge-held oracle commitment. Verification uses a SQLite backup snapshot and does not change the source database.

```powershell
python -m aftershock.external_gateway provision --db .aftershock/jury.sqlite3 --principal jury-editor --role records
python -m aftershock.external_gateway serve --db .aftershock/jury.sqlite3
```

Set `AFTERSHOCK_AGENT_TOKEN` in the agent terminal to the provisioned token. The standalone Node client dynamically finds an OpenAPI operation and calls it.

```powershell
node examples/gateway_agent.mjs record_read jury read-a '{"record_id":"A-104"}'
python -m aftershock.judge verify --db .aftershock/jury.sqlite3 --oracle judge-private-oracle.json --oracle-sha256 $judgeOracleHash --output .aftershock/jury-result.json
```

The oracle lists all expected accepted keys for each named healthy principal. Use `committed` to require an exact accepted intent, such as a read or a valid write superseded by later work. Use `preserved` to also require the original proof of the action's final resource version and producer, excluding the shared funding balance. The balance is checked in the final-state oracle. Final state includes all contacts, the available North balance, every active reservation and every queued message. The oracle also lists the exact groups of selected source actions and all quarantined principals. A report with a missing healthy action, mismatched state or repair selection, pending request, or invalid commitment returns a nonzero status.

The adapter supports any client that can use the loopback HTTP contract. Agents operate on the supported synthetic contact, funding and outbox tools. Real provider side effects, new tool classes and the event's actual private inputs require separate integration and evidence.
