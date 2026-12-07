const fs = require('node:fs');
const { spawnSync } = require('node:child_process');
const { WASI } = require('node:wasi');

if (process.argv[2] !== '--guest') {
  const limit = Number(process.env.DOCS_WASM_TIMEOUT_MS || 30000);
  if (!Number.isSafeInteger(limit) || limit <= 0 || !process.argv[2]) {
    console.error('invalid wasm timeout or missing guest');
    process.exitCode = 1;
  } else {
    // The guest can block its own event loop forever. Only its parent can
    // reliably enforce a deadline; SIGKILL also cannot be caught by the guest.
    const child = spawnSync(process.execPath, [__filename, '--guest', process.argv[2]], {
      stdio: 'inherit', timeout: limit, killSignal: 'SIGKILL'
    });
    if (child.error?.code === 'ETIMEDOUT') {
      console.error(`docs wasm program timed out after ${limit} ms`);
      process.exitCode = 1;
    } else if (child.error || child.signal || child.status === null) {
      console.error(`docs wasm process failed: ${child.error || child.signal}`);
      process.exitCode = 1;
    } else {
      process.exitCode = child.status;
    }
  }
} else {
  (async () => {
    // A command expects its name as argv[0]. Without one, args_get fails.
    const wasi = new WASI({ version: 'preview1', args: ['docs'], env: {}, preopens: {}, returnOnExit: true });
    const module = await WebAssembly.compile(fs.readFileSync(process.argv[3]));
    const instance = await WebAssembly.instantiate(module, { wasi_snapshot_preview1: wasi.wasiImport });
    const code = wasi.start(instance) ?? 0;
    if (code !== 0) {
      console.error(`docs wasm program exited with status ${code}`);
      process.exitCode = code;
    }
  })().catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}
