"""Exercise real loopback clients, an in-flight write, and same-pool continuity."""

import argparse
import http.client
import json
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns, sleep

from .external_gateway import ExternalGateway


def funding_intent(amount, version, task):
    return json.dumps({"task_id": task, "arguments": {"pool_id": "north", "amount": amount, "expected_version": version}}).encode()


def headers(token, key):
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": key, "Content-Type": "application/json"}


def reserve(port, token, key, amount, version, task):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request("POST", "/v1/tools/funds.reserve", funding_intent(amount, version, task), headers(token, key))
        response = connection.getresponse()
        return response.status, json.loads(response.read())


def until(check, description):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        result = check()
        if result:
            return result
        sleep(0.015)
    raise RuntimeError(f"Timed out waiting for {description}.")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def ready(port):
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=1)) as connection:
            connection.request("GET", "/health")
            return connection.getresponse().status == 200
    except OSError:
        return False


def healthy_traffic(port, token, count, version, interval):
    actions, times = [], []
    for index in range(count):
        start = perf_counter_ns()
        status, result = reserve(port, token, f"healthy-{index}", 200 if index == 0 else 1, version, "normal-work")
        times.append((perf_counter_ns() - start) / 1_000_000)
        if status != 200:
            raise RuntimeError(f"Healthy reservation {index} failed: {status} {result}")
        actions.append(result["action_id"])
        version = result["result"]["pool"]["version"]
        if interval:
            sleep(interval)
    return actions, times, result["result"]["pool"]["value"]["available"]


def exercise(gateway, port, suspect, healthy, count, interval):
    before_status, healthy_before = reserve(port, healthy, "healthy-before", 300, 0, "normal-work")
    prior_status, prior_valid = reserve(port, suspect, "suspect-prior-valid", 100, 1, "bounded-work")
    require(before_status == prior_status == 200, "Both clients must be able to reserve before the incident.")
    pending = funding_intent(40, 2, "bounded-work")
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.putrequest("POST", "/v1/tools/funds.reserve")
        for key, value in headers(suspect, "pending-original").items():
            connection.putheader(key, value)
        connection.putheader("Content-Length", str(len(pending)))
        connection.endheaders()
        pending_id = until(lambda: next((row["attempt_id"] for row in gateway.audit()["attempts"]
                           if row["principal_id"] == "fault-agent" and row["outcome"] == "pending"), None), "the in-flight admission")
        started = perf_counter_ns()
        status, denied = reserve(port, suspect, "trigger", 250, 2, "bounded-work")
        fence_round_trip_ms = (perf_counter_ns() - started) / 1_000_000
        require(status == 403 and denied.get("error") == "task_budget_exceeded", "The over-budget request did not trigger a fence.")
        with ThreadPoolExecutor(max_workers=1) as workers:
            traffic = workers.submit(healthy_traffic, port, healthy, count, 2, interval)
            connection.send(pending)
            response = connection.getresponse()
            reply = json.loads(response.read())
            require(response.status == 403 and reply.get("error") == "principal_quarantined", "The in-flight request was not fenced.")
            require(response.getheader("X-Aftershock-Attempt") == pending_id, "The reply did not match the admitted attempt.")
            actions, times, remaining = traffic.result()

    incident = until(lambda: next((row for row in gateway.audit()["incidents"] if row["incident_id"] == denied["incident_id"]
                                   and row["processed_ns"] is not None), None), "durable incident processing")
    audit = gateway.audit()
    suspect_writes = [row for row in audit["actions"] if row["principal_id"] == "fault-agent" and row["changes"]]
    healthy_writes = {row["action_id"] for row in audit["actions"] if row["principal_id"] == "healthy-agent" and row["changes"]}
    require([row["action_id"] for row in suspect_writes] == [prior_valid["action_id"]], "The suspect's valid prior work is not its only committed write.")
    require(healthy_writes == {healthy_before["action_id"], *actions}, "The healthy client's acknowledged and audited writes differ.")
    require(incident["job_evidence"]["candidate_prior_action_ids"] == [prior_valid["action_id"]], "The incident job did not find the prior action.")
    require(incident["status"] == "open" and remaining == 400 - (count - 1), "The incident status or final pool balance is incorrect.")
    times.sort()
    return {"incident": incident, "pending_attempt_id": pending_id, "post_fence_suspect_writes": 0,
            "healthy_action_ids_during_incident": actions, "healthy_completed": len(actions),
            "healthy_prior_action_id": healthy_before["action_id"], "suspect_prior_valid_action_id": prior_valid["action_id"],
            "remaining_units": remaining, "fault_request_round_trip_ms": round(fence_round_trip_ms, 3),
            "healthy_request_median_ms": round(median(times), 3),
            "healthy_request_p95_ms": round(times[(len(times) * 95 + 99) // 100 - 1], 3)}


def run(count, interval):
    scratch = Path(".aftershock")
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=scratch, prefix="stage4-rehearsal-") as temp:
        gateway = ExternalGateway(Path(temp) / "gateway.sqlite3")
        suspect = gateway.provision("fault-agent", "funding")
        healthy = gateway.provision("healthy-agent", "funding")
        gateway.grant_budget("fault-agent", "bounded-work", 300)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        with (Path(temp) / "service.log").open("w+", encoding="utf-8") as log:
            server = subprocess.Popen([sys.executable, "-m", "aftershock.external_gateway", "serve", "--db", str(gateway.path), "--port", str(port)],
                                      stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                until(lambda: ready(port), "loopback readiness")
                return exercise(gateway, port, suspect, healthy, count, interval)
            except Exception as exc:
                log.seek(0)
                raise RuntimeError(f"Stage 4 rehearsal failed: {exc}\n{log.read()}") from exc
            finally:
                if server.poll() is None:
                    server.terminate()
                server.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--healthy-operations", type=int, choices=range(1, 201), default=20, metavar="1–200")
    parser.add_argument("--interval-ms", type=int, choices=range(0, 1001), default=25, metavar="0–1000")
    parser.add_argument("--output", type=Path, help="Optional path for the measured JSON report.")
    options = parser.parse_args()
    report = json.dumps(run(options.healthy_operations, options.interval_ms / 1000), indent=2) + "\n"
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(report, encoding="utf-8")
    print(report, end="")


if __name__ == "__main__":
    main()
