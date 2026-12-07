import pytest
from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError as MCPToolError

from aftershock.external_gateway import ExternalGateway
from aftershock.mcp_server import DemoStore, create_server, create_service


def test_reviewed_release_fences_old_admission_and_keeps_receipts(tmp_path):
    gateway = ExternalGateway(tmp_path / 'gateway.sqlite3')
    auth = f"Bearer {gateway.provision('writer', 'records')}"
    tool = 'record.update_contact'
    payload = {'task_id': 'jury', 'arguments': {'record_id': 'A-104', 'expected_version': 0, 'contact': 'wrong@example.invalid'}}
    status, wrong, _ = gateway.call(auth, tool, 'wrong', payload)
    assert status == 200
    old = gateway.admit(auth, tool)
    incident = gateway.contain_action(wrong['action_id'])['incident_id']
    with pytest.raises(ValueError, match='recovery receipt'):
        gateway.release_agent('writer', incident, 'Review requested.')
    plan = gateway.recovery_plan(incident, [wrong['action_id']])
    gateway.apply_recovery(incident, [wrong['action_id']], plan['digest'])
    released = gateway.release_agent('writer', incident, 'Review complete.')
    assert released['active'] and released['epoch'] == 2
    assert gateway.call(auth, tool, 'old', payload, admission=old)[1]['error'] == 'principal_quarantined'
    valid = {'task_id': 'jury', 'arguments': {'record_id': 'A-104', 'expected_version': 2, 'contact': 'valid@example.invalid'}}
    assert gateway.call(auth, tool, 'resumed', valid)[0] == 200
    gateway.sweep()
    newer = gateway.quarantine_agent('writer', 'Another incident.')
    assert newer['incident_id'] != incident
    assert not gateway.release_agent('writer', incident, 'Retry of prior review.')['active']
    audit = ExternalGateway(gateway.path).audit()
    assert len(audit['releases']) == 1 and audit['incidents'][0]['status'] == 'closed'
    assert audit['incidents'][0]['job_evidence']['candidate_prior_action_ids'] == [wrong['action_id']]


def test_mcp_stateless_wire_health_and_local_transport(tmp_path):
    app = create_server(tmp_path).streamable_http_app()
    with TestClient(app, base_url='http://127.0.0.1') as client:
        assert client.get('/healthz').json()['status'] == 'ready'
        reply = client.post('/mcp', headers={'Accept': 'application/json, text/event-stream'}, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'audit', 'version': '1'},
            },
        })
        assert reply.status_code == 200 and reply.json()['result']['serverInfo']['name'] == 'AFTERSHOCK Kill Switch'
        result = client.post('/mcp', headers={'Accept': 'application/json, text/event-stream'}, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {},
        }).json()['result']['tools']
        assert {'release_agent', 'reset_demo_data', 'rollback_agent'} <= {tool['name'] for tool in result}


def test_demo_data_isolated_and_missing_demo_has_guidance(tmp_path):
    store = DemoStore(tmp_path)
    first = store.create()['demo_id']
    second = store.create()['demo_id']
    with store.use(first) as demo:
        demo.gateway.quarantine_agent('reviewer', 'Review.')
    with store.use(second) as demo:
        assert not demo.gateway.audit()['incidents']
    with pytest.raises(MCPToolError, match='reset_demo_data'):
        with store.use('missing'):
            pytest.fail('Unknown demo was accepted')


def test_walkthrough_serves_browser_assets_and_keeps_mcp_available(tmp_path):
    app = create_server(tmp_path).streamable_http_app()
    with TestClient(app, base_url='http://127.0.0.1') as client:
        page = client.get('/demo')
        assert page.status_code == 200 and 'Start live demo' in page.text
        assert "connect-src 'self'" in page.headers['Content-Security-Policy']
        assert client.get('/demo/walkthrough.css').headers['Content-Type'].startswith('text/css')
        script = client.get('/demo/walkthrough.js')
        assert script.headers['Content-Type'].startswith('text/javascript') and "fetch('/mcp'" in script.text
        assert client.get('/demo/app.js').status_code == 404
        reply = client.post('/mcp', headers={'Accept': 'application/json, text/event-stream'}, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'reset_demo_data', 'arguments': {}},
        })
        assert reply.json()['result']['structuredContent']['north_available'] == 1000


def test_public_original_console_isolates_visitors_and_checks_origin(tmp_path):
    app = create_service(tmp_path, 'judge.example.invalid')
    origin = 'https://judge.example.invalid'
    with TestClient(app, base_url=origin) as first:
        assert first.get('/console/').status_code == 200
        assert first.get('/console/assets/app.js').status_code == 200
        assert first.get('/console/transcripts/A-104.png').status_code == 200
        state = first.get('/console/api/state')
        assert state.status_code == 200 and 'Secure' in state.headers['set-cookie']
        assert 'HttpOnly' in state.headers['set-cookie']
        assert first.post('/console/api/action', json={'command': 'cascade'}).status_code == 403
        response = first.post('/console/api/action', json={'command': 'cascade'}, headers={'Origin': origin})
        assert response.status_code == 200, response.text
        assert response.json()['state']['events'] != state.json()['events']
        original_cookie = first.cookies['aftershock_console']
        first.cookies.clear()
        new_state = first.get('/console/api/state')
        assert new_state.status_code == 200
        assert len(new_state.json()['events']) == len(state.json()['events'])
        assert original_cookie != first.cookies['aftershock_console']


def test_public_homepage_connects_to_demo_and_console(tmp_path):
    app = create_service(tmp_path, 'judge.example.invalid')
    with TestClient(app, base_url='https://judge.example.invalid') as client:
        home = client.get('/')
        assert home.status_code == 200 and '<title>AFTERSHOCK' in home.text
        assert 'href="/demo"' in home.text and 'href="/console/"' in home.text
        assert 'href="/#faq"' in home.text and 'id="faq"' in home.text and '<details><summary>' in home.text
        assert 'id="judges"' in home.text and 'Streamable HTTP' in home.text
        assert 'id="mcp-endpoint"' in home.text and 'seed-public-assistant-evidence.json' in home.text
        assert 'href="/console/#journal"' in home.text and 'href="/console/#evidence"' in home.text
        assert 'href="/home.css"' in home.text
        assert client.get('/home.css').headers['Content-Type'].startswith('text/css')
        assert client.get('/demo').status_code == client.get('/console/').status_code == 200
        assert client.get('/healthz').json()['status'] == 'ready'


@pytest.mark.parametrize(('path', 'heading'), [
    ('/workflow', 'From a bad change to a verified repair'),
    ('/architecture', 'System architecture'),
    ('/docs', 'Documentation and evidence'),
])
def test_public_guides_render_shared_navigation(tmp_path, path, heading):
    app = create_service(tmp_path, 'judge.example.invalid')
    with TestClient(app, base_url='https://judge.example.invalid') as client:
        response = client.get(path)
        assert response.status_code == 200 and f'<h1>{heading}</h1>' in response.text
        assert f'href="{path}" aria-current="page"' in response.text
        assert 'href="#content"' in response.text
        assert 'href="/home.css"' in response.text
        assert all(f'href="{route}"' in response.text for route in ['/', '/workflow', '/architecture', '/docs', '/#judges'])
