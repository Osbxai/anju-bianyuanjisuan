/** Bun entry point for the existing Python domain implementation. */
import { existsSync } from 'node:fs';
import { resolve } from 'node:path';

const root =
  process.env.EDGE_CARE_ROOT ||
  [resolve(import.meta.dir, '..'), resolve(import.meta.dir, '../../..')].find((candidate) =>
    existsSync(resolve(candidate, 'gateway.py')),
  );
if (!root)
  throw Error('Project root missing; set EDGE_CARE_ROOT to the installed source directory');
const executable = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python';
const python = process.env.EDGE_CARE_PYTHON || resolve(root, executable);
if (!existsSync(python)) {
  console.error(
    JSON.stringify({
      time: new Date().toISOString(),
      level: 'error',
      module: 'Launcher',
      msg: 'Python runtime missing; install project dependencies or set EDGE_CARE_PYTHON',
    }),
  );
  process.exit(1);
}
const child = Bun.spawn([python, resolve(root, 'gateway.py'), ...process.argv.slice(2)], {
  cwd: process.cwd(),
  env: process.env,
  stdin: 'inherit',
  stdout: 'inherit',
  stderr: 'inherit',
});
for (const signal of ['SIGTERM', 'SIGINT'] as const) {
  process.on(signal, () => child.kill(signal));
}
process.exit(await child.exited);
