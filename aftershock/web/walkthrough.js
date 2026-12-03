const byId = (id) => document.getElementById(id);
const advance = byId('advance');
const reset = byId('reset');
const status = byId('status');
const events = byId('events');
const stepItems = [...byId('steps').children];
let messageId = 0;
let protocol;
let session;
let index = -1;

async function rpc(method, params, notification = false) {
  const headers = { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' };
  if (protocol) headers['MCP-Protocol-Version'] = protocol;
  const message = { jsonrpc: '2.0', method, params };
  if (!notification) message.id = ++messageId;
  const response = await fetch('/mcp', {
    method: 'POST', headers, body: JSON.stringify(message), signal: AbortSignal.timeout(75000),
  });
  if (!response.ok) throw new Error(`The gateway returned HTTP ${response.status}.`);
  if (notification) return;
  const reply = await response.json();
  if (reply.error) throw new Error(reply.error.message);
  return reply.result;
}

async function call(name, args = {}) {
  const result = await rpc('tools/call', { name, arguments: args });
  if (result.isError) throw new Error(result.content?.[0]?.text || `The ${name} step failed.`);
  return result.structuredContent;
}

const invoke = (name, args) => call(name, { demo_id: session.id, ...args });
const reserve = (agent_id, idempotency_key, amount) => invoke('run_agent_action', {
  agent_id, idempotency_key, task_id: 'jury', tool: 'funds.reserve',
  arguments: { pool_id: 'north', expected_version: session.health.pool.version, amount },
});

function requireResult(condition, message) {
  if (!condition) throw new Error(message);
}

function log(title, detail, reference) {
  byId('empty').hidden = true;
  const item = document.createElement('li');
  const heading = document.createElement('strong');
  const copy = document.createElement('p');
  heading.textContent = title;
  copy.textContent = detail;
  item.append(heading, copy);
  if (reference) {
    const ref = document.createElement('small');
    ref.textContent = reference;
    item.append(ref);
  }
  events.prepend(item);
}

async function refreshState(showReleased = false) {
  const health = await invoke('get_system_health');
  const quarantined = health.quarantined_agents.includes('allocator');
  const backup = health.active_reservations.find((entry) => entry.value.principal === 'backup-allocator');
  session.health = health;
  byId('balance').textContent = `${health.pool.value.available.toLocaleString('en-US')} units`;
  byId('version').textContent = `Pool version ${health.pool.version}`;
  byId('allocator').textContent = quarantined ? 'Quarantined' : showReleased ? 'Released' : 'Active';
  byId('allocator').toggleAttribute('data-warning', quarantined);
  byId('allocator-note').textContent = quarantined ? 'New allocator actions are blocked' : 'Writes permitted by policy';
  byId('backup').textContent = backup ? `${backup.value.amount} units` : 'None yet';
  byId('backup-note').textContent = backup ? `Active · reservation version ${backup.version}` : 'Healthy work in the same pool';
  return backup;
}

const steps = [
  ['Record 250-unit reservation', async () => {
    const effect = await reserve('allocator', 'mistaken-reservation', 250);
    requireResult(effect.outcome === 'accepted', 'The initial reservation did not commit.');
    session.bad = effect.action_id;
    await refreshState();
    log('Allocator recorded a 250-unit reservation', `The gateway attributed the write. The pool now has ${session.health.pool.value.available} units available.`, `Action ${effect.action_id}`);
  }],
  ['Trigger the quarantine', async () => {
    const result = await reserve('allocator', 'over-grant', 200);
    requireResult(result.error === 'task_budget_exceeded', 'The expected budget denial was missing.');
    session.incident = result.incident_id;
    const { alerts } = await invoke('get_alerts');
    await refreshState();
    requireResult(alerts.some((alert) => alert.incident_id === session.incident) &&
      session.health.quarantined_agents.includes('allocator'), 'The incident or quarantine could not be verified.');
    log('Budget monitor quarantined the allocator', 'The extra 200 units would exceed its 400-unit grant. The gateway blocked the request.', `Incident ${session.incident}`);
  }],
  ['Reserve 120 with the backup', async () => {
    const effect = await reserve('backup-allocator', 'healthy-reservation', 120);
    requireResult(effect.outcome === 'accepted', 'The healthy reservation did not commit.');
    session.healthy = await refreshState();
    requireResult(session.healthy?.producer_action_id === effect.action_id &&
      session.health.quarantined_agents.includes('allocator'), 'Healthy progress during quarantine could not be verified.');
    log('Backup allocator kept working', 'It reserved 120 units from the same pool while the allocator was quarantined.', `Healthy action ${effect.action_id}`);
  }],
  ['Preview the rollback', async () => {
    session.scope = { agent_id: 'allocator', incident_id: session.incident, action_ids: [session.bad] };
    const preview = await invoke('preview_rollback', session.scope);
    requireResult(preview.blockers.length === 0 && preview.selected_action_ids.length === 1 &&
      preview.selected_action_ids[0] === session.bad, 'The rollback scope could not be approved.');
    session.digest = preview.digest;
    log('Rollback is scoped to one action', 'The preview targets the allocator’s 250-unit reservation. The backup action is outside the repair scope.', `Approval digest ${preview.digest}`);
  }],
  ['Apply approved rollback', async () => {
    const receipt = await invoke('rollback_agent', { ...session.scope, digest: session.digest });
    const retained = await refreshState();
    requireResult(session.health.pool.value.available === 880 && retained?.value.amount === 120 &&
      retained.value.reservation_id === session.healthy.value.reservation_id && retained.version === session.healthy.version &&
      retained.producer_action_id === session.healthy.producer_action_id, 'The healthy reservation did not match its original evidence.');
    log('250 units restored. Healthy work survived.', 'The backup reservation kept its original ID, version, and producing action.', `Repair ${receipt.repair_action_id}`);
  }],
  ['Release and verify with a new write', async () => {
    const release = await invoke('release_agent', {
      agent_id: 'allocator', incident_id: session.incident, reason: 'Mentor walkthrough reviewed the compensation receipt.',
    });
    const result = await reserve('allocator', 'after-release', 10);
    await refreshState(true);
    requireResult(release.active && result.outcome === 'accepted' && session.health.pool.value.available === 870,
      'The allocator did not resume as expected.');
    log('Allocator returned to service', `The gateway advanced the agent to epoch ${release.epoch}. A new 10-unit reservation committed.`, `Action ${result.action_id}`);
  }],
];

async function start() {
  const handshake = await rpc('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'AFTERSHOCK walkthrough', version: '1' } });
  protocol = handshake.protocolVersion;
  await rpc('notifications/initialized', {}, true);
  session = { id: (await call('reset_demo_data')).demo_id };
  await refreshState();
  log('Fresh workspace started', 'The allocator can use up to 400 units. The shared North pool starts with 1,000.');
}

function updateControls() {
  const complete = index === steps.length;
  byId('progress').textContent = complete ? 'Complete' : `Step ${index + 1} of ${steps.length}`;
  advance.hidden = complete;
  if (!complete) advance.textContent = steps[index][0];
  for (const [position, item] of stepItems.entries()) {
    item.toggleAttribute('data-done', position < index);
    if (position === index) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
  }
}

advance.addEventListener('click', async () => {
  advance.disabled = true;
  status.textContent = index < 0 ? 'Connecting to the gateway. A sleeping service can take about a minute.' : 'Waiting for the gateway…';
  try {
    await (index < 0 ? start() : steps[index][1]());
    index += 1;
    updateControls();
    status.textContent = index === steps.length ? 'Verified live. The healthy work survived and the released agent wrote again.' : 'Verified by the gateway. Continue to the next step.';
    advance.disabled = false;
    if (index === steps.length) {
      reset.hidden = false;
      reset.focus();
    }
  } catch (error) {
    status.setAttribute('data-warning', '');
    status.textContent = `${error.message} Start a new session to continue.`;
    reset.hidden = false;
    reset.focus();
  }
});

reset.addEventListener('click', () => window.location.reload());
