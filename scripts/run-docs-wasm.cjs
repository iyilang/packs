const fs = require('node:fs');
const { WASI } = require('node:wasi');

(async () => {
  const wasi = new WASI({ version: 'preview1', args: [], env: {}, preopens: {} });
  const module = await WebAssembly.compile(fs.readFileSync(process.argv[2]));
  const instance = await WebAssembly.instantiate(module, { wasi_snapshot_preview1: wasi.wasiImport });
  wasi.start(instance);
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
