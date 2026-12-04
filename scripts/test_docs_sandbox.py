import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("docs_sandbox", Path(__file__).with_name("docs_sandbox.py"))
sandbox = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sandbox)
IMAGE = "sha256:" + "a" * 64


class SandboxTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / ".docs-build-workspace").write_text("")
        for name in ("source", "cache", "consumer"):
            (self.root / name).mkdir()
        (self.root / "consumer" / "docs-check.iyi").write_text("import std/json\n")

    def tearDown(self):
        self.temp.cleanup()

    def test_container_has_no_network_and_only_readonly_input(self):
        args = sandbox.command("docker", IMAGE, self.root, "doc", "test-container")
        self.assertEqual(args[args.index("--network") + 1], "none")
        self.assertIn("--read-only", args)
        self.assertEqual(args.count("--mount"), 1)
        mount = args[args.index("--mount") + 1]
        self.assertEqual(mount, f"type=bind,source={self.root.resolve()},destination=/input,readonly")
        self.assertIn("65534:65534", args)
        self.assertIn("no-new-privileges", args)
        self.assertIn("ALL", args)
        self.assertIn("/work:rw,exec,nosuid,size=768m,mode=1777", args)
        environment = [args[i + 1] for i, value in enumerate(args) if value == "--env"]
        self.assertIn("HOME=/work/home", environment)
        self.assertIn("IYI_MOD_MIRROR=/work/no-mirror", environment)
        self.assertFalse(any("TOKEN" in entry for entry in environment))
        self.assertNotIn("--privileged", args)
        self.assertEqual(args[-1], "doc")

    def test_fetch_has_network_but_no_host_mount_or_credentials(self):
        args = sandbox.command("docker", IMAGE, self.root, "fetch", "x", "github.com/o/p", "v1.0.0", "p", "b" * 40)
        self.assertEqual(args[args.index("--network") + 1], "bridge")
        self.assertNotIn("--mount", args)
        environment = [args[i + 1] for i, value in enumerate(args) if value == "--env"]
        self.assertFalse(any("TOKEN" in entry or "IYI_MOD_MIRROR" in entry for entry in environment))
        self.assertEqual(args[-5:], ["github.com/o/p", "v1.0.0", "p", "b" * 40, "https://github.com/o/p.git"])
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "fetch", "x", "github.com/O/p", "v1.0.0", "p", "b" * 40)
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "fetch", "x", "github.com/o/p", "v1.0.0", "std", "b" * 40)
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "fetch", "x", "github.com/o/p", "v1.0.0", "p", "not-a-commit")

    def test_refuses_mutable_image_unknown_action_and_unmarked_path(self):
        with self.assertRaises(ValueError):
            sandbox.command("docker", "ubuntu:latest", self.root, "doc", "x")
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "shell", "x")
        (self.root / ".docs-build-workspace").unlink()
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "doc", "x")

    def test_refuses_symlinked_input_and_check_file(self):
        (self.root / "consumer" / "docs-check.iyi").unlink()
        (self.root / "consumer" / "docs-check.iyi").symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "check", "x")
        (self.root / "source").rmdir()
        (self.root / "source").symlink_to("/etc")
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "doc", "x")

    def test_no_docker_fails_closed(self):
        with mock.patch.object(sandbox.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "no unsandboxed build"):
                sandbox.run(IMAGE, self.root, "doc")

    def test_bounded_streams_and_cleanup(self):
        fake = self.root / "docker"
        fake.write_text("#!/usr/bin/env python3\nimport os,sys\nif sys.argv[1] == 'run':\n sys.stdout.write('x' * int(os.environ.get('FAKE_BYTES', '2')))\n")
        fake.chmod(0o755)
        with mock.patch.object(sandbox.shutil, "which", return_value=str(fake)):
            with mock.patch.dict(os.environ, {"FAKE_BYTES": "2"}):
                status, stdout, _ = sandbox.run(IMAGE, self.root, "doc")
                self.assertEqual((status, stdout), (0, b"xx"))
                with tempfile.TemporaryFile() as sink:
                    status, stdout, _ = sandbox.run(IMAGE, self.root, "doc", stdout_sink=sink)
                    sink.seek(0)
                    self.assertEqual((status, stdout, sink.read()), (0, b"", b"xx"))
            with mock.patch.object(sandbox, "MAX_STDOUT", 4):
                with mock.patch.dict(os.environ, {"FAKE_BYTES": "20"}):
                    status, stdout, stderr = sandbox.run(IMAGE, self.root, "doc")
                    self.assertEqual(status, 125)
                    self.assertEqual(stdout, b"")
                    self.assertIn(b"output limit", stderr)


if __name__ == "__main__":
    unittest.main()
