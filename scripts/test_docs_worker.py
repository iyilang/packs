import base64
import contextlib
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit

import docs_remote_publish
from docs_db import Database
from docs_gcs import GCS
from docs_worker import (STD_CATEGORIES, Builder, CorpusBudget, Handler, Worker, manifest_identity,
                         publish_child, run_publisher, validate_result)
from fake_docs_builder import FakeBuilder, start
from fake_gcs import FakeGCS
from fake_std import write_std

MODULE = "github.com/example/pkg"
TAG = "v1.0.0"
COMMIT = "a" * 40
PIPELINE = "b" * 64
COMPILER = "0.22.0"


def result_record(export):
    return {"tag": TAG, "commit": COMMIT, "date": "2026-12-01T00:00:00Z",
            "mod": {"module": MODULE, "require": []},
            "install": {"alias": "pkg", "get": {"command": "iyi get", "ok": True}},
            "imports": [], "build": {"compiler": COMPILER, "image": PIPELINE},
            "docs": {"status": "built", "exports": "exports/sha256/" + hashlib.sha256(export).hexdigest() + ".json",
                     "bytes": len(export)}}


def response(record=None, export=None, extra=None):
    if export is None:
        export = json.dumps({"package": MODULE, "compiler": COMPILER, "modules": [{"module": "pkg"}]}).encode()
    if record is None:
        record = result_record(export)
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        for name, data in (("record.json", json.dumps(record).encode()), ("exports.json", export), ("build.log", b"")):
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
        if extra:
            item = tarfile.TarInfo(extra)
            item.type = tarfile.SYMTYPE
            item.linkname = "record.json"
            tar.addfile(item)
    return output.getvalue()


class Store:
    def __init__(self, objects, mount=None):
        self.objects = objects
        self.mount = mount
        self.generation = 0

    def get(self, name, max_bytes=None):
        value = self.objects.get(name)
        if value is not None and max_bytes is not None and len(value) > max_bytes:
            raise ValueError("object exceeds limit")
        return (value, str(self.generation) if name == "current" else "1") if value is not None else None

    def create(self, name, value):
        if name in self.objects and self.objects[name] != value:
            raise ValueError("immutable object mismatch")
        self.objects[name] = value
        if self.mount is not None:
            path = self.mount / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)

    def metadata(self, name):
        value = self.objects.get(name)
        if value is None:
            return None
        return {"size": len(value), "md5Hash": base64.b64encode(hashlib.md5(value).digest()).decode()}

    def cas(self, name, value, previous):
        if int(previous) != self.generation:
            raise ValueError("generation conflict")
        self.generation += 1
        self.objects[name] = value
        if self.mount is not None:
            (self.mount / name).write_bytes(value)


class CorpusBudgetTest(unittest.TestCase):
    def test_unlisted_cap_preserves_catalog_capacity(self):
        with patch.multiple("docs_worker", COMMUNITY_INDEX_BYTES=100, COMMUNITY_ENTRIES=100,
                            COMMUNITY_STAGE_BYTES=100, REQUEST_INDEX_BYTES=20,
                            REQUEST_ENTRIES=20, REQUEST_STAGE_BYTES=20):
            budget = CorpusBudget()
            self.assertTrue(budget.admit("request", 20, 20, 20))
            self.assertFalse(budget.admit("request", 1, 1, 1))
            self.assertTrue(budget.admit("catalog", 80, 80, 80))
            self.assertFalse(budget.admit("catalog", 1, 1, 1))

    def test_entry_and_byte_limits_are_independent(self):
        with patch.multiple("docs_worker", COMMUNITY_INDEX_BYTES=10, COMMUNITY_ENTRIES=2,
                            COMMUNITY_STAGE_BYTES=10):
            budget = CorpusBudget()
            self.assertTrue(budget.admit("catalog", 1, 2, 1))
            self.assertFalse(budget.admit("catalog", 1, 1, 1))
            self.assertFalse(CorpusBudget().admit("catalog", 11, 1, 1))
            self.assertFalse(CorpusBudget().admit("catalog", 1, 1, 11))


class StagingIsolationTest(unittest.TestCase):
    def test_moderation_bypasses_identity_hold_and_applies_to_pin(self):
        hidden, allowed = "github.com/a/hidden", "github.com/b/allowed"
        index = {"generation": "old", "compiler": {"version": "0.1.0"},
                 "modules": [{"module": hidden, "versions": []}, {"module": allowed, "versions": []}]}
        raw = json.dumps(index).encode()
        pointer = ("index/old.json " + hashlib.sha256(raw).hexdigest() + "\n").encode()
        store = Store({"current": pointer, "index/old.json": raw})
        store.generation = 7

        class Fence:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def set_generation(self, value):
                pass

        class DB:
            def query(self, *args, **kwargs):
                return "1"

            def publication_fence(self, holder):
                return Fence()

            def rows(self, sql, **variables):
                if "WITH ranked" in sql:
                    return [{"module": allowed, "source": "catalog", "discovery": "pending",
                             "tags_total": 1, "name": "allowed", "description": "", "readme_markdown": None}]
                if "SELECT b.module,b.tag" in sql or "SELECT wanted.module" in sql:
                    return []
                if "SELECT m.module FROM docs_modules" in sql:
                    return [{"module": allowed}]
                raise AssertionError(sql)

        calls = []

        def filtered(bucket, names, **kwargs):
            calls.append((names, kwargs["source_generation"], kwargs["expected_generation"]))
            return {"published": True, "generation": "filtered", "pointer": "filtered"}

        with tempfile.TemporaryDirectory(prefix="p4-moderation-") as temp:
            worker = Worker(DB(), store, FakeBuilder, root=Path(temp), filtered_publisher=filtered)
            worker.holder = "one"
            with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                self.assertTrue(worker.publication()["published"])
                self.assertTrue(worker.pin_generation("old", time.monotonic() + 5)["published"])
        self.assertEqual(calls, [([allowed], None, 7), ([allowed], "old", 7)])

    def test_bad_stored_result_does_not_block_an_unrelated_publication(self):
        bad_module, good_module = "github.com/a/bad", "github.com/b/good"
        good_record = result_record(b"")
        good_record.update(mod=None, date=None)
        good_record["docs"] = {"status": "failed", "kind": "compile", "reason": "failed"}
        good_text = json.dumps(good_record)
        records = {1: "{}", 2: good_text}

        class Fence:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def set_generation(self, value):
                pass

        class DB:
            quarantined = []

            def query(self, sql, **variables):
                if "SELECT 1 FROM docs_settings" in sql:
                    return "1"
                if "stored result failed validation" in sql:
                    self.quarantined.append(int(variables["id"]))
                return ""

            def publication_fence(self, holder):
                return Fence()

            def rows(self, sql, **variables):
                if "WITH ranked" in sql:
                    return [{"module": name, "source": "catalog", "discovery": "complete",
                             "tags_total": 1, "name": name, "description": "", "readme_markdown": None}
                            for name in (bad_module, good_module)]
                if "SELECT b.module,b.tag" in sql:
                    return [{"module": name, "tag": TAG, "commit_sha": COMMIT, "complete": True}
                            for name in (bad_module, good_module)]
                if "SELECT wanted.module" in sql:
                    return [{"module": name, "tag": TAG, "id": ident, "commit_sha": COMMIT,
                             "record_bytes": len(records[ident]), "export_sha256": None, "export_bytes": None}
                            for ident, name in ((1, bad_module), (2, good_module))]
                if "SELECT record FROM docs_builds" in sql:
                    return [{"record": records[int(variables["id"])]}]
                if "identity_changed_at" in sql:
                    return [{"active": False}]
                raise AssertionError(sql)

        plans = []

        def publisher(bucket, std, source, target, plan_path, results, image, **kwargs):
            plans.append(json.loads(plan_path.read_text()))
            return {"published": False, "generation": "", "pointer": ""}

        with tempfile.TemporaryDirectory(prefix="p4-staging-") as temp:
            root = Path(temp)
            (root / "compiler-target").write_text("test-target")
            db = DB()
            worker = Worker(db, Store({}), FakeBuilder, root=root, publisher=publisher)
            worker.holder = "one"
            with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                self.assertFalse(worker.publication()["published"])
                with patch("docs_worker.MAX_CATALOG_MODULES", 1):
                    capped = worker.publication()
            self.assertTrue(capped["capacity"]["catalog_capped"])
        self.assertEqual(db.quarantined, [1, 1])
        self.assertEqual([item["module"] for item in plans[0]["modules"]], [good_module])


class DatabaseFenceProtocolTest(unittest.TestCase):
    def test_fence_commits_generation_through_held_session(self):
        with tempfile.TemporaryDirectory(prefix="p4-fake-psql-") as temp:
            path = Path(temp) / "psql"
            path.write_text("#!" + sys.executable + "\n"
                            "import sys\n"
                            "for line in sys.stdin:\n"
                            " if \"THEN 'FENCED'\" in line: print('FENCED', flush=True)\n"
                            " if \"RETURNING 'SAVED'\" in line: print('SAVED', flush=True)\n"
                            " if \"SELECT 'COMMITTED'\" in line: print('COMMITTED', flush=True)\n")
            path.chmod(0o755)
            db = Database("postgres://worker:fixture@localhost/test")
            db.env["PATH"] = temp + os.pathsep + os.defpath
            with db.publication_fence("one") as fence:
                fence.set_generation("safe-generation")


class StagingDeadlineTest(unittest.TestCase):
    def test_hung_staging_is_killed_and_next_attempt_can_publish(self):
        class DB:
            def lease(self, holder):
                return True

        worker = Worker(DB(), Store({}), FakeBuilder)
        worker.holder = "one"
        calls = []
        temporary_paths = []

        def runner(payload, timeout, command):
            calls.append(command[-1])
            temporary_paths.append(Path(payload["temp_dir"]))
            (temporary_paths[-1] / "staged").write_bytes(b"fixture")
            if len(calls) == 1:
                return run_publisher({}, timeout=0.1,
                                     command=[sys.executable, "-c", "import time; time.sleep(60)"])
            return {"published": True, "generation": "next"}

        with patch("docs_worker.run_publisher", side_effect=runner):
            with self.assertRaises(TimeoutError):
                worker.bounded_publication(time.monotonic() + 5)
            self.assertFalse(worker.fence_active.is_set())
            self.assertFalse(temporary_paths[0].exists())
            self.assertEqual(worker.bounded_publication(time.monotonic() + 5)["generation"], "next")
        self.assertFalse(temporary_paths[1].exists())
        self.assertEqual(calls, ["--stage-and-publish", "--stage-and-publish"])


class PublisherFailureTest(unittest.TestCase):
    def test_the_childs_last_error_lines_reach_the_failure(self):
        command = [sys.executable, "-c",
                   "import sys; sys.stderr.write('x' * 10000 + '\\nValueError: std categories: std/new is in no category\\n'); sys.exit(1)"]
        with self.assertRaises(RuntimeError) as failure:
            run_publisher({}, command=command)
        message = str(failure.exception)
        self.assertTrue(message.startswith("publication subprocess failed: "))
        self.assertTrue(message.endswith("ValueError: std categories: std/new is in no category"))
        self.assertLess(len(message), 4096)

    def test_a_silent_failure_still_names_itself(self):
        with self.assertRaisesRegex(RuntimeError, "^publication subprocess failed$"):
            run_publisher({}, command=[sys.executable, "-c", "raise SystemExit(1)"])


class StdCategoriesPassedTest(unittest.TestCase):
    """Both publication paths hand the packaged standard library groups to the publisher."""

    def test_the_packaged_file_is_found_beside_the_scripts(self):
        self.assertTrue(STD_CATEGORIES.is_absolute())
        self.assertEqual(STD_CATEGORIES, Path(__file__).resolve().parent / "docs_std_categories.json")
        self.assertEqual(json.loads(STD_CATEGORIES.read_text())["schema"], 1)

    def test_in_process_publication_passes_the_packaged_categories(self):
        seen = []

        def publisher(bucket, std, source, target, plan_path, results, image, **kwargs):
            seen.append(kwargs)
            return {"published": False, "generation": "", "pointer": ""}

        with tempfile.TemporaryDirectory(prefix="std-groups-") as temp:
            root = Path(temp)
            (root / "compiler-target").write_text("test-target")
            worker = Worker(None, Store({}), FakeBuilder, root=root, publisher=publisher)
            with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                worker.publish(expected_generation=0)
        self.assertEqual([item["categories"] for item in seen], [STD_CATEGORIES])

    def test_publication_child_passes_the_packaged_categories(self):
        calls = []

        def publish(*args, **kwargs):
            calls.append(kwargs)
            return {"published": False, "generation": "", "pointer": ""}

        payload = {"bucket": "fixture", "std_dir": "/opt/docs/std", "catalog_source": "catalog",
                   "target": "test-target", "plan_path": None, "results_dir": None, "image": PIPELINE,
                   "pin_generation": None, "expected_generation": 0, "allowed_modules": None}
        stdin = types.SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode()))
        with patch("docs_remote_publish.publish", publish), patch("sys.stdin", stdin), \
             contextlib.redirect_stdout(io.StringIO()):
            publish_child()
        self.assertEqual([item["categories"] for item in calls], [STD_CATEGORIES])


@unittest.skipUnless(os.environ.get("DOCS_TEST_PUBLISH") == "1", "requires built store tools")
class StdGroupsPublicationTest(unittest.TestCase):
    """Each publication path writes a generation whose standard library carries the packaged groups."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="std-groups-")))
        (self.root / "std").mkdir()
        (self.root / "bin").mkdir()
        (self.root / "bin" / "docs_publish").symlink_to(Path(__file__).resolve().parent.parent / "bin" / "docs_publish")
        (self.root / "compiler-target").write_text("darwin-arm64")
        self.categories = write_std(self.root / "std", COMPILER)
        self.plan = self.root / "plan.json"
        self.plan.write_text(json.dumps({"schema": 1, "modules": []}))
        self.results = self.root / "results"
        self.results.mkdir()
        self.server = self.enterContext(FakeGCS())
        self.client = GCS("fixture", endpoint=self.server.endpoint, token=lambda: "test")
        self.enterContext(patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}))
        # The packaged file is found beside the scripts, wherever the worker runs.
        self.enterContext(contextlib.chdir(self.root))

    def worker(self):
        return Worker(self.stub_database(), self.client, FakeBuilder, root=self.root,
                      publisher=docs_remote_publish.publish)

    def stub_database(self):
        class Fence:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def set_generation(self, value):
                pass

        class EmptyCatalog:
            def query(self, sql, **variables):
                return "1"

            def publication_fence(self, holder):
                return Fence()

            def rows(self, sql, **variables):
                if "identity_changed_at" in sql:
                    return [{"active": False}]
                if any(text in sql for text in ("WITH ranked", "SELECT b.module,b.tag", "SELECT wanted.module",
                                                "SELECT m.module FROM docs_modules m")):
                    return []
                raise AssertionError(sql)

        return EmptyCatalog()

    def index(self, generation):
        return json.loads(self.client.get("index/" + generation + ".json")[0])

    def assert_groups(self, generation):
        standard = self.index(generation)["std"]
        groups = self.categories["categories"]
        self.assertGreater(len(groups), 1)
        self.assertEqual(len(standard["categories"]), len(groups))
        self.assertEqual(standard["categories"], groups)
        self.assertEqual(standard["summaries"], self.categories["summaries"])

    def test_in_process_publication_carries_the_groups(self):
        worker = Worker(None, self.client, FakeBuilder, root=self.root, publisher=docs_remote_publish.publish)
        result = worker.publish(self.plan, self.results, expected_generation=0)
        self.assertTrue(result["published"])
        self.assert_groups(result["generation"])

    def test_publication_child_carries_the_groups(self):
        real = docs_remote_publish.publish

        def publish_to_fixture(*args, **kwargs):
            return real(*args, gcs=self.client, publisher=self.root / "bin" / "docs_publish", **kwargs)

        payload = {"bucket": "fixture", "std_dir": str(self.root / "std"), "catalog_source": "catalog",
                   "target": "darwin-arm64", "plan_path": str(self.plan), "results_dir": str(self.results),
                   "image": PIPELINE, "pin_generation": None, "expected_generation": 0, "allowed_modules": None}
        stdin = types.SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode()))
        output = io.StringIO()
        with patch("docs_remote_publish.publish", publish_to_fixture), patch("sys.stdin", stdin), \
             contextlib.redirect_stdout(output):
            publish_child()
        result = json.loads(output.getvalue())
        self.assertTrue(result["published"])
        self.assert_groups(result["generation"])

    def test_unreadable_groups_fail_the_publication_and_write_nothing(self):
        worker = Worker(None, self.client, FakeBuilder, root=self.root, publisher=docs_remote_publish.publish)
        with patch("docs_worker.STD_CATEGORIES", self.root / "missing.json"):
            with self.assertRaises(FileNotFoundError):
                worker.publish(self.plan, self.results, expected_generation=0)
        self.assertIsNone(self.client.get("current"))
        self.assertFalse([call for call in self.server.calls if call[0] == "POST"])

    def test_next_publication_replaces_a_generation_published_without_groups(self):
        worker = self.worker()
        worker.holder = "one"
        with patch.object(worker, "check_fuse", lambda: worker.fuse.update(
                ok=True, generation=docs_remote_publish.parse_pointer(self.client.get("current")[0])[1], error="")):
            first = worker.publication()
            self.assertTrue(first["published"])
            self.assert_groups(first["generation"])
            pointer, current = self.client.get("current")
            legacy = self.index(first["generation"])
            del legacy["std"]["categories"], legacy["std"]["summaries"]
            legacy["generation"] = "legacy"
            data = json.dumps(legacy, separators=(",", ":")).encode()
            self.client.create("index/legacy.json", data)
            self.client.cas("current", b"index/legacy.json " + hashlib.sha256(data).hexdigest().encode() + b"\n", current)
            repaired = worker.publication()
            self.assertTrue(repaired["published"])
            self.assertNotIn(repaired["generation"], (first["generation"], "legacy"))
            self.assert_groups(repaired["generation"])
            self.assertFalse(worker.publication()["published"])


class WorkerHttpTest(unittest.TestCase):
    def test_health_and_idle_tick(self):
        class HealthyDB:
            def healthy(self):
                return True

        class IdleWorker:
            db = HealthyDB()

            def tick(self):
                return None

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.worker = IdleWorker()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = "http://127.0.0.1:" + str(server.server_port)
            with urllib.request.urlopen(base + "/health", timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response), {"ok": True})
            request = urllib.request.Request(base + "/tick", data=b"", method="POST")
            with urllib.request.urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 204)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class BuilderIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start()
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:" + str(cls.server.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def builder(self, objects, pipeline=PIPELINE):
        return Builder(self.url, pipeline, FakeBuilder.compiler, Store(objects),
                       token_provider=lambda _: "fixture")

    def test_admitted_build(self):
        key = "attest/" + FakeBuilder.revision + ".json"
        builder = self.builder({key: json.dumps({"pipeline": PIPELINE}).encode()})
        self.assertEqual(builder.admit(), FakeBuilder.revision)
        record, raw, _, seconds = builder.build(MODULE, TAG, COMMIT)
        self.assertEqual(record["mod"]["module"], MODULE)
        self.assertIsNotNone(raw)
        self.assertEqual(seconds, 1)

    def test_booting_builder_instance_is_waited_for_but_a_failed_one_is_not(self):
        builder = self.builder({})
        builder.revision = FakeBuilder.revision

        def unavailable(reason):
            return urllib.error.HTTPError(self.url, 503, "unavailable", {},
                                          io.BytesIO(json.dumps({"ok": False, "reason": reason}).encode()))

        booted = RuntimeError("reached the builder")
        with patch.object(builder, "_request", side_effect=[unavailable("startup in progress"), booted]) as request, \
                patch("docs_worker.time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "reached the builder"):
                builder.build(MODULE, TAG, COMMIT)
        self.assertEqual(request.call_count, 2)
        with patch.object(builder, "_request", side_effect=[unavailable("probe failed"), booted]) as request:
            with self.assertRaises(urllib.error.HTTPError):
                builder.build(MODULE, TAG, COMMIT)
        self.assertEqual(request.call_count, 1)

    def test_missing_attestation_or_wrong_pipeline(self):
        key = "attest/" + FakeBuilder.revision + ".json"
        for objects, pipeline in (({}, PIPELINE), ({key: b'{"pipeline":"wrong"}'}, PIPELINE),
                                  ({key: b'{"pipeline":"wrong"}'}, "d" * 64)):
            with self.subTest(objects=objects, pipeline=pipeline), self.assertRaises(ValueError):
                self.builder(objects, pipeline).admit()

    def test_invalid_builder_output_is_never_uploaded(self):
        class DB:
            def query(self, *args, **kwargs):
                return "3"

        store = Store({})
        builder = Builder(self.url, PIPELINE, FakeBuilder.compiler, store, token_provider=lambda _: "fixture")
        builder.revision = FakeBuilder.revision
        worker = Worker(DB(), store, builder)
        headers = Message()
        headers["Content-Type"] = "application/gzip"
        headers["X-Docs-Pipeline"] = PIPELINE
        headers["X-Docs-Compiler"] = COMPILER
        headers["X-Docs-Builder-Seconds"] = "1"
        raw = json.dumps({"package": MODULE, "compiler": COMPILER, "modules": [{"module": "pkg"}]}).encode()
        base = result_record(raw)
        bad = [b"x" * (24 * 1024 * 1024 + 1), response(extra="other")]
        for section, key, value in ((None, "tag", "v1.1.0"), (None, "commit", "d" * 40),
                                    ("build", "compiler", "other"), ("docs", "exports", "wrong"),
                                    ("docs", "bytes", 1), ("docs", "status", "unknown")):
            record = json.loads(json.dumps(base))
            (record if section is None else record[section])[key] = value
            bad.append(response(record, raw))
        bad.append(response(export=json.dumps({"package": "wrong", "compiler": COMPILER,
                                               "modules": [{}]}).encode()))
        bad.append(response(export=json.dumps({"package": MODULE, "compiler": "wrong",
                                               "modules": [{}]}).encode()))
        build = {"id": 1, "origin": "request", "attempts": 1, "day_attempts": 1, "kind": ""}
        for body in bad:
            with self.subTest(size=len(body)), patch.object(builder, "_request", return_value=(body, headers)):
                with self.assertRaises(ValueError):
                    record, export, log, seconds = builder.build(MODULE, TAG, COMMIT)
                    worker.complete_build(build, (record, export, log), seconds)
                self.assertEqual(store.objects, {})

    def test_unsafe_rejected(self):
        key = "attest/" + FakeBuilder.revision + ".json"
        FakeBuilder.unsafe = True
        try:
            with self.assertRaises(ValueError):
                self.builder({key: json.dumps({"pipeline": PIPELINE}).encode()}).admit()
        finally:
            FakeBuilder.unsafe = False


class DispatchAdmissionTest(unittest.TestCase):
    def test_invalid_builder_result_is_quarantined_not_retried(self):
        class DB:
            def lease(self, holder):
                return True

            def release(self, holder):
                pass

            def query(self, sql, **variables):
                return "1"

            def rows(self, sql, **variables):
                if "AS changed" in sql:
                    return [{"changed": False}]
                if " AS due" in sql:
                    return [{"due": False}]
                raise AssertionError(sql)

        class BuilderStub:
            compiler = FakeBuilder.compiler
            pipeline = PIPELINE

            def admit(self):
                pass

            def build(self, *args):
                raise ValueError("invalid export")

        worker = Worker(DB(), Store({}), BuilderStub(), publisher=lambda *args, **kwargs: None)
        build = {"module": MODULE, "tag": TAG, "commit_sha": COMMIT,
                 "attempts": 1, "day_attempts": 1, "kind": "", "origin": "request", "id": 1}
        with patch.object(worker, "claim", side_effect=[build, None, None]), \
             patch.object(worker, "resolve_requests"), patch.object(worker, "refresh_due_modules"), \
             patch.object(worker, "publication", return_value={"published": False}), \
             patch.object(worker, "quarantine_inflight") as quarantine, \
             patch.object(worker, "fail_transport") as retry, \
             patch("docs_worker.fetch_manifest", return_value="module " + MODULE):
            worker.tick()
        self.assertEqual(quarantine.call_args.args[0], build)
        retry.assert_not_called()

    def test_legacy_unclassified_application_never_reaches_builder(self):
        class DB:
            def lease(self, holder):
                return True

            def release(self, holder):
                pass

            def query(self, sql, **variables):
                return "1"

            def rows(self, sql, **variables):
                if "AS changed" in sql:
                    return [{"changed": False}]
                if " AS due" in sql:
                    return [{"due": False}]
                raise AssertionError(sql)

        class BuilderStub:
            compiler = FakeBuilder.compiler
            pipeline = PIPELINE

            def admit(self):
                pass

            def build(self, *args):
                raise AssertionError("application reached builder")

        worker = Worker(DB(), Store({}), BuilderStub(), publisher=lambda *args, **kwargs: None)
        build = {"module": MODULE, "tag": TAG, "commit_sha": COMMIT,
                 "attempts": 1, "day_attempts": 1, "kind": "", "origin": "request", "id": 1}
        with patch.object(worker, "claim", side_effect=[build, None]), \
             patch.object(worker, "resolve_requests"), patch.object(worker, "refresh_due_modules"), \
             patch.object(worker, "publication", return_value={"published": False}), \
             patch.object(worker, "complete_build") as completed, \
             patch("docs_worker.fetch_manifest", return_value="module " + MODULE + "\nkind application") as fetch:
            worker.tick()
        fetch.assert_called_once_with(MODULE, COMMIT)
        record = completed.call_args.args[1][0]
        self.assertTrue(record["docs"]["reason"].startswith("application:"))


class CatalogDiscovery(unittest.TestCase):
    def test_catalog_discovery_checks_each_pinned_commit(self):
        class DB:
            def rows(self, sql, **variables):
                return [{"source": "catalog", "kind": "package"}]

            def query(self, sql, **variables):
                self.saved = variables

        db = DB()
        worker = Worker(db, Store({}), FakeBuilder)
        with patch("docs_worker.remote_versions", return_value=[{"tag": TAG, "object": COMMIT}]), \
             patch("docs_worker.fetch_manifest", return_value="module " + MODULE) as fetch:
            worker.discover(MODULE)
        fetch.assert_called_once_with(MODULE, COMMIT)
        self.assertEqual(db.saved["kind"], "package")
        self.assertEqual(json.loads(db.saved["versions"])[0]["tag"], TAG)


class ManifestValidation(unittest.TestCase):
    def test_application(self):
        self.assertEqual(manifest_identity("module github.com/example/pkg\nkind application\n", MODULE),
                         (True, "application", ""))

    def test_invalid_kind_defaults_to_package(self):
        self.assertEqual(manifest_identity("module github.com/example/pkg\nkind script\n", MODULE),
                         (True, "package", ""))

    def test_module_mismatch(self):
        valid, _, reason = manifest_identity("module github.com/example/other\n", MODULE)
        self.assertFalse(valid)
        self.assertIn("github.com/example/other", reason)


class ResultValidation(unittest.TestCase):
    def check(self, body):
        return validate_result(body, MODULE, TAG, COMMIT, COMPILER, PIPELINE)

    def test_valid(self):
        self.assertEqual(self.check(response())[0]["tag"], TAG)

    def test_extra_symlink(self):
        with self.assertRaises(ValueError):
            self.check(response(extra="other"))

    def test_unexpected_regular_member(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            for name in ("record.json", "build.log", "extra"):
                item = tarfile.TarInfo(name)
                item.size = 2
                archive.addfile(item, io.BytesIO(b"{}"))
        with self.assertRaises(ValueError):
            self.check(output.getvalue())

    def test_oversized_record(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            data = b" " * (1024 * 1024 + 1)
            item = tarfile.TarInfo("record.json")
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
        with self.assertRaises(ValueError):
            self.check(output.getvalue())

    def test_structurally_invalid_result_rejected_before_upload(self):
        export = json.dumps({"package": MODULE, "compiler": COMPILER, "modules": [{"module": "pkg"}]}).encode()
        for field in ("date", "mod", "install", "imports"):
            record = result_record(export)
            del record[field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(response(record, export))
        malformed_export = json.dumps({"package": MODULE, "compiler": COMPILER, "modules": [{}]}).encode()
        with self.assertRaises(ValueError):
            self.check(response(result_record(malformed_export), malformed_export))
        for entry in ({"kind": "root", "module": "pkg", "line": "import pkg"},
                      {"kind": "root", "module": "", "line": "import pkg", "ok": True}):
            record = result_record(export)
            record["imports"] = [entry]
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.check(response(record, export))

    def test_wrong_record_compiler(self):
        with self.assertRaises(ValueError):
            validate_result(response(), MODULE, TAG, COMMIT, "9.9.9", PIPELINE)

    def test_wrong_tag_or_commit(self):
        for tag, commit in (("v1.2.0", COMMIT), (TAG, "c" * 40)):
            with self.subTest(tag=tag, commit=commit), self.assertRaises(ValueError):
                validate_result(response(), MODULE, tag, commit, COMPILER, PIPELINE)

    def test_export_package_and_compiler(self):
        for field in ("package", "compiler"):
            doc = {"package": MODULE, "compiler": COMPILER, "modules": [{}]}
            doc[field] = "wrong"
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(response(export=json.dumps(doc).encode()))

    def test_record_disagreement(self):
        raw = json.dumps({"package": MODULE, "compiler": COMPILER, "modules": [{"module": "pkg"}]}).encode()
        base = result_record(raw)
        for field, value in (("status", "unknown"), ("exports", "bad"), ("bytes", 1)):
            record = json.loads(json.dumps(base))
            record["docs"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(response(record, raw))
    def test_oversized_response(self):
        with self.assertRaises(ValueError):
            self.check(b"x" * (24 * 1024 * 1024 + 1))


@unittest.skipUnless(os.environ.get("DOCS_TEST_DATABASE_URL"), "requires isolated PostgreSQL")
class PostgresIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Database(os.environ["DOCS_TEST_DATABASE_URL"])
        root = Path(os.environ.get("DOCS_TEST_MIGRATIONS_ROOT", str(Path(__file__).resolve().parent.parent)))
        for name in ("20261215000000_create_catalog.sql",
                     "20261216000000_create_docs_pipeline.sql",
                     "20261216000100_catalog_kind.sql"):
            sql = (root / "db" / "migrations" / name).read_text().split("-- +miyrate Down")[0]
            cls.db.query(sql)

    def setUp(self):
        self.db.query("""
            TRUNCATE docs_requests,docs_builds,docs_modules,docs_budget RESTART IDENTITY CASCADE;
            UPDATE docs_settings SET lease_holder='',lease_until=NULL,capacity_until=NULL;
        """)
        self.store = Store({})
        self.builder = Builder("http://localhost", PIPELINE, FakeBuilder.compiler, self.store,
                               token_provider=lambda _: "fixture")
        self.worker = Worker(self.db, self.store, self.builder, requests=True)
        manifest_patch = patch("docs_worker.fetch_manifest", side_effect=lambda module, revision: "module " + module)
        manifest_patch.start()
        self.addCleanup(manifest_patch.stop)

    def module(self):
        self.db.query("""
            INSERT INTO docs_modules(module,source,repo,name,kind)
            VALUES (:'module','request','https://github.com/example/pkg','pkg','package')
        """, module=MODULE)

    def test_large_database_value_uses_stdin(self):
        value = "x" * 300000
        self.assertEqual(self.db.query("SELECT length(:'record');", record=value), "300000")

    def test_database_role_status_and_forbidden_column(self):
        self.db.query("CREATE ROLE p4_worker_fixture LOGIN PASSWORD 'fixture'; GRANT docs_worker TO p4_worker_fixture;")
        parts = urlsplit(os.environ["DOCS_TEST_DATABASE_URL"])
        address = "p4_worker_fixture:fixture@" + parts.hostname
        if parts.port:
            address += ":" + str(parts.port)
        login = Database(urlunsplit((parts.scheme, address, parts.path, parts.query, "")))
        try:
            self.assertTrue(login.healthy())
            self.assertTrue(login.roles_ok())
            worker = Worker(login, self.store, self.builder)
            self.assertEqual(worker.status()["db"], {"ok": True, "roles_ok": True})
            self.db.query("GRANT SELECT(name) ON packages TO docs_worker")
            self.assertFalse(login.roles_ok())
        finally:
            self.db.query("REVOKE SELECT(name) ON packages FROM docs_worker; DROP ROLE p4_worker_fixture;")

    def test_single_lease(self):
        self.assertTrue(self.db.lease("one"))
        self.assertFalse(self.db.lease("two"))
        self.db.release("one")
        self.assertTrue(self.db.lease("two"))

    def test_publication_fence_serializes_lease_and_settings(self):
        self.assertTrue(self.db.lease("one"))
        done = threading.Event()
        result = []

        def contend():
            self.db.query("SELECT 1 FROM docs_settings FOR UPDATE")
            result.append(self.db.lease("two"))
            done.set()

        with self.db.publication_fence("one") as fence:
            thread = threading.Thread(target=contend)
            thread.start()
            self.assertFalse(done.wait(0.2))
            fence.set_generation("gen-one")
        thread.join(5)
        self.assertTrue(done.is_set())
        self.assertEqual(result, [False])
        self.assertEqual(self.db.rows("SELECT generation FROM docs_settings")[0]["generation"], "gen-one")
        self.db.release("one")
        self.assertTrue(self.db.lease("two"))
        with self.assertRaises(RuntimeError):
            with self.db.publication_fence("one"):
                self.fail("stale holder acquired publication fence")
        self.assertEqual(self.db.rows("SELECT generation FROM docs_settings")[0]["generation"], "gen-one")

    def test_concurrent_ticks_reject_second(self):
        entered, finish = threading.Event(), threading.Event()

        class BlockingBuilder:
            compiler = FakeBuilder.compiler
            pipeline = PIPELINE

            def admit(self):
                entered.set()
                if not finish.wait(10):
                    raise RuntimeError("fixture timeout")

        first = Worker(self.db, self.store, BlockingBuilder(), publisher=lambda *args, **kwargs: None)
        second = Worker(self.db, self.store, BlockingBuilder(), publisher=lambda *args, **kwargs: None)
        errors = []

        def run():
            try:
                first.tick()
            except Exception as error:
                errors.append(error)

        with patch.object(first, "publication", return_value={"published": False}):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertIsNone(second.tick())
            finally:
                finish.set()
                thread.join()
        self.assertEqual(errors, [])

    def test_publication_timeout_then_next_tick_succeeds(self):
        class HealthyBuilder:
            compiler = FakeBuilder.compiler
            pipeline = PIPELINE

            def admit(self):
                return "fixture"

        worker = Worker(self.db, self.store, HealthyBuilder(), publisher=lambda *args, **kwargs: None)
        with tempfile.TemporaryDirectory(prefix="p4-timeout-") as temp:
            pointer = Path(temp) / "current"
            commands = [
                [sys.executable, "-c", "import time; time.sleep(60)"],
                [sys.executable, "-c",
                 "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('next'); "
                 "print('{\"published\":true,\"generation\":\"next\"}')", str(pointer)],
            ]

            def publication(deadline=None):
                command = commands.pop(0)
                return run_publisher({}, timeout=0.1 if commands else 5, command=command)

            with patch.object(worker, "publication", side_effect=publication):
                with self.assertRaises(TimeoutError):
                    worker.tick()
                self.assertFalse(pointer.exists())
                result = worker.tick()
            self.assertTrue(result["publication"]["published"])
            self.assertEqual(result["publication"]["generation"], "next")
            self.assertEqual(pointer.read_text(), "next")

    def test_budget_reservation_settlement_and_capacity(self):
        self.module()
        self.db.query("""
            INSERT INTO docs_builds(module,tag,commit_sha,compiler,pipeline,origin,priority)
            VALUES (:'module',:'tag',:'commit',:'compiler',:'pipeline','request',3)
        """, module=MODULE, tag=TAG, commit=COMMIT, compiler=COMPILER, pipeline=PIPELINE)
        self.assertTrue(self.db.lease("one"))
        build = self.worker.claim("one")
        self.assertEqual(build["state"], "building")
        self.worker.fail_transport(build, 7)
        budgets = self.db.rows("SELECT bucket,seconds FROM docs_budget ORDER BY bucket")
        self.assertEqual({row["seconds"] for row in budgets}, {7})
        self.db.query("UPDATE docs_builds SET next_attempt_at=now()-interval '1 second'")
        self.worker.budgets = (900, 900, 900)
        self.assertIsNone(self.worker.claim("one"))
        self.assertTrue(self.db.rows("SELECT capacity_until IS NOT NULL AS set FROM docs_settings")[0]["set"])

    def test_scoped_budget_exhaustion_does_not_block_affordable_catalog(self):
        self.module()
        other = "github.com/other/pkg"
        self.db.query("""
            INSERT INTO docs_modules(module,source,repo,name)
              VALUES (:'other','catalog','other/pkg','other');
            INSERT INTO docs_builds(module,tag,commit_sha,compiler,pipeline,origin,priority)
              VALUES (:'module',:'tag',:'commit',:'compiler',:'pipeline','request',3),
                     (:'other',:'tag',:'commit',:'compiler',:'pipeline','catalog',1);
            INSERT INTO docs_budget(day,bucket,seconds)
              VALUES ((now() AT TIME ZONE 'UTC')::date,'owner:example',7200);
        """, module=MODULE, other=other, tag=TAG, commit=COMMIT, compiler=COMPILER, pipeline=PIPELINE)
        self.assertTrue(self.db.lease("one"))
        build = self.worker.claim("one")
        self.assertEqual(build["module"], other)
        self.assertFalse(self.db.rows("SELECT capacity_until IS NOT NULL AS set FROM docs_settings")[0]["set"])

    def test_request_budget_exhaustion_does_not_block_catalog(self):
        self.module()
        self.db.query("""
            INSERT INTO docs_builds(module,tag,commit_sha,compiler,pipeline,origin,priority)
              VALUES (:'module',:'tag',:'commit',:'compiler',:'pipeline','request',3),
                     (:'module','v1.0.1',:'commit',:'compiler',:'pipeline','catalog',1);
            INSERT INTO docs_budget(day,bucket,seconds)
              VALUES ((now() AT TIME ZONE 'UTC')::date,'request',14400);
        """, module=MODULE, tag=TAG, commit=COMMIT, compiler=COMPILER, pipeline=PIPELINE)
        self.assertTrue(self.db.lease("one"))
        build = self.worker.claim("one")
        self.assertEqual(build["origin"], "catalog")
        self.assertFalse(self.db.rows("SELECT capacity_until IS NOT NULL AS set FROM docs_settings")[0]["set"])

    def test_legacy_refreshed_negatives_are_ranked_with_pending_caps(self):
        self.db.query("""
            INSERT INTO docs_requests(module,tag,state,reason_kind,requested_at,updated_at)
            SELECT 'github.com/example/pkg'||n,'','invalid','not_found',
                   '2020-01-02'::timestamptz + n * interval '1 second','2020-01-01'::timestamptz
            FROM generate_series(1,21) n;
            INSERT INTO docs_requests(module,tag,state,reason_kind,requested_at,updated_at)
              VALUES ('github.com/example/stale','','invalid','not_found',
                      '2020-01-01'::timestamptz,'2020-01-01'::timestamptz);
        """)
        with patch("docs_worker.remote_versions", side_effect=FileNotFoundError()):
            self.worker.resolve_requests()
        rows = self.db.rows("""
            SELECT module,requested_at>updated_at AS due FROM docs_requests ORDER BY module
        """)
        self.assertEqual(sum(row["due"] for row in rows), 1)
        self.assertTrue(next(row for row in rows if row["module"].endswith("pkg21"))["due"])
        self.assertFalse(next(row for row in rows if row["module"].endswith("stale"))["due"])

    def test_legacy_refresh_beyond_global_capacity_is_not_run(self):
        self.db.query("""
            INSERT INTO docs_requests(module,tag,state,requested_at,next_attempt_at)
            SELECT 'github.com/o'||(n/20)||'/pkg'||n,'','queued',
                   '2020-01-01'::timestamptz + n * interval '1 second',now()+interval '1 day'
            FROM generate_series(0,499) n;
            INSERT INTO docs_requests(module,tag,state,reason_kind,requested_at,updated_at)
              VALUES ('github.com/last/pkg','','invalid','not_found',
                      '2020-02-01'::timestamptz,'2020-01-01'::timestamptz);
        """)
        with patch("docs_worker.remote_versions", side_effect=FileNotFoundError()) as remote:
            self.worker.resolve_requests()
        remote.assert_not_called()
        row = self.db.rows("SELECT state,requested_at>updated_at AS due FROM docs_requests WHERE module='github.com/last/pkg'")[0]
        self.assertEqual(row, {"state": "invalid", "due": True})

    def test_transport_failure_backoff_schedule(self):
        self.module()
        self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT}], "package")
        self.assertTrue(self.db.lease("one"))
        for expected in (60, 600, 3600):
            build = self.worker.claim("one")
            self.worker.fail_transport(build, 1)
            row = self.db.rows("""
                SELECT EXTRACT(EPOCH FROM (next_attempt_at-now())) AS remaining FROM docs_builds
            """)[0]
            self.assertGreater(float(row["remaining"]), expected - 10)
            self.assertLessEqual(float(row["remaining"]), expected)
            self.db.query("UPDATE docs_builds SET next_attempt_at=now()-interval '1 second'")

    def test_discovery_tracks_selected_versions(self):
        self.module()
        first = [{"tag": TAG, "object": COMMIT}]
        self.worker.discover(MODULE, first, "package")
        self.worker.discover(MODULE, [{"tag": "v1.1.0", "object": "d" * 40}], "package")
        rows = self.db.rows("SELECT tag,selected FROM docs_builds ORDER BY tag")
        self.assertEqual(rows, [{"tag": TAG, "selected": False}, {"tag": "v1.1.0", "selected": True}])

    def test_compile_failure_gets_retry_after_transport_failure(self):
        self.module()
        self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT}], "package")
        self.assertTrue(self.db.lease("one"))
        build = self.worker.claim("one")
        self.worker.fail_transport(build, 1)
        self.db.query("UPDATE docs_builds SET next_attempt_at=now()-interval '1 second'")
        build = self.worker.claim("one")
        record = {"docs": {"status": "failed", "kind": "compile", "reason": "compile failed"}}
        self.worker.complete_build(build, (record, None, b""), 1)
        rows = self.db.rows("SELECT state,attempts,day_attempts,kind FROM docs_builds")
        self.assertEqual(rows[0], {"state": "queued", "attempts": 1, "day_attempts": 2, "kind": "compile"})
        self.db.query("UPDATE docs_builds SET next_attempt_at=now()-interval '1 second'")
        build = self.worker.claim("one")
        self.worker.complete_build(build, (record, None, b""), 1)
        rows = self.db.rows("SELECT state,attempts,day_attempts,kind FROM docs_builds")
        self.assertEqual(rows[0], {"state": "failed", "attempts": 2, "day_attempts": 3, "kind": "compile"})

    def test_each_release_is_classified_by_its_immutable_commit(self):
        self.module()
        old = "d"*40
        versions = [{"tag": "v1.1.0", "object": COMMIT}, {"tag": TAG, "object": old}]

        def manifests(module, revision):
            return "module " + module + ("\nkind application" if revision == old else "")

        with patch("docs_worker.fetch_manifest", side_effect=manifests) as fetch:
            self.worker.discover(MODULE, versions, "package")
        self.assertEqual([call.args[1] for call in fetch.call_args_list], [COMMIT, old])
        rows = self.db.rows("SELECT tag,state,kind,reason,selected FROM docs_builds ORDER BY tag")
        app = rows[0]
        self.assertEqual((app["tag"], app["state"], app["kind"], app["selected"]),
                         (TAG, "failed", "rejected", False))
        self.assertTrue(app["reason"].startswith("application:"))
        self.assertEqual(rows[1]["state"], "queued")
        self.assertTrue(rows[1]["selected"])
        self.assertTrue(self.db.lease("one"))
        self.assertEqual(self.worker.claim("one")["tag"], "v1.1.0")

    def test_requested_application_release_resolves_application(self):
        self.module()
        old = "d"*40
        versions = [{"tag": "v1.1.0", "object": COMMIT}, {"tag": TAG, "object": old}]
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module',:'tag')",
                      module=MODULE, tag=TAG)

        def manifests(module, revision):
            return "module " + module + ("\nkind application" if revision == old else "")

        with patch("docs_worker.remote_versions", return_value=versions), \
             patch("docs_worker.fetch_manifest", side_effect=manifests):
            self.worker.resolve_requests()
        self.assertEqual(self.db.rows("SELECT state,reason_kind FROM docs_requests")[0],
                         {"state": "invalid", "reason_kind": "application"})

    def test_bad_pinned_manifest_is_final_rejected_but_selected(self):
        self.module()
        with patch("docs_worker.fetch_manifest", return_value=None):
            self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT}], "package")
        row = self.db.rows("SELECT state,kind,reason,selected,record FROM docs_builds")[0]
        self.assertEqual((row["state"], row["kind"], row["selected"]), ("failed", "rejected", True))
        self.assertTrue(row["reason"].startswith("not_module:"))
        self.assertFalse(json.loads(row["record"])["docs"]["retryable"])

    def test_application_rejection_is_final_and_resolves_request(self):
        self.module()
        self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT}], "package")
        self.assertTrue(self.db.lease("one"))
        build = self.worker.claim("one")
        self.db.query("INSERT INTO docs_requests(module,tag,state,build_id) VALUES (:'module','', 'linked',:'id'::bigint)",
                      module=MODULE, id=build["id"])
        record = {"docs": {"status": "failed", "kind": "rejected",
                           "reason": "application: manifest declares kind application", "retryable": False}}
        self.worker.complete_build(build, (record, None, b""), 1)
        row = self.db.rows("SELECT state,kind,selected FROM docs_builds")[0]
        self.assertEqual(row, {"state": "failed", "kind": "rejected", "selected": False})
        self.assertEqual(self.db.rows("SELECT state,reason_kind FROM docs_requests")[0],
                         {"state": "invalid", "reason_kind": "application"})

    def test_nonretryable_compile_result_is_final(self):
        self.module()
        self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT}], "package")
        self.assertTrue(self.db.lease("one"))
        build = self.worker.claim("one")
        record = {"docs": {"status": "failed", "kind": "compile", "reason": "bad", "retryable": False}}
        self.worker.complete_build(build, (record, None, b""), 1)
        self.assertEqual(self.db.rows("SELECT state FROM docs_builds")[0]["state"], "failed")

    def test_bad_build_quarantine_preserves_other_queue(self):
        self.module()
        self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT},
                                      {"tag": "v1.0.1", "object": "d"*40}], "package")
        self.assertTrue(self.db.lease("one"))
        bad = self.worker.claim("one")
        self.worker.quarantine_inflight(bad, 7)
        row = self.db.rows("SELECT state,selected FROM docs_builds WHERE id=:'id'::bigint", id=bad["id"])[0]
        self.assertEqual(row, {"state": "failed", "selected": False})
        self.assertIsNotNone(self.worker.claim("one"))

    def test_selected_commit_wins_over_later_finished_old_commit(self):
        self.module()
        self.db.query("""
            INSERT INTO docs_builds(module,tag,commit_sha,compiler,pipeline,origin,priority,selected,record,finished_at)
            VALUES (:'module',:'tag',:'commit',:'compiler',:'pipeline','request',1,true,'{}',now()-interval '1 hour'),
                   (:'module',:'tag',:'old',:'compiler',:'pipeline','request',1,false,'{}',now())
        """, module=MODULE, tag=TAG, commit=COMMIT, old="d"*40, compiler=COMPILER, pipeline=PIPELINE)
        self.assertEqual(self.worker.selected_results()[0]["commit_sha"], COMMIT)
        self.db.query("UPDATE docs_builds SET record=NULL WHERE selected")
        self.assertEqual(self.worker.selected_results()[0]["commit_sha"], "d"*40)

    def test_daily_attempt_cap(self):
        self.module()
        self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT}], "package")
        self.db.query("""
            UPDATE docs_builds SET attempt_day=(now() AT TIME ZONE 'UTC')::date,
              day_attempts=6, next_attempt_at=now()-interval '1 second'
        """)
        self.assertTrue(self.db.lease("one"))
        self.assertIsNone(self.worker.claim("one"))
        result = self.db.rows("SELECT next_attempt_at>now()+interval '1 minute' AS deferred FROM docs_builds")
        self.assertTrue(result[0]["deferred"])

    def test_disabled_requests_remain_queued(self):
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
        self.worker.requests = False
        with patch("docs_worker.remote_versions") as remote:
            self.worker.resolve_requests()
        remote.assert_not_called()
        self.assertEqual(self.db.rows("SELECT state FROM docs_requests")[0]["state"], "queued")

    def test_hidden_request_never_discovers(self):
        self.module()
        self.db.query("UPDATE docs_modules SET hidden=true")
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
        with patch("docs_worker.remote_versions") as remote:
            self.worker.resolve_requests()
        remote.assert_not_called()
        self.assertEqual(self.db.rows("SELECT reason_kind FROM docs_requests")[0]["reason_kind"], "hidden")

    def test_hidden_unknown_module_never_discovers(self):
        self.db.query("INSERT INTO overrides(repo,hidden) VALUES ('example/pkg',1)")
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
        with patch("docs_worker.remote_versions") as remote:
            self.worker.resolve_requests()
        remote.assert_not_called()
        self.assertEqual(self.db.rows("SELECT reason_kind FROM docs_requests")[0]["reason_kind"], "hidden")
        self.db.query("DELETE FROM overrides WHERE repo='example/pkg'")

    def test_upstream_error_and_not_found(self):
        for error, expected in ((FileNotFoundError(), "not_found"), (RuntimeError(), "upstream_error")):
            self.db.query("DELETE FROM docs_requests")
            self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
            with patch("docs_worker.remote_versions", side_effect=error):
                self.worker.resolve_requests()
            row = self.db.rows("SELECT state,reason_kind,attempts,next_attempt_at IS NOT NULL AS deferred FROM docs_requests")[0]
            self.assertEqual(row["reason_kind"], expected)
            if expected == "upstream_error":
                self.assertEqual((row["state"], row["attempts"], row["deferred"]), ("queued", 1, True))
            else:
                self.assertEqual(row["state"], "invalid")

    def test_malformed_manifest_is_terminal_and_does_not_hold_a_slot(self):
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
        versions = [{"tag": TAG, "object": COMMIT}]
        with patch("docs_worker.remote_versions", return_value=versions), \
             patch("docs_worker.fetch_manifest", side_effect=ValueError("invalid UTF-8")):
            self.worker.resolve_requests()
        row = self.db.rows("SELECT state,reason_kind,next_attempt_at FROM docs_requests")[0]
        self.assertEqual(row, {"state": "invalid", "reason_kind": "not_module", "next_attempt_at": None})

    def test_transient_retries_expire_and_recheck_resets_attempts(self):
        self.db.query("INSERT INTO docs_requests(module,tag,attempts) VALUES (:'module','',3)", module=MODULE)
        with patch("docs_worker.remote_versions", side_effect=RuntimeError("unavailable")):
            self.worker.resolve_requests()
            row = self.db.rows("SELECT state,reason_kind,attempts,next_attempt_at FROM docs_requests")[0]
            self.assertEqual(row, {"state": "invalid", "reason_kind": "upstream_error",
                                   "attempts": 4, "next_attempt_at": None})
            self.db.query("""
                UPDATE docs_requests SET updated_at=now()-interval '2 days',requested_at=now()
            """)
            self.worker.resolve_requests()
        row = self.db.rows("SELECT state,attempts,next_attempt_at IS NOT NULL AS retrying FROM docs_requests")[0]
        self.assertEqual(row, {"state": "queued", "attempts": 1, "retrying": True})

    def test_old_transient_request_expires_without_more_retries(self):
        self.db.query("""
            INSERT INTO docs_requests(module,tag,requested_at)
            VALUES (:'module','',now()-interval '25 hours')
        """, module=MODULE)
        with patch("docs_worker.remote_versions", side_effect=RuntimeError("unavailable")):
            self.worker.resolve_requests()
        self.assertEqual(self.db.rows("SELECT state,reason_kind FROM docs_requests")[0],
                         {"state": "invalid", "reason_kind": "upstream_error"})

    def test_outside_newest_eight(self):
        versions = [{"tag": f"v1.0.{i}", "object": COMMIT} for i in range(9, 0, -1)]
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','v1.0.1')", module=MODULE)
        with patch("docs_worker.remote_versions", return_value=versions), \
             patch("docs_worker.fetch_manifest", return_value="module github.com/example/pkg"):
            self.worker.resolve_requests()
        self.assertEqual(self.db.rows("SELECT reason_kind FROM docs_requests")[0]["reason_kind"], "outside_window")

    def test_known_release_links_without_github(self):
        self.module()
        self.worker.discover(MODULE, [{"tag": TAG, "object": COMMIT}], "package")
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
        with patch("docs_worker.remote_versions") as remote:
            self.worker.resolve_requests()
        remote.assert_not_called()
        self.assertEqual(self.db.rows("SELECT state FROM docs_requests")[0]["state"], "linked")

    def test_linked_request(self):
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
        versions = [{"tag": TAG, "object": COMMIT}]
        with patch("docs_worker.remote_versions", return_value=versions), \
             patch("docs_worker.fetch_manifest", return_value="module github.com/example/pkg"):
            self.worker.resolve_requests()
        result = self.db.rows("SELECT state,build_id FROM docs_requests")
        self.assertEqual(result[0]["state"], "linked")
        self.assertIsNotNone(result[0]["build_id"])

    @unittest.skipUnless(os.environ.get("DOCS_TEST_PUBLISH") == "1", "requires built store tools")
    def test_backfill_publishes_valid_unlisted_generation(self):
        with tempfile.TemporaryDirectory(prefix="p4-publication-") as temp:
            root = Path(temp)
            (root / "std").mkdir()
            (root / "bin").mkdir()
            mount = root / "mount"
            mount.mkdir()
            for name in ("docs_publish", "docs_read_current"):
                (root / "bin" / name).symlink_to(Path(__file__).resolve().parent.parent / "bin" / name)
            (root / "compiler-target").write_text("darwin-arm64")
            categories = write_std(root / "std", COMPILER)
            store = Store({}, mount)
            server = start()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                attestation = "attest/" + FakeBuilder.revision + ".json"
                store.create(attestation, json.dumps({"pipeline": PIPELINE}).encode())
                builder = Builder("http://127.0.0.1:" + str(server.server_port),
                                  PIPELINE, FakeBuilder.compiler, store, token_provider=lambda _: "fixture")
                from docs_remote_publish import publish, publish_filtered
                worker = Worker(self.db, store, builder, requests=True, root=root, docs_dir=mount,
                                publisher=publish, filtered_publisher=publish_filtered)
                self.db.query("""
                    INSERT INTO categories(slug,name,description,icon,position)
                    VALUES ('fixture','Fixture','','',1);
                    INSERT INTO packages(slug,name,module,repo,category,source,usage,distribution)
                    VALUES ('fixture','Package',:'module','https://github.com/example/pkg','fixture','github','','GitHub');
                """, module=MODULE)
                versions = [{"tag": TAG, "object": COMMIT}]
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}), \
                     patch("docs_worker.remote_versions", return_value=versions), \
                     patch("docs_worker.fetch_manifest", return_value="module github.com/example/pkg"):
                    result = worker.tick()
                self.assertTrue(result["publication"]["published"])
                original_generation = result["publication"]["generation"]
                env = dict(os.environ, DOCS_DIR=str(mount))
                output = subprocess.run([str(root / "bin" / "docs_read_current")],
                                        env=env, text=True, capture_output=True, check=True)
                index = json.loads(output.stdout.splitlines()[0])
                package = index["modules"][0]
                self.assertEqual(package["module"], MODULE)
                self.assertEqual(package["repo"], "github.com/example/pkg")
                self.assertTrue(package.get("listed", True))
                self.assertEqual(index["std"]["categories"], categories["categories"])
                self.assertEqual(index["std"]["summaries"], categories["summaries"])
                other = "github.com/example/other"
                self.db.query("""
                    INSERT INTO docs_modules(module,source,repo,name,kind)
                    VALUES (:'module','request','example/other','other','package')
                """, module=other)
                worker.discover(other, versions, "package")
                self.assertTrue(self.db.lease("two"))
                worker.holder = "two"
                build = worker.claim("two")
                record, export, log, seconds = builder.build(other, TAG, COMMIT)
                worker.complete_build(build, (record, export, log), seconds)
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                    result = worker.publication()
                self.assertTrue(result["published"])
                second_generation = result["generation"]
                output = subprocess.run([str(root / "bin" / "docs_read_current")],
                                        env=env, text=True, capture_output=True, check=True)
                index = json.loads(output.stdout.splitlines()[0])
                package = next(item for item in index["modules"] if item["module"] == other)
                self.assertIs(package["listed"], False)
                worker.pipeline = "d" * 64
                self.db.query("UPDATE docs_modules SET discovery='pending'")
                self.db.query("UPDATE docs_settings SET identity_changed_at=now()")
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                    rebuilding = worker.publication()
                # A new builder image is not held back by what it has not rebuilt yet.
                self.assertNotIn("held", rebuilding)
                fresh = "github.com/example/fresh"
                self.db.query("""
                    INSERT INTO docs_modules(module,source,repo,name,kind)
                    VALUES (:'module','request','example/fresh','fresh','package')
                """, module=fresh)
                self.assertTrue(self.db.lease("two"))
                worker.discover(fresh, versions, "package")
                build = worker.claim("two")
                self.assertEqual(build["module"], fresh)
                export = json.dumps({"package": fresh, "compiler": worker.compiler,
                                     "modules": [{"module": "pkg"}]}).encode()
                record = result_record(export)
                record["mod"]["module"] = fresh
                record["build"]["image"] = worker.pipeline
                worker.complete_build(build, (record, export, b""), 1)
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                    mixed = worker.publication()
                # The new build goes out at once, beside the versions still carried over.
                self.assertTrue(mixed["published"], mixed)
                output = subprocess.run([str(root / "bin" / "docs_read_current")],
                                        env=env, text=True, capture_output=True, check=True)
                index = json.loads(output.stdout.splitlines()[0])
                self.assertEqual({item["module"]: [release["tag"] for release in item["versions"]]
                                  for item in index["modules"]}, {MODULE: [TAG], other: [TAG], fresh: [TAG]})
                before = (mount / "current").read_bytes()
                compiler = worker.compiler
                worker.compiler = "99.0.0"
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                    held = worker.publication()
                # One index names one compiler, so a new one waits for the rebuild.
                self.assertTrue(held["held"])
                self.assertEqual((mount / "current").read_bytes(), before)
                worker.compiler = compiler
                worker.pipeline = PIPELINE
                self.db.release("two")
                worker.holder = None
                builder.revision = None
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture",
                                             "DOCS_PIN_GENERATION": original_generation}):
                    pinned = worker.tick()
                self.assertTrue(pinned["published"])
                output = subprocess.run([str(root / "bin" / "docs_read_current")],
                                        env=env, text=True, capture_output=True, check=True)
                self.assertEqual(json.loads(output.stdout.splitlines()[0])["generation"], original_generation)
                self.db.query("UPDATE docs_modules SET hidden=true WHERE module=:'module'", module=MODULE)
                self.assertTrue(self.db.lease("three"))
                worker.holder = "three"
                worker.pipeline = "d"*64
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture"}):
                    moderated = worker.publication()
                self.assertTrue(moderated["published"])
                output = subprocess.run([str(root / "bin" / "docs_read_current")],
                                        env=env, text=True, capture_output=True, check=True)
                self.assertEqual(json.loads(output.stdout.splitlines()[0])["modules"], [])
                self.db.release("three")
                worker.holder = None
                with patch.dict(os.environ, {"DOCS_BUCKET": "fixture", "DOCS_PIN_GENERATION": second_generation}):
                    filtered_pin = worker.tick()
                self.assertTrue(filtered_pin["published"])
                output = subprocess.run([str(root / "bin" / "docs_read_current")],
                                        env=env, text=True, capture_output=True, check=True)
                modules = json.loads(output.stdout.splitlines()[0])["modules"]
                self.assertEqual([item["module"] for item in modules], [other])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_request_outcomes(self):
        cases = [
            ([], None, "", "no_releases"),
            ([{"tag": TAG, "object": COMMIT}], None, "", "not_module"),
            ([{"tag": TAG, "object": COMMIT}], "module github.com/example/pkg\nkind application", "", "application"),
            ([{"tag": TAG, "object": COMMIT}], "module github.com/example/pkg", "v1.1.0", "version_not_found"),
        ]
        for versions, manifest, requested, expected in cases:
            with self.subTest(expected=expected):
                self.db.query("DELETE FROM docs_requests; DELETE FROM docs_builds; DELETE FROM docs_modules")
                self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module',:'tag')",
                              module=MODULE, tag=requested)
                with patch("docs_worker.remote_versions", return_value=versions), \
                     patch("docs_worker.fetch_manifest", return_value=manifest):
                    self.worker.resolve_requests()
                rows = self.db.rows("SELECT reason_kind,state FROM docs_requests")
                self.assertEqual(rows[0]["reason_kind"], expected)
                self.assertEqual(rows[0]["state"], "invalid")


if __name__ == "__main__":
    unittest.main()