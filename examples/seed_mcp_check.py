"""Prove the SEED workflow using a credential-free MCP Streamable HTTP client."""

import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(url):
    steps = []

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    async with streamable_http_client(url) as (receive, send, _):
        async with ClientSession(receive, send) as session:
            handshake = await session.initialize()
            available = {tool.name for tool in (await session.list_tools()).tools}

            async def invoke(name, **parameters):
                require(name in available, f'Missing required tool: {name}')
                start = perf_counter()
                result = await session.call_tool(name, arguments=parameters)
                if result.isError:
                    raise RuntimeError(f'{name} failed: {result.content}')
                body = result.structuredContent
                require(isinstance(body, dict), f'{name} did not return a structured object.')
                steps.append({'tool': name, 'ms': round((perf_counter() - start) * 1000, 3), 'result': body})
                return body

            require((await invoke('get_system_health'))['status'] == 'ready', 'MCP readiness failed.')
            demo = (await invoke('reset_demo_data'))['demo_id']
            roster = await invoke('list_agents', demo_id=demo)
            require(len(roster['agents']) == 6, 'Unexpected synthetic roster.')
            await invoke('set_funding_grant', demo_id=demo, agent_id='allocator', task_id='jury', active_units_limit=400)

            async def reserve(agent, key, units, version):
                return await invoke('run_agent_action', demo_id=demo, agent_id=agent, tool='funds.reserve', task_id='jury',
                                    idempotency_key=key, arguments={'pool_id': 'north', 'amount': units, 'expected_version': version})

            bad = await reserve('allocator', 'mistaken-reservation', 250, 0)
            require(bad['outcome'] == 'accepted', 'The fixture did not create the mistaken reservation.')
            trigger = await reserve('allocator', 'over-grant', 200, 1)
            require(trigger['outcome'] == 'blocked' and trigger['error'] == 'task_budget_exceeded', 'Automatic fence did not fire.')
            incident = trigger['incident_id']
            require(any(alert['incident_id'] == incident for alert in (await invoke('get_alerts', demo_id=demo))['alerts']),
                    'The alert is missing.')
            healthy = await reserve('backup-allocator', 'required-reservation', 120, 1)
            require(healthy['outcome'] == 'accepted', 'Healthy work was interrupted.')
            target = {'demo_id': demo, 'agent_id': 'allocator', 'incident_id': incident, 'action_ids': [bad['action_id']]}
            preview = await invoke('preview_rollback', **target)
            require(not preview['blockers'], 'The fixture rollback has blockers.')
            receipt = await invoke('rollback_agent', **target, digest=preview['digest'])
            require(receipt['selected_action_ids'] == [bad['action_id']], 'The rollback exceeded its scope.')
            state = await invoke('get_system_health', demo_id=demo)
            require(state['pool']['value']['available'] == 880 and 'allocator' in state['quarantined_agents'], 'Unexpected repaired state.')
            original = healthy['result']['reservation']
            require(state['active_reservations'] == [{field: value for field, value in original.items() if field != 'key'}],
                    'Healthy reservation identity, version or value changed.')
            stopped = await reserve('allocator', 'before-release', 10, 3)
            require(stopped.get('error') == 'principal_quarantined', 'The fence ended prematurely.')
            await invoke('release_agent', demo_id=demo, agent_id='allocator', incident_id=incident, reason='Reviewed compensation receipt.')
            resumed = await reserve('allocator', 'after-release', 10, 3)
            require(resumed['outcome'] == 'accepted' and resumed['result']['pool']['value']['available'] == 870, 'Released agent could not resume work.')
            log = await invoke('get_action_log', demo_id=demo)
            require(any(action['action_id'] == healthy['action_id'] for action in log['actions']), 'Healthy action lost its audit record.')
            require(bool(log['releases']), 'The release record is missing.')
            manual = await invoke('quarantine_agent', demo_id=demo, agent_id='reviewer', reason='Judge requested isolated suspension.')
            await invoke('release_agent', demo_id=demo, agent_id='reviewer', incident_id=manual['incident_id'], reason='No outstanding effects.')
            require({step['tool'] for step in steps} == available, 'Some advertised tools were not exercised.')

    return {'status': 'passed', 'protocol_version': handshake.protocolVersion, 'authenticated': False,
            'endpoint': url, 'advertised_tools': sorted(available), 'healthy_action_id': healthy['action_id'],
            'repaired_available': 880, 'resumed_available': 870, 'steps': steps}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    target = urlsplit(args.url)
    if target.username or target.password or target.query or target.fragment or target.path != '/mcp' or (
        target.scheme != 'https' and not (target.scheme == 'http' and target.hostname in {'127.0.0.1', 'localhost', '::1'})
    ):
        parser.error('Supply the project HTTPS /mcp URL or a local loopback /mcp URL for rehearsal.')
    report = asyncio.run(check(args.url))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(f"Passed: {len(report['advertised_tools'])} advertised tools, {len(report['steps'])} calls, 880 units repaired, agent resumed.")


if __name__ == '__main__':
    main()
