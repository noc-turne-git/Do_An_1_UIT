import { existsSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const isWindows = process.platform === 'win32';
const venvPython = resolve(root, isWindows ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const python = existsSync(venvPython) ? venvPython : 'python';
const helper = resolve(root, 'scripts/agent_b_qwen_local.py');
const compose = ['compose', '-f', 'compose.ollama.yaml', '-f', 'compose.agent-b-qwen.yaml',
  '--profile', 'embedding', '--profile', 'agent-b-qwen'];
const children = new Set();
let stopping = false;
let finish;
const stopped = new Promise((done) => { finish = done; });

function launch(command, args, options = {}) {
  if (stopping) throw new Error('Stopped');
  const child = spawn(command, args, { cwd: root, stdio: 'inherit', windowsHide: true,
    detached: !isWindows, ...options });
  children.add(child);
  child.once('close', () => children.delete(child));
  return child;
}

function run(command, args, options = {}) {
  return new Promise((done, reject) => {
    const child = launch(command, args, options);
    child.once('error', reject);
    child.once('close', (code) => code === 0 ? done() : reject(new Error(`${command} exited (${code ?? 'signal'})`)));
  });
}

async function succeeds(command, args) {
  try {
    await run(command, args, { stdio: 'ignore', timeout: 10000 });
    return true;
  } catch { return false; }
}

async function stop(code = 0) {
  if (stopping) return;
  stopping = true;
  await Promise.all([...children].map((child) => new Promise((done) => {
    if (!child.pid) return done();
    if (isWindows) {
      const killer = spawn('taskkill', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true });
      killer.once('error', done);
      killer.once('close', done);
    } else {
      try { process.kill(-child.pid, 'SIGTERM'); } catch { /* Already exited. */ }
      done();
    }
  })));
  process.exitCode = code;
  finish();
}

for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => { void stop(0); });

async function waitFor(check, milliseconds, description) {
  const deadline = Date.now() + milliseconds;
  while (!stopping && Date.now() < deadline) {
    if (await check()) return;
    await new Promise((done) => setTimeout(done, 1500));
  }
  throw new Error(stopping ? 'Stopped' : `Timed out waiting for ${description}`);
}

function requireFreePort(port, host) {
  return new Promise((done, reject) => {
    const server = createServer();
    server.once('error', (cause) => reject(new Error(`Port ${port} is unavailable: ${cause.message}`, { cause })));
    server.listen(port, host, () => server.close(done));
  });
}

function watch(child, name) {
  child.once('error', (error) => {
    if (!stopping) console.error(`${name}: ${error.message}`);
    void stop(1);
  });
  child.once('close', (code) => {
    if (!stopping) {
      console.error(`${name} stopped (${code ?? 'signal'}).`);
      void stop(code || 1);
    }
  });
}

async function main() {
  let profile = 'qwen';
  const args = process.argv.slice(2);
  for (let index = 0; index < args.length; index++) {
    const argument = args[index];
    if (argument === '--help' || argument === '-h') {
      console.log('npm run dev:all                 Qwen CPU Docker + matching local database (default)');
      console.log('npm run dev:remote              Supabase database + configured embedding (does not start Docker)');
      console.log('npm run dev:all:remote          Alias for dev:remote');
      console.log('Map/Explore catalog follows the selected backend database.');
      console.log('Frontend: http://localhost:5173; API: http://127.0.0.1:8001');
      return;
    }
    if (argument === '--embedding') profile = args[++index];
    else if (argument.startsWith('--embedding=')) profile = argument.slice('--embedding='.length);
    else throw new Error(`Unknown argument: ${argument}`);
  }
  if (!['qwen', 'remote'].includes(profile)) throw new Error('Embedding profile must be qwen or remote');
  await requireFreePort(8001, '127.0.0.1');
  await requireFreePort(5173, 'localhost');

  console.log(`Starting ${profile} embedding profile with its matching catalog.`);
  if (profile === 'qwen') {
    await run(python, ['-B', helper, 'configure']);
    if (!await succeeds('docker', ['info', '--format', '{{.ServerVersion}}'])) {
      if (!isWindows) throw new Error('Start Docker, then run npm run dev:all again.');
      console.log('Starting Docker Desktop...');
      await run('docker', ['desktop', 'start', '--detach']);
      await waitFor(() => succeeds('docker', ['info', '--format', '{{.ServerVersion}}']), 120000, 'Docker Desktop');
    }
    if (!await succeeds('docker', ['image', 'inspect', 'travel-web/ollama-cpu:0.13.0-r0'])) {
      await run('docker', [...compose, 'build', 'ollama']);
    }
    // Hyper-V can reserve the default port when Docker Desktop starts.
    // EADDRINUSE is expected if the catalog is already running.
    process.env.QWEN_CATALOG_PORT = '55437';
    if (isWindows) {
      try {
        await requireFreePort(55437, '127.0.0.1');
      } catch (error) {
        if (error.cause?.code === 'EACCES') {
          process.env.QWEN_CATALOG_PORT = '15437';
          console.log('Windows reserved port 55437. Using 15437 for the local Qwen catalog.');
        } else if (error.cause?.code !== 'EADDRINUSE') {
          throw error;
        }
      }
    }
    await run('docker', [...compose, 'up', '-d', '--wait']);
    if (!await succeeds('docker', [...compose, 'exec', '-T', 'ollama', 'ollama', 'show', 'qwen3-embedding:0.6b'])) {
      await run('docker', [...compose, 'exec', '-T', 'ollama', 'ollama', 'pull', 'qwen3-embedding:0.6b']);
    }
    await run(python, ['-B', helper, 'ensure']);
  }

  const backend = launch(python, ['-B', helper, 'serve', '--profile', profile, '--port', '8001', '--reload']);
  watch(backend, 'Backend');
  await waitFor(async () => {
    try { return (await fetch('http://127.0.0.1:8001/api/v1/health', { signal: AbortSignal.timeout(2000) })).ok; }
    catch { return false; }
  }, 180000, 'backend verification and embedding warmup');
  if (stopping) return;
  const frontend = launch(process.execPath, [resolve(root, 'frontend/node_modules/vite/bin/vite.js'),
    '--host', 'localhost', '--port', '5173', '--strictPort'], {
    cwd: resolve(root, 'frontend'),
    // Use the /api proxy to this run's backend, even after an old 8002 shell session.
    env: { ...process.env, VITE_API_BASE_URL: '' },
  });
  watch(frontend, 'Frontend');
  console.log(`Profile ${profile} ready. Open http://localhost:5173/chats (API 8001).`);
  await stopped;
}

main().catch(async (error) => {
  if (!stopping) {
    console.error(error.message);
    await stop(1);
  }
});
