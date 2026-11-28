"""Standalone HTTP client. Requires only Python and a provisioned bearer token."""

import argparse
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, new_url):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8767")
    parser.add_argument("--token-env", default="AFTERSHOCK_AGENT_TOKEN")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tools")
    call = commands.add_parser("call")
    call.add_argument("tool")
    call.add_argument("--task", required=True)
    call.add_argument("--arguments", required=True, type=json.loads)
    call.add_argument("--key")
    options = parser.parse_args()

    url = urlsplit(options.url)
    if url.hostname not in {"127.0.0.1", "localhost"} or url.scheme not in {"http", "https"} or url.username or url.query or url.fragment:
        parser.error("Use the local gateway base URL.")
    token = os.environ.get(options.token_env)
    if not token:
        parser.error(f"Set {options.token_env} to the provisioned agent token.")
    endpoint = options.url.rstrip("/") + "/v1/tools"
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if options.command == "call":
        endpoint += "/" + quote(options.tool, safe="")
        headers.update({"Content-Type": "application/json", "Idempotency-Key": options.key or uuid4().hex})
        data = json.dumps({"task_id": options.task, "arguments": options.arguments}).encode()
    request = Request(endpoint, data=data, headers=headers)
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=10) as response:
            print(json.dumps(json.load(response), indent=2))
    except HTTPError as exc:
        parser.exit(1, f"Gateway returned {exc.code}: {exc.read(512).decode(errors='replace')}\n")
    except URLError as exc:
        parser.exit(1, f"Gateway connection failed: {exc.reason}\n")


if __name__ == "__main__":
    main()
