import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import threading
import unittest
from unittest.mock import patch

from docs_db import Database
from docs_worker import Builder, Worker, manifest_identity, validate_result
from fake_docs_builder import FakeBuilder, start

MODULE = "github.com/example/pkg"
TAG = "v1.0.0"
COMMIT = "a" * 40
PIPELINE = "b" * 64
COMPILER = "0.22.0"


def response(record=None, export=None, extra=None):
    if export is None:
        export = json.dumps({"package": MODULE, "compiler": COMPILER, "modules": [{}]}).encode()
    if record is None:
        record = {"tag": TAG, "commit": COMMIT, "mod": {"module": MODULE},
                  "build": {"compiler": COMPILER, "image": PIPELINE},
                  "docs": {"status": "built", "exports": "exports/sha256/" + hashlib.sha256(export).hexdigest() + ".json", "bytes": len(export)}}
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
    def __init__(self, objects):
        self.objects = objects

    def get(self, name):
        value = self.objects.get(name)
        return (value, "1") if value is not None else None

    def create(self, name, value):
        if name in self.objects and self.objects[name] != value:
            raise ValueError("immutable object mismatch")
        self.objects[name] = value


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

    def test_missing_attestation_or_wrong_pipeline(self):
        key = "attest/" + FakeBuilder.revision + ".json"
        for objects, pipeline in (({}, PIPELINE), ({key: b'{"pipeline":"wrong"}'}, PIPELINE),
                                  ({key: b'{"pipeline":"wrong"}'}, "d" * 64)):
            with self.subTest(objects=objects, pipeline=pipeline), self.assertRaises(ValueError):
                self.builder(objects, pipeline).admit()

    def test_unsafe_rejected(self):
        key = "attest/" + FakeBuilder.revision + ".json"
        FakeBuilder.unsafe = True
        try:
            with self.assertRaises(ValueError):
                self.builder({key: json.dumps({"pipeline": PIPELINE}).encode()}).admit()
        finally:
            FakeBuilder.unsafe = False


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
        raw = json.dumps({"package": MODULE, "compiler": COMPILER, "modules": [{}]}).encode()
        base = {"tag": TAG, "commit": COMMIT, "mod": {"module": MODULE},
                "build": {"compiler": COMPILER, "image": PIPELINE},
                "docs": {"status": "built", "exports": "exports/sha256/" + hashlib.sha256(raw).hexdigest() + ".json", "bytes": len(raw)}}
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

    def module(self):
        self.db.query("""
            INSERT INTO docs_modules(module,source,repo,name,kind)
            VALUES (:'module','request','https://github.com/example/pkg','pkg','package')
        """, module=MODULE)

    def test_single_lease(self):
        self.assertTrue(self.db.lease("one"))
        self.assertFalse(self.db.lease("two"))
        self.db.release("one")
        self.assertTrue(self.db.lease("two"))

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

    def test_linked_request(self):
        self.db.query("INSERT INTO docs_requests(module,tag) VALUES (:'module','')", module=MODULE)
        versions = [{"tag": TAG, "object": COMMIT}]
        with patch("docs_worker.remote_versions", return_value=versions), \
             patch("docs_worker.fetch_manifest", return_value="module github.com/example/pkg"):
            self.worker.resolve_requests()
        result = self.db.rows("SELECT state,build_id FROM docs_requests")
        self.assertEqual(result[0]["state"], "linked")
        self.assertIsNotNone(result[0]["build_id"])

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