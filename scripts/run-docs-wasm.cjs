const fs = require('node:fs');
const { WASI } = require('node:wasi');

(async () => {
  // A command expects its name as argv[0]: with no arguments at all, current
  // Node answers args_get with EINVAL and the program exits 71 before main.
  const wasi = new WASI({ version: 'preview1', args: ['docs'], env: {}, preopens: {}, returnOnExit: true });
  const module = await WebAssembly.compile(fs.readFileSync(process.argv[2]));
  const instance = await WebAssembly.instantiate(module, { wasi_snapshot_preview1: wasi.wasiImport });
  // returnOnExit hands the program's exit status back instead of ending the
  // process, so a failed assertion must be turned into this process's failure.
  const code = wasi.start(instance) ?? 0;
  if (code !== 0) {
    console.error(`docs wasm program exited with status ${code}`);
    process.exitCode = code;
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
