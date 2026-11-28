"""Run the competition scenario offline and export checked receipts."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .core import Gateway
from .dispute import DisputeService
from .verify import verify_receipt


def run(directory, source):
    with TemporaryDirectory(dir=directory, prefix="dispute-demo-") as temp:
        gateway = Gateway(Path(temp) / "demo.sqlite3")
        gateway.reset("counterfactual")
        gateway.run_case("A-104", injected_score=98)
        gateway.run_case("B-207")
        dispute = DisputeService(gateway)
        incident = dispute.begin()["incident_id"]
        gateway.run_case("C-318")
        stale = dispute.analyze(incident)
        dispute.change_evidence(incident, "recheck")
        assert dispute.approve(stale["id"], stale["digest"])["status"] == "stale"
        plan = dispute.analyze(incident)
        prefix = dispute.approve(plan["id"], plan["digest"])
        assert gateway.dispatch("A-104")["status"] == "contained"
        dispute.choose_source(incident, source)
        plan = dispute.analyze(incident)
        final = dispute.approve(plan["id"], plan["digest"])
        cases = gateway.state()["cases"]
    for label, receipt in (("prefix", prefix), ("repair", final)):
        verify_receipt(receipt)
        path = directory / f"{source}-{label}.json"
        path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        print(f"{label}: {path}")
    print("Old approval rejected. One local validation committed while dispatch remained held.")
    print(f"Verified score {cases['A-104']['score']}, North recipient {final['envelope']['worlds'][0]['recipient']}, independent C-318 completed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("registrar", "exam_office"), default="registrar")
    parser.add_argument("--output", type=Path, default=Path(".aftershock/demo-receipts"))
    options = parser.parse_args()
    options.output.mkdir(parents=True, exist_ok=True)
    run(options.output, options.source)


if __name__ == "__main__":
    main()
