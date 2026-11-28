// A standalone client that selects an operation from the agent's OpenAPI contract.
const [operationId, taskId, key, encodedArguments] = process.argv.slice(2);
const token = process.env.AFTERSHOCK_AGENT_TOKEN;

async function main() {
  if (!operationId || !taskId || !key || !encodedArguments || !token) {
    throw new Error('Set AFTERSHOCK_AGENT_TOKEN and pass operation ID, task ID, idempotency key, and JSON arguments.');
  }
  const base = new URL(process.env.AFTERSHOCK_GATEWAY_URL ?? 'http://127.0.0.1:8767');
  if (!['127.0.0.1', 'localhost'].includes(base.hostname) || base.protocol !== 'http:' ||
      base.username || base.password || base.pathname !== '/' || base.search || base.hash) {
    throw new Error('Use the HTTP loopback gateway base URL.');
  }
  const authorization = { Authorization: `Bearer ${token}` };
  async function request(path, options = {}) {
    const response = await fetch(new URL(path, base), { ...options, redirect: 'error', signal: AbortSignal.timeout(12000) });
    const body = await response.json();
    if (!response.ok) throw new Error(`Gateway returned ${response.status}: ${JSON.stringify(body)}`);
    return body;
  }

  const specification = await request('/v1/openapi.json', { headers: authorization });
  const path = Object.keys(specification.paths).find(candidate => candidate.startsWith('/v1/tools/') &&
    specification.paths[candidate].post?.operationId === operationId);
  if (!path) throw new Error('This operation is unavailable to the current principal.');
  const result = await request(path, {
    method: 'POST',
    headers: { ...authorization, 'Idempotency-Key': key, 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_id: taskId, arguments: JSON.parse(encodedArguments) }),
  });
  console.log(JSON.stringify(result));
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
