import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_sandbox as sandbox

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

    def fetch_command(self):
        return sandbox.command("docker", IMAGE, self.root, "fetch", "x", "github.com/o/p", "v1.0.0", "p", "b" * 40, egress_dir=self.root)

    @staticmethod
    def container_env(args):
        return dict(args[i + 1].split("=", 1) for i, value in enumerate(args) if value == "--env")

    def test_compile_and_check_have_no_network_and_readonly_input(self):
        for action in ("doc", "check"):
            with self.subTest(action=action):
                args = sandbox.command("docker", IMAGE, self.root, action, "test-container")
                self.assertEqual(args[args.index("--network") + 1], "none")
                self.assertIn("--read-only", args)
                self.assertIn("--pull=never", args)
                self.assertEqual(args.count("--mount"), 1)
                self.assertEqual(args[args.index("--mount") + 1], f"type=bind,source={self.root.resolve()},destination=/input,readonly")
                self.assertIn("65534:65534", args)
                self.assertIn("no-new-privileges", args)
                self.assertIn("ALL", args)
                self.assertIn("/work:rw,exec,nosuid,size=768m,mode=1777", args)
                env = self.container_env(args)
                self.assertEqual(env["IYI_MOD_MIRROR"], "/work/no-mirror")
                for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"):
                    self.assertEqual(env[name], "")
                    self.assertEqual(env[name.lower()], "")
                script = args[args.index("-c") + 1]
                self.assertLess(script.index("IYI_DOCS_COMPILER_STARTED"), script.index("iyi doc --json ."))
                self.assertLess(script.index("IYI_DOCS_COMPILER_STARTED"), script.index("iyi check docs-check.iyi"))
                self.assertNotIn("--privileged", args)

    def test_fetch_has_no_network_and_only_proxy_mount(self):
        args = self.fetch_command()
        self.assertEqual(args[args.index("--network") + 1], "none")
        self.assertEqual(args.count("--mount"), 1)
        self.assertEqual(args[args.index("--mount") + 1], f"type=bind,source={self.root.resolve()},destination=/egress,readonly")
        env = self.container_env(args)
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            self.assertEqual(env[name], "http://127.0.0.1:3128")
        for name in ("ALL_PROXY", "NO_PROXY", "FTP_PROXY", "all_proxy", "no_proxy", "ftp_proxy"):
            self.assertEqual(env[name], "")
        self.assertFalse(any("TOKEN" in key for key in env))
        self.assertEqual(args[-5:], ["github.com/o/p", "v1.0.0", "p", "b" * 40, "https://github.com/o/p.git"])
        script = args[args.index("-c") + 1]
        self.assertLess(script.index("IYI_DOCS_PROXY_READY"), script.index("IYI_DOCS_FETCH_STARTED"))
        self.assertLess(script.index("IYI_DOCS_FETCH_STARTED"), script.index("git clone"))
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "fetch", "x", "github.com/o/p", "v1.0.0", "p", "b" * 40)

    def test_scripts_parse_as_posix_shell(self):
        for args in (self.fetch_command(), sandbox.command("docker", IMAGE, self.root, "doc", "x"),
                     sandbox.command("docker", IMAGE, self.root, "check", "x")):
            subprocess.run(["/bin/sh", "-n", "-c", args[args.index("-c") + 1]],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=3)

    def test_refuses_bad_inputs_and_symlinks(self):
        for args in (("ubuntu:latest", "doc"), (IMAGE, "shell")):
            with self.assertRaises(ValueError):
                sandbox.command("docker", args[0], self.root, args[1], "x")
        for module, alias, commit in (("github.com/O/p", "p", "b" * 40), ("github.com/o/p", "std", "b" * 40), ("github.com/o/p", "p", "bad")):
            with self.assertRaises(ValueError):
                sandbox.command("docker", IMAGE, self.root, "fetch", "x", module, "v1.0.0", alias, commit, egress_dir=self.root)
        (self.root / "consumer" / "docs-check.iyi").unlink()
        (self.root / "consumer" / "docs-check.iyi").symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "check", "x")
        (self.root / "source").rmdir()
        (self.root / "source").symlink_to("/etc")
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "doc", "x")
        (self.root / ".docs-build-workspace").unlink()
        with self.assertRaises(ValueError):
            sandbox.command("docker", IMAGE, self.root, "doc", "x")

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_git_controls_apply_to_descendants_and_defeat_local_config(self):
        env = dict(os.environ)
        env.update(self.container_env(self.fetch_command()))
        # A real grandchild Git process sees the same command-scope settings,
        # despite conflicting local configuration in the checked-out package.
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "-C", str(self.root), "config", "--local", "core.hooksPath", "/tmp/unsafe-hooks"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "--local", "credential.helper", "!touch " + str(self.root / "credential-ran")], check=True)
        child = '''import json, subprocess, sys
root=sys.argv[1]
def get(*args):
 return subprocess.run(["git", "-C", root, *args], input=b"", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
checks={key:get("config", "--get", key).stdout.decode().strip() for key in ("core.hooksPath", "core.fsmonitor", "protocol.allow", "protocol.https.allow", "http.proxy")}
credential=get("credential", "fill")
remote=get("ls-remote", "https://example.net/owner/repo.git")
print(json.dumps({"checks":checks,"remote_status":remote.returncode,"remote_error":remote.stderr.decode()}))
'''
        # Git credential fill needs a protocol and host, supplied through a child
        # whose own child inherits the exact same variables.
        child = child.replace('input=b""', 'input=b"protocol=https\\nhost=github.com\\n\\n"')
        result = subprocess.run([sys.executable, "-c", child, str(self.root)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=3)
        record = json.loads(result.stdout)
        self.assertEqual(record["checks"], {"core.hooksPath": "/dev/null", "core.fsmonitor": "false", "protocol.allow": "never", "protocol.https.allow": "always", "http.proxy": "http://127.0.0.1:3128"})
        self.assertNotEqual(record["remote_status"], 0)
        self.assertIn("transport 'iyi-denied' not allowed", record["remote_error"])
        self.assertFalse((self.root / "credential-ran").exists())
        control = {key: value for key, value in env.items() if not key.startswith("GIT_CONFIG_")}
        control["GIT_CONFIG_NOSYSTEM"] = "1"
        control["GIT_CONFIG_GLOBAL"] = "/dev/null"
        subprocess.run(["git", "-C", str(self.root), "credential", "fill"], env=control,
                       input=b"protocol=https\nhost=github.com\n\n", stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=3)
        self.assertTrue((self.root / "credential-ran").exists(), "unsafe local helper must run in the control")

    def fake_docker(self, body, exit_code=0, inspect_error="", oom=False):
        fake = self.root / "docker"
        state = json.dumps({"Running": False, "ExitCode": exit_code, "OOMKilled": oom, "Error": inspect_error})
        fake.write_text("#!/usr/bin/env python3\nimport json,os,sys,time\n"
                        f"open({str(self.root / 'docker-log')!r}, 'a').write(sys.argv[3] + '\\n')\n"
                        f"if sys.argv[3] == 'inspect':\n print({state!r})\n"
                        "if sys.argv[3] == 'run':\n" + "".join(" " + line + "\n" for line in body.splitlines()))
        fake.chmod(0o755)
        return str(fake)

    def test_isolated_docker_environment_and_normal_exit(self):
        observed = self.root / "observed"
        fake = self.fake_docker(f"open({str(observed)!r},'w').write(json.dumps({{'env':dict(os.environ),'argv':sys.argv}}))\nsys.stderr.write('IYI_DOCS_COMPILER_STARTED\\n')\nsys.stdout.write('ok')\nsys.exit(17)", exit_code=17)
        with mock.patch.object(sandbox.shutil, "which", return_value=fake), mock.patch.dict(os.environ, {"PUBLISH_TOKEN": "secret", "HTTP_PROXY": "http://unsafe", "DOCKER_CONFIG": "/unsafe", "DOCKER_HOST": "unix:///tmp/example.sock"}), mock.patch.object(sandbox.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            status, stdout, stderr = sandbox.run(IMAGE, self.root, "doc")
        self.assertEqual((status, stdout, stderr), (17, b"ok", b"IYI_DOCS_COMPILER_STARTED\n"))
        record = json.loads(observed.read_text())
        self.assertEqual(set(popen.call_args_list[0].kwargs["env"]), {"PATH", "HOME", "DOCKER_HOST"})
        self.assertTrue(set(record["env"]) <= {"PATH", "HOME", "DOCKER_HOST", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"})
        self.assertEqual(record["argv"][1:2], ["--config"])
        self.assertEqual(record["argv"][2], record["env"]["HOME"])
        self.assertNotEqual(record["argv"][2], "/unsafe")
        self.assertFalse(Path(record["env"]["HOME"]).exists())

    def test_budget_exhaustion_keeps_start_marker_and_cleans_up(self):
        fake = self.fake_docker("sys.stderr.write('IYI_DOCS_COMPILER_STARTED\\n'); sys.stderr.flush()\nsys.stdout.write('x' * 100); sys.stdout.flush()")
        with mock.patch.object(sandbox.shutil, "which", return_value=fake), mock.patch.object(sandbox, "MAX_STDOUT", 4):
            status, stdout, stderr = sandbox.run(IMAGE, self.root, "doc")
        self.assertEqual((status, stdout), (124, b"xxxx"))
        self.assertIn(b"IYI_DOCS_COMPILER_STARTED\n", stderr)
        self.assertIn(b"output limit", stderr)
        fake = self.fake_docker("sys.stderr.write('IYI_DOCS_COMPILER_STARTED\\n'); sys.stderr.flush()\ntime.sleep(2)")
        with mock.patch.object(sandbox.shutil, "which", return_value=fake), mock.patch.dict(sandbox.TIMEOUTS, {"doc": 0.2}):
            status, _, stderr = sandbox.run(IMAGE, self.root, "doc")
        self.assertEqual(status, 124)
        self.assertIn(b"IYI_DOCS_COMPILER_STARTED\n", stderr)
        self.assertIn(b"timed out", stderr)

    def test_inspection_failure_and_missing_marker_are_isolation_failures(self):
        marker = "sys.stderr.write('IYI_DOCS_COMPILER_STARTED\\n')"
        fake = self.fake_docker(marker, inspect_error="runtime failure")
        with mock.patch.object(sandbox.shutil, "which", return_value=fake):
            status, _, stderr = sandbox.run(IMAGE, self.root, "doc")
        self.assertEqual(status, 125)
        self.assertIn(b"IYI_DOCS_COMPILER_STARTED\n", stderr)
        self.assertIn(b"container runtime error", stderr)
        self.assertEqual((self.root / "docker-log").read_text().splitlines(), ["run", "inspect", "rm"])
        fake = self.fake_docker("sys.stderr.write('startup failed\\n')")
        with mock.patch.object(sandbox.shutil, "which", return_value=fake):
            status, _, stderr = sandbox.run(IMAGE, self.root, "doc")
        self.assertEqual(status, 125)
        self.assertIn(b"start marker missing", stderr)

    def test_oom_marker_is_bound_to_launcher_status(self):
        fake = self.fake_docker("sys.stderr.write('IYI_DOCS_COMPILER_STARTED\\n'); sys.exit(137)", exit_code=137, oom=True)
        with mock.patch.object(sandbox.shutil, "which", return_value=fake):
            status, _, stderr = sandbox.run(IMAGE, self.root, "doc")
        self.assertEqual(status, 124)
        self.assertIn(b"IYI_DOCS_OOM_KILLED\n", stderr)
        fake = self.fake_docker("sys.stderr.write('IYI_DOCS_COMPILER_STARTED\\nIYI_DOCS_OOM_KILLED\\n'); sys.exit(137)",
                                exit_code=137, oom=False)
        with mock.patch.object(sandbox.shutil, "which", return_value=fake):
            status, _, _ = sandbox.run(IMAGE, self.root, "doc")
        self.assertEqual(status, 137)

    def test_fetch_budget_marker_and_setup_failure(self):
        fake = self.fake_docker("sys.stderr.write('IYI_DOCS_FETCH_STARTED\\n' + 'x' * 100); sys.stderr.flush()")
        with mock.patch.object(sandbox.shutil, "which", return_value=fake), mock.patch.object(sandbox, "MAX_STDERR", 40):
            status, _, stderr = sandbox.run(IMAGE, self.root, "fetch", "github.com/o/p", "v1.0.0", "p", "b" * 40)
        self.assertEqual(status, 124)
        self.assertIn(b"IYI_DOCS_FETCH_STARTED\n", stderr)
        self.assertIn(b"stderr exceeded its output limit", stderr)
        fake = self.fake_docker("sys.exit(121)", exit_code=121)
        with mock.patch.object(sandbox.shutil, "which", return_value=fake):
            status, _, stderr = sandbox.run(IMAGE, self.root, "fetch", "github.com/o/p", "v1.0.0", "p", "b" * 40)
        self.assertEqual(status, 125)
        self.assertNotIn(b"IYI_DOCS_FETCH_STARTED\n", stderr)

    def test_fetch_failure_markers_and_no_docker(self):
        cases = [("fatal: transport 'iyi-denied' not allowed", b"IYI_DOCS_FETCH_DENIED_ORIGIN\n")]
        for message, marker in cases:
            fake = self.fake_docker(f"sys.stderr.write({('IYI_DOCS_FETCH_STARTED' + chr(10) + message + chr(10))!r}); sys.exit(45)", exit_code=45)
            with mock.patch.object(sandbox.shutil, "which", return_value=fake):
                status, _, stderr = sandbox.run(IMAGE, self.root, "fetch", "github.com/o/p", "v1.0.0", "p", "b" * 40)
            self.assertEqual(status, 45)
            self.assertIn(b"IYI_DOCS_FETCH_STARTED\n", stderr)
            self.assertIn(marker, stderr)
        with mock.patch.object(sandbox.shutil, "which", return_value=None):
            status, _, stderr = sandbox.run(IMAGE, self.root, "doc")
            self.assertEqual(status, 125)
            self.assertIn(b"docker is required", stderr)
    def test_proxy_owned_transport_failure_is_fatal(self):
        for kind in ("upstream_error", "busy", "budget"):
            proxy = mock.MagicMock()
            proxy.__enter__.return_value = proxy
            proxy.socket_path = str(self.root / "proxy.sock")
            proxy.healthy = True
            proxy.log = [{"kind": kind}]
            fake = self.fake_docker("sys.stderr.write('IYI_DOCS_FETCH_STARTED\\n'); sys.exit(45)", exit_code=45)
            with self.subTest(kind=kind), mock.patch.object(sandbox.shutil, "which", return_value=fake), \
                 mock.patch.object(sandbox, "EgressProxy", return_value=proxy):
                status, _, stderr = sandbox.run(IMAGE, self.root, "fetch", "github.com/o/p", "v1.0.0", "p", "b" * 40)
            self.assertEqual(status, 125)
            self.assertIn(b"egress transport failed", stderr)


    def test_compile_status_124_and_125_never_leave_the_container(self):
        fakebin = self.root / "fakebin"
        fakebin.mkdir()
        fake = fakebin / "iyi"
        fake.write_text('#!/bin/sh\necho "fake iyi stdout"\necho "fake iyi stderr" >&2\nexit "$FAKE_IYI_STATUS"\n')
        fake.chmod(0o755)
        for action in ("doc", "check"):
            generated = sandbox.command("docker", IMAGE, self.root, action, "x")
            script = generated[generated.index("-c") + 1]
            for iyi_status, container_status in ((0, 0), (1, 1), (124, 1), (125, 1), (126, 125), (127, 125)):
                with self.subTest(action=action, iyi_status=iyi_status), tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    (base / "input" / "source").mkdir(parents=True)
                    (base / "input" / "consumer").mkdir()
                    (base / "input" / "consumer" / "docs-check.iyi").write_text("import std/json\n")
                    (base / "work").mkdir()
                    redirected = script.replace("/input", str(base / "input")).replace("/work", str(base / "work"))
                    result = subprocess.run(
                        ["/bin/sh", "-eu", "-c", redirected, "docs-sandbox", action],
                        cwd=tmp, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        env={"PATH": f"{fakebin}:/usr/bin:/bin", "FAKE_IYI_STATUS": str(iyi_status)}, timeout=10,
                    )
                    self.assertEqual(result.returncode, container_status)
                    self.assertIn(b"IYI_DOCS_COMPILER_STARTED", result.stderr)
                    self.assertEqual(result.stdout, b"fake iyi stdout\n")


if __name__ == "__main__":
    unittest.main()
