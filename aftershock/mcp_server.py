"""Public Streamable HTTP tools for isolated synthetic judging workspaces."""

import argparse
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from time import monotonic
from typing import Annotated, Any
from uuid import uuid4

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError as MCPToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.responses import FileResponse, JSONResponse

from .external_gateway import ExternalGateway, encode
from .external_tools import TOOLS
from .finale_rehearsal import facts


ROSTER = {
    'reviewer': 'records', 'support': 'records', 'allocator': 'funding',
    'backup-allocator': 'funding', 'dispatcher': 'outbox', 'backup-dispatcher': 'outbox',
}
DEMO_IDLE_SECONDS = 7200
MAX_DEMOS = 64
MAX_MUTATIONS = 4096
PageSize = Annotated[int, Field(ge=1, le=100)]
Offset = Annotated[int, Field(ge=0)]
Selection = Annotated[list[str], Field(min_length=1, max_length=100)]
GrantUnits = Annotated[int, Field(ge=0, le=1000)]


@dataclass
class Demo:
    folder: TemporaryDirectory
    gateway: ExternalGateway
    tokens: dict[str, str]
    touched: float
    mutations: int = 0


class DemoStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.demos = {}

    def expire(self, now):
        for identifier, demo in list(self.demos.items()):
            if now - demo.touched > DEMO_IDLE_SECONDS:
                # All deletion is confined to directories that this registry created.
                if Path(demo.folder.name).resolve().parent != self.root:
                    raise RuntimeError('Refusing to clean up outside the demo directory.')
                demo.folder.cleanup()
                del self.demos[identifier]

    def create(self):
        with self.lock:
            now = monotonic()
            self.expire(now)
            if len(self.demos) >= MAX_DEMOS:
                raise MCPToolError('All demo slots are occupied. Continue with an existing demo or try again later.')
            folder = TemporaryDirectory(dir=self.root, prefix='demo-')
            try:
                gateway = ExternalGateway(Path(folder.name) / 'gateway.sqlite3')
                tokens = {name: gateway.provision(name, role) for name, role in ROSTER.items()}
                gateway.grant_budget('allocator', 'jury', 400)
            except BaseException:
                folder.cleanup()
                raise
            identifier = uuid4().hex
            self.demos[identifier] = Demo(folder, gateway, tokens, now)
            return {'demo_id': identifier, 'north_available': 1000,
                    'funding_grant': {'agent_id': 'allocator', 'task_id': 'jury', 'active_units_limit': 400},
                    'agents': list(ROSTER), 'idle_timeout_seconds': DEMO_IDLE_SECONDS}

    @contextmanager
    def use(self, identifier, *, mutate=False):
        with self.lock:
            now = monotonic()
            self.expire(now)
            demo = self.demos.get(identifier)
            if demo is None:
                raise MCPToolError('Unknown or expired demo. Call reset_demo_data to start a fresh workspace.')
            if mutate and demo.mutations >= MAX_MUTATIONS:
                raise MCPToolError('This demo reached its operation limit. Its audit remains available. Start a fresh demo to continue.')
            demo.touched = now
            if mutate:
                demo.mutations += 1
            try:
                yield demo
            except ValueError as exc:
                raise MCPToolError(str(exc)) from exc


def create_server(root, public_host=None):
    allowed_hosts = ['127.0.0.1', '127.0.0.1:*', 'localhost', 'localhost:*', '[::1]', '[::1]:*']
    origins = ['http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*']
    if public_host:
        allowed_hosts += [public_host, f'{public_host}:443']
        origins.append(f'https://{public_host}')
    server = FastMCP(
        'AFTERSHOCK Kill Switch', stateless_http=True, json_response=True, max_request_body_size=16384,
        transport_security=TransportSecuritySettings(allowed_hosts=allowed_hosts, allowed_origins=origins),
        instructions='Call reset_demo_data to create a fresh synthetic workspace. Use the returned demo_id to identify it. '
                     'Use list_agents to discover agent tools. Call run_agent_action, inspect the audit and alerts, '
                     'then quarantine, preview, roll back, and release scoped agents.',
    )
    store = DemoStore(root)

    def belongs(gateway, agent_id, incident_id):
        with gateway.transaction(write=False) as db:
            return db.execute('SELECT 1 FROM gateway_incidents WHERE incident_id=? AND principal_id=?',
                              (incident_id, agent_id)).fetchone() is not None

    @server.custom_route('/healthz', methods=['GET'])
    async def healthz(request):
        return JSONResponse({'status': 'ready', 'transport': 'streamable-http'})

    demo_assets = Path(__file__).with_name('web')

    if public_host:
        @server.custom_route('/', methods=['GET'])
        async def home(request):
            return FileResponse(demo_assets / 'home.html', headers={
                'Content-Security-Policy': "default-src 'none'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'",
                'Cache-Control': 'no-cache',
            })

        @server.custom_route('/home.css', methods=['GET'])
        async def home_styles(request):
            return FileResponse(demo_assets / 'home.css', media_type='text/css', headers={'Cache-Control': 'no-cache'})

    @server.custom_route('/demo', methods=['GET'])
    async def walkthrough(request):
        return FileResponse(demo_assets / 'walkthrough.html', headers={
            'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            'Cache-Control': 'no-cache',
        })

    @server.custom_route('/demo/{asset}', methods=['GET'])
    async def walkthrough_asset(request):
        asset = request.path_params['asset']
        media_type = {'walkthrough.css': 'text/css', 'walkthrough.js': 'text/javascript'}.get(asset)
        if media_type is None:
            return JSONResponse({'detail': 'Demo asset not found'}, status_code=404)
        return FileResponse(demo_assets / asset, media_type=media_type, headers={'Cache-Control': 'no-cache'})

    @server.tool()
    def reset_demo_data() -> dict[str, Any]:
        """Create a fresh synthetic workspace. Returns its demo ID, agent roster and starting funding."""
        return store.create()

    @server.tool()
    def list_agents(demo_id: str) -> dict[str, Any]:
        """List synthetic agents, active or quarantined status, role, epoch and typed tool inputs."""
        with store.use(demo_id) as demo:
            with demo.gateway.transaction(write=False) as db:
                rows = db.execute("SELECT principal_id,role,epoch,active FROM principals WHERE principal_id<>'@recovery' ORDER BY principal_id")
                agents = [dict(row) for row in rows]
            for agent in agents:
                agent['tools'] = [{'name': name, 'input_schema': tool.input.model_json_schema()}
                                  for name, tool in TOOLS.items() if tool.role == agent['role']]
            return {'agents': agents}

    @server.tool()
    def set_funding_grant(demo_id: str, agent_id: str, task_id: str, active_units_limit: GrantUnits) -> dict[str, Any]:
        """Set the active-unit cap for a funding agent and task in this synthetic workspace."""
        with store.use(demo_id, mutate=True) as demo:
            demo.gateway.grant_budget(agent_id, task_id, active_units_limit)
            return {'agent_id': agent_id, 'task_id': task_id, 'active_units_limit': active_units_limit}

    @server.tool()
    def run_agent_action(demo_id: str, agent_id: str, tool: str, task_id: str, idempotency_key: str, arguments: dict) -> dict[str, Any]:
        """Submit a synthetic agent intent through the audited gateway. Copy input fields from list_agents and use current versions. Reuse an idempotency key only for an identical retry."""
        with store.use(demo_id, mutate=True) as demo:
            if agent_id not in demo.tokens:
                raise ValueError('Unknown agent. Call list_agents for this workspace.')
            payload = {'task_id': task_id, 'arguments': arguments}
            if len(encode(payload)) > 8192:
                raise ValueError('The synthetic tool payload exceeds the gateway size limit.')
            status, response, attempt = demo.gateway.call(f'Bearer {demo.tokens[agent_id]}', tool, idempotency_key, payload)
            return {'outcome': 'accepted' if status == 200 else 'blocked', 'attempt_id': attempt, **response}

    @server.tool()
    def get_action_log(demo_id: str, offset: Offset = 0, limit: PageSize = 25) -> dict[str, Any]:
        """Read committed actions and HTTP-equivalent attempts. Each list is paginated with the same offset and limit. Includes attribution, read versions, and before/after effects."""
        with store.use(demo_id) as demo:
            audit = demo.gateway.audit()
            end = offset + limit
            return {key: audit[key][offset:end] for key in ('actions', 'attempts', 'recoveries', 'releases')} | {
                'next_offset': end if any(len(audit[key]) > end for key in ('actions', 'attempts', 'recoveries', 'releases')) else None}

    @server.tool()
    def get_alerts(demo_id: str, offset: Offset = 0, limit: PageSize = 25) -> dict[str, Any]:
        """Read policy, quarantine and funding integrity alerts with evidence and incident IDs."""
        with store.use(demo_id) as demo:
            demo.gateway.sweep()
            alerts = demo.gateway.audit()['incidents']
            end = offset + limit
            return {'alerts': alerts[offset:end], 'next_offset': end if len(alerts) > end else None}

    @server.tool()
    def quarantine_agent(demo_id: str, agent_id: str, reason: str, action_id: str | None = None) -> dict[str, Any]:
        """Stop one agent while healthy agents keep working. Optionally link a specific bad write owned by that agent. Returns the incident ID."""
        with store.use(demo_id, mutate=True) as demo:
            if action_id is None:
                return demo.gateway.quarantine_agent(agent_id, reason)
            with demo.gateway.transaction(write=False) as db:
                owner = db.execute('SELECT principal_id FROM accepted_intents WHERE action_id=?', (action_id,)).fetchone()
            if not owner or owner['principal_id'] != agent_id:
                raise ValueError('The action does not belong to this agent.')
            return demo.gateway.contain_action(action_id, reason)

    @server.tool()
    def preview_rollback(demo_id: str, agent_id: str, incident_id: str, action_ids: Selection) -> dict[str, Any]:
        """Preview reversing selected committed actions from one quarantined agent. Returns exact changes, retained work, blockers and the approval digest."""
        with store.use(demo_id) as demo:
            if not belongs(demo.gateway, agent_id, incident_id):
                raise ValueError('The incident does not belong to this agent.')
            return demo.gateway.recovery_plan(incident_id, action_ids)

    @server.tool()
    def rollback_agent(demo_id: str, agent_id: str, incident_id: str, action_ids: Selection, digest: str) -> dict[str, Any]:
        """Apply a reviewed rollback using the same incident, action IDs and digest from preview_rollback. Returns a durable receipt or a conflict requiring a new preview."""
        with store.use(demo_id, mutate=True) as demo:
            if not belongs(demo.gateway, agent_id, incident_id):
                raise ValueError('The incident does not belong to this agent.')
            return demo.gateway.apply_recovery(incident_id, action_ids, digest)

    @server.tool()
    def release_agent(demo_id: str, agent_id: str, incident_id: str, reason: str) -> dict[str, Any]:
        """Return a reviewed agent to service after any linked bad write has a recovery receipt. Supply the original incident and a review reason. Returns the new epoch."""
        with store.use(demo_id, mutate=True) as demo:
            return demo.gateway.release_agent(agent_id, incident_id, reason)

    @server.tool()
    def get_system_health(demo_id: str | None = None) -> dict[str, Any]:
        """Check readiness without signing in. With a demo ID, report active and quarantined agents, open holds, record versions and North funding invariants."""
        if demo_id is None:
            return {'status': 'ready', 'transport': 'streamable-http'}
        with store.use(demo_id) as demo:
            demo.gateway.sweep()
            current = facts(demo.gateway)
            audit = demo.gateway.audit()
            holds = [row['resource_key'] for row in audit['incidents'] if row['status'] == 'open' and row['resource_key']]
            active = [fact for key, fact in sorted(current.items()) if key.startswith('reservation:')
                      and fact['value']['status'] == 'active']
            return {'status': 'degraded' if holds else 'ready', 'open_resource_holds': holds,
                    'pool': current['pool:north'], 'records': {key: fact for key, fact in current.items() if key.startswith('record:')},
                    'active_reserved_units': sum(fact['value']['amount'] for fact in active),
                    'active_reservation_count': len(active), 'active_reservations': active[:20],
                    'active_agents': [row['principal_id'] for row in audit['principals'] if row['active']],
                    'quarantined_agents': [row['principal_id'] for row in audit['principals'] if not row['active']]}

    return server


def create_service(root, public_host=None):
    app = create_server(root, public_host).streamable_http_app()
    if public_host:
        from .public_console import create_public_console

        app.mount('/console', create_public_console(Path(root) / 'console', public_host))
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=int(os.environ.get('PORT', '8768')))
    parser.add_argument('--state-dir', type=Path, default=Path('.aftershock/mcp-demos'))
    parser.add_argument('--public-host', default=os.environ.get('AFTERSHOCK_PUBLIC_HOST') or os.environ.get('RENDER_EXTERNAL_HOSTNAME'))
    args = parser.parse_args()
    if args.host not in ('127.0.0.1', 'localhost', '::1') and not args.public_host:
        parser.error('Set the public HTTPS hostname with --public-host or AFTERSHOCK_PUBLIC_HOST.')
    uvicorn.run(create_service(args.state_dir, args.public_host), host=args.host, port=args.port,
                limit_concurrency=64)


if __name__ == '__main__':
    main()
