/** Cross-runtime acceptance. The business implementation remains Python. */
import { afterAll, beforeAll, expect, test } from 'bun:test';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';

const root = resolve(import.meta.dir, '..');
const state = mkdtempSync(resolve(tmpdir(), 'eldercare-bun-'));
const python =
  process.env.EDGE_CARE_PYTHON ||
  resolve(root, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const portProcess = Bun.spawn(
  [
    python,
    '-c',
    'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()',
  ],
  { stdout: 'pipe' },
);
const port = Number((await new Response(portProcess.stdout).text()).trim());
await portProcess.exited;
const base = `http://127.0.0.1:${port}`;
let child: ReturnType<typeof Bun.spawn> | undefined;
let cookie = '';
let startup = '';
let output: Promise<string> | undefined;

beforeAll(async () => {
  child = Bun.spawn(
    [
      process.execPath,
      resolve(root, 'apps/agent-gateway/src/main.ts'),
      '--port',
      String(port),
      '--mqtt-port',
      '1',
    ],
    {
      cwd: state,
      env: {
        ...Object.fromEntries(
          Object.entries(process.env).filter(
            ([name]) =>
              !/^(AGENT_MODEL_|DECISION_MODEL_|VISION_MODEL_|FEISHU_|DINGTALK_|TELEGRAM_)/.test(
                name,
              ),
          ),
        ),
        EDGE_CARE_PYTHON: python,
        DEVICE_AGENT_HOME: state,
        EDGE_CARE_STATE_DIR: state,
        EDGE_CARE_ENV_FILE: resolve(state, 'absent.env'),
        TELEGRAM_BOT_TOKEN: '',
        DATABASE_DRIVER: 'sqlite',
        HTTP_TLS_ENABLED: 'false',
        VOICE_TLS_ENABLED: 'false',
      },
      stdout: 'pipe',
      stderr: 'pipe',
    },
  );
  output = new Response(child.stdout).text();
  const deadline = Date.now() + 10000;
  while (true) {
    try {
      const reply = await fetch(`${base}/readyz`);
      if (reply.ok) break;
    } catch {}
    if (Date.now() > deadline) throw Error('Gateway readiness timeout');
    await Bun.sleep(50);
  }
  const response = await fetch(`${base}/api/auth/setup`, {
    method: 'POST',
    redirect: 'manual',
    body: new URLSearchParams({ username: 'bun-fixture', password: crypto.randomUUID() }),
  });
  expect(response.status).toBe(303);
  cookie = response.headers.get('set-cookie')!.split(';')[0];
}, 15000);

afterAll(async () => {
  child?.kill('SIGTERM');
  if (child) {
    const code = await child.exited;
    // Windows cannot deliver a catchable SIGTERM: TerminateProcess reports 143.
    expect(process.platform === 'win32' ? [0, 143] : [0]).toContain(code);
  }
  if (output) startup = await output;
  const messages = startup
    .trim()
    .split('\n')
    .map((line) => JSON.parse(line) as { msg: string });
  expect(messages.some((item) => item.msg === 'Gateway ready')).toBeTrue();
  rmSync(state, { recursive: true, force: true });
});

test('Bun entry forwards the actual project version', async () => {
  const versionProcess = Bun.spawn(
    [process.execPath, resolve(root, 'apps/agent-gateway/src/main.ts'), '--version'],
    { stdout: 'pipe' },
  );
  const version = await new Response(versionProcess.stdout).text();
  expect(await versionProcess.exited).toBe(0);
  expect(version.trim()).toBe(
    `edge-eldercare ${JSON.parse(readFileSync(resolve(root, 'package.json'), 'utf8')).version}`,
  );
});

test('source gateway creates authenticated product and device with correlated virtual receipt', async () => {
  const request = async (path: string, body: object) =>
    fetch(base + path, {
      method: 'POST',
      headers: {
        Cookie: cookie,
        'Content-Type': 'application/json',
        'Idempotency-Key': 'bun-command',
      },
      body: JSON.stringify(body),
    });
  const spec = JSON.parse(
    readFileSync(resolve(root, 'examples/care-lamp.device-spec.json'), 'utf8'),
  );
  expect((await request('/api/products', { id: 'bun-fixture', deviceSpec: spec })).status).toBe(
    201,
  );
  expect((await request('/api/products/bun-fixture/devices', { deviceId: 'virtual' })).status).toBe(
    201,
  );
  const receipt = (await (
    await request('/api/products/bun-fixture/devices/virtual/commands', {
      id: 'set_light',
      input: { on: true },
    })
  ).json()) as { status: string; result: { virtual: boolean }; states: { state: string }[] };
  expect(receipt.status).toBe('succeeded');
  expect(receipt.result.virtual).toBeTrue();
  expect(receipt.states.map((item) => item.state)).toEqual(['queued', 'published', 'succeeded']);
});
