import os
from pathlib import Path
import subprocess
import signal
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "scripts" / "run-docs-wasm.cjs"


class WasmRunnerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        cls.guests = {}
        sources = {
            "ok": "int main(void) { return 0; }\n",
            "hang": "int main(void) { for (;;) {} }\n",
            "assertion": '#include <assert.h>\nint main(void) { assert(!"fixture failure"); }\n',
            "exit": "int main(void) { return 37; }\n",
        }
        for name, source in sources.items():
            c_file, wasm = root / f"{name}.c", root / f"{name}.wasm"
            c_file.write_text(source)
            subprocess.run([os.environ["WASI_CLANG"], str(c_file), "-o", str(wasm)], check=True)
            cls.guests[name] = wasm

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_guest(self, name):
        env = dict(os.environ, DOCS_WASM_TIMEOUT_MS="2500")
        args = ["node", str(RUNNER), str(self.guests[name])]
        process = subprocess.Popen(args, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            self.fail("WASM wrapper did not terminate the guest")
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)

    def test_successful_guest_returns_zero(self):
        result = self.run_guest("ok")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nonreturning_guest_is_killed_outside_its_event_loop(self):
        result = self.run_guest("hang")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("timed out", result.stderr.lower())

    def test_failed_assertion_returns_nonzero(self):
        result = self.run_guest("assertion")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture failure", result.stderr)

    def test_guest_exit_status_is_not_swallowed(self):
        result = self.run_guest("exit")
        self.assertEqual(result.returncode, 37, result.stderr)


if __name__ == "__main__":
    unittest.main()
