#!/usr/bin/env python3
"""Trusted coordinator for documentation builds."""
import concurrent.futures
import gzip
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.parse
import urllib.request

from docs_discover import MAX_IMPORTS, SHA, list_remote, parse_module, parse_version, version_sort_key
from docs_db import Database
from docs_catalog_build import result_id
from docs_publication import STD_CATEGORIES

MAX_ARCHIVE = 24 * 1024 * 1024
LIMITS = {"record.json": 1024 * 1024, "exports.json": 16 * 1024 * 1024,
          "build.log": 64 * 1024}
# Leave half the store's 64 MiB / 100,000-entry index for standard docs.
COMMUNITY_INDEX_BYTES = 32 * 1024 * 1024
COMMUNITY_ENTRIES = 50000
COMMUNITY_STAGE_BYTES = 512 * 1024 * 1024
REQUEST_INDEX_BYTES = 8 * 1024 * 1024
REQUEST_ENTRIES = 10000
REQUEST_STAGE_BYTES = 96 * 1024 * 1024
MAX_CATALOG_MODULES = 1800
MAX_REQUEST_MODULES = 200
MAX_COMMUNITY_VERSIONS = 10000
BUILDER_BOOT_WAIT = 300


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


class CorpusBudget:
    """Admission for a complete community index and its staged immutable objects."""
    def __init__(self):
        self.index = self.entries = self.stage = 0
        self.request_index = self.request_entries = self.request_stage = 0
        self.refused = 0

    def admit(self, source, index_bytes, entries, stage_bytes):
        if min(index_bytes, entries, stage_bytes) < 0:
            self.refused += 1
            return False
        if (self.index + index_bytes > COMMUNITY_INDEX_BYTES
                or self.entries + entries > COMMUNITY_ENTRIES
                or self.stage + stage_bytes > COMMUNITY_STAGE_BYTES):
            self.refused += 1
            return False
        if source == "request" and (
                self.request_index + index_bytes > REQUEST_INDEX_BYTES
                or self.request_entries + entries > REQUEST_ENTRIES
                or self.request_stage + stage_bytes > REQUEST_STAGE_BYTES):
            self.refused += 1
            return False
        self.index += index_bytes
        self.entries += entries
        self.stage += stage_bytes
        if source == "request":
            self.request_index += index_bytes
            self.request_entries += entries
            self.request_stage += stage_bytes
        return True


def validate_record_structure(record, module):
    """Mirror DocsStore's release-shape checks before storing builder output."""
    mod = record.get("mod")
    if "mod" not in record:
        raise ValueError("missing module metadata")
    if mod is not None and (not isinstance(mod, dict) or mod.get("module") != module
                            or not isinstance(mod.get("require"), list)):
        raise ValueError("invalid module metadata")
    install = record.get("install")
    get = install.get("get") if isinstance(install, dict) else None
    if (not isinstance(install, dict) or not isinstance(install.get("alias"), str)
            or not isinstance(get, dict) or not isinstance(get.get("command"), str)
            or not get["command"] or type(get.get("ok")) is not bool
            or ("out" in get and not isinstance(get["out"], str))):
        raise ValueError("invalid install result")
    imports = record.get("imports")
    if not isinstance(imports, list) or len(imports) > MAX_IMPORTS:
        raise ValueError("invalid imports")
    for entry in imports:
        if (not isinstance(entry, dict) or any(not isinstance(entry.get(k), str) or not entry[k]
                                               for k in ("kind", "module", "line"))
                or type(entry.get("ok")) is not bool
                or ("error" in entry and not isinstance(entry["error"], str))):
            raise ValueError("invalid import entry")
    docs = record.get("docs")
    if not isinstance(docs, dict) or docs.get("status") not in ("built", "empty", "failed"):
        raise ValueError("invalid documentation state")
    date = record.get("date")
    if "date" not in record or (date is None and docs["status"] == "built") or (
            date is not None and (not isinstance(date, str) or not date)):
        raise ValueError("invalid version date")
    if docs["status"] != "built" and "exports" in docs:
        raise ValueError("non-built result references export")
    if any(key in docs and not isinstance(docs[key], str) for key in ("kind", "reason")):
        raise ValueError("invalid documentation detail")
    if "retryable" in docs and type(docs["retryable"]) is not bool:
        raise ValueError("invalid retryable flag")
    if docs["status"] == "built" and mod is None:
        raise ValueError("built result has no manifest")


def _json(raw):
    return json.loads(raw, object_pairs_hook=_object,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite number")))


def validate_export(raw, module, compiler):
    document = _json(raw)
    if not isinstance(document, dict) or document.get("package") != module or document.get("compiler") != compiler:
        raise ValueError("export package or compiler mismatch")
    if (not isinstance(document.get("modules"), list) or not document["modules"]
            or any(not isinstance(entry, dict) or not isinstance(entry.get("module"), str)
                   or not entry["module"] for entry in document["modules"])):
        raise ValueError("invalid export modules")


def validate_result(body, module, tag, commit, compiler, pipeline):
    """Validate the complete untrusted builder response before any store write."""
    parse_module(module)
    if not parse_version(tag) or not SHA.fullmatch(commit):
        raise ValueError("invalid requested identity")
    if len(body) > MAX_ARCHIVE:
        raise ValueError("builder response exceeds limit")
    members = {}
    try:
        # Bound decompression before tarfile interprets any untrusted headers.
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as compressed:
            unpacked = compressed.read(sum(LIMITS.values()) + 128 * 1024 + 1)
        if len(unpacked) > sum(LIMITS.values()) + 128 * 1024:
            raise ValueError("decompressed builder archive exceeds limit")
        with tarfile.open(fileobj=io.BytesIO(unpacked), mode="r:") as archive:
            for member in archive:
                if len(members) >= len(LIMITS):
                    raise ValueError("too many builder archive members")
                name = member.name
                if name not in LIMITS or name in members or not member.isfile():
                    raise ValueError("unexpected builder archive member")
                if member.size < 0 or member.size > LIMITS[name]:
                    raise ValueError("builder archive member exceeds limit")
                stream = archive.extractfile(member)
                raw = stream.read(member.size + 1) if stream else b""
                if len(raw) != member.size:
                    raise ValueError("truncated builder archive member")
                members[name] = raw
    except (tarfile.TarError, EOFError, OSError, gzip.BadGzipFile) as error:
        raise ValueError("invalid builder archive") from error
    if not {"record.json", "build.log"}.issubset(members):
        raise ValueError("missing builder archive member")
    record = _json(members["record.json"])
    if not isinstance(record, dict) or record.get("tag") != tag or record.get("commit") != commit:
        raise ValueError("builder result identity mismatch")
    build = record.get("build")
    if not isinstance(build, dict) or build.get("compiler") != compiler or build.get("image") != pipeline:
        raise ValueError("builder compiler or pipeline mismatch")
    mod = record.get("mod")
    if mod is not None and (not isinstance(mod, dict) or mod.get("module") != module):
        raise ValueError("builder module mismatch")
    docs = record.get("docs")
    if not isinstance(docs, dict) or docs.get("status") not in ("built", "empty", "failed"):
        raise ValueError("unknown builder result status")
    status = docs["status"]
    validate_record_structure(record, module)
    if ("exports.json" in members) != (status == "built"):
        raise ValueError("export presence disagrees with status")
    export = members.get("exports.json")
    if export is not None:
        if not isinstance(mod, dict) or mod.get("module") != module:
            raise ValueError("built result has no matching module")
        digest = hashlib.sha256(export).hexdigest()
        if docs.get("exports") != f"exports/sha256/{digest}.json" or type(docs.get("bytes")) is not int or docs["bytes"] != len(export):
            raise ValueError("export digest or size mismatch")
        validate_export(export, module, compiler)
    if status in ("empty", "failed"):
        if docs.get("kind") not in ("fetch", "budget", "compile", "rejected"):
            raise ValueError("unknown failure kind")
        if not isinstance(docs.get("reason"), str) or len(docs["reason"]) > 1024:
            raise ValueError("invalid failure reason")
    return record, export, members["build.log"]


class LeaseLost(Exception):
    """The worker no longer owns the database lease."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_manifest(module, revision):
    """Fetch a GitHub raw manifest by validated tag or immutable commit."""
    owner, repo, _ = parse_module(module)
    if not SHA.fullmatch(revision) and not parse_version(revision):
        raise ValueError("invalid revision")
    url = "https://raw.githubusercontent.com/{}/{}/{}/iyi.mod".format(
        owner, repo, urllib.parse.quote(revision, safe=""))
    opener = urllib.request.build_opener(NoRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "iyi-docs-worker"})
    try:
        with opener.open(request, timeout=10) as response:
            raw = response.read(65537)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise RuntimeError("manifest fetch failed") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RuntimeError("manifest fetch failed") from error
    if len(raw) > 65536:
        raise ValueError("manifest exceeds size limit")
    try:
        return raw.decode("utf-8")
    except UnicodeError as error:
        raise ValueError("manifest is not UTF-8") from error


def manifest_identity(text, module):
    """Return a module verdict and kind, defaulting malformed kinds to package."""
    if text is None:
        return False, "package", "no iyi.mod at the root of the release"
    modules = []
    kinds = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        parts = line.split()
        if parts and parts[0] == "module":
            modules.append(parts[1:] if len(parts) > 1 else [])
        elif parts and parts[0] == "kind":
            kinds.append(parts[1:])
    if len(modules) != 1 or len(modules[0]) != 1:
        return False, "package", "missing or invalid module declaration"
    if modules[0][0] != module:
        return False, "package", "declares " + modules[0][0][:400]
    if not kinds:
        return True, "package", ""
    if len(kinds) != 1 or len(kinds[0]) != 1 or kinds[0][0] not in ("package", "application"):
        logging.warning("invalid kind directive for %s; using package", module)
        return True, "package", ""
    return True, kinds[0][0], ""


def identity_token(audience):
    url = ("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/"
           "default/identity?audience=" + urllib.parse.quote(audience, safe=""))
    request = urllib.request.Request(url, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read(16385).decode("ascii")


def starting_up(error):
    """Whether a builder 503 says it is still booting, not that its self-test failed."""
    try:
        return _json(error.read(4096)).get("reason") == "startup in progress"
    except (ValueError, AttributeError, OSError, UnicodeError):
        return False


class Builder:
    def __init__(self, url, pipeline, compiler, store, token_provider=identity_token):
        self.url = url.rstrip("/")
        self.pipeline = pipeline
        self.compiler = compiler
        self.store = store
        self.token_provider = token_provider
        self.revision = None

    def _request(self, method, path, data=None, headers=None, timeout=10, limit=65536):
        token = self.token_provider(self.url)
        if not token or len(token) > 16384:
            raise RuntimeError("builder identity token unavailable")
        values = {"Authorization": "Bearer " + token}
        values.update(headers or {})
        request = urllib.request.Request(self.url + path, data=data, method=method, headers=values)
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("builder response exceeds limit")
            return raw, response.headers

    def admit(self):
        self.revision = None
        raw, _ = self._request("GET", "/health")
        health = _json(raw)
        compiler = health.get("compiler") if isinstance(health, dict) else None
        if (not isinstance(health, dict) or health.get("ok") is not True or health.get("confined") is not True
                or health.get("unsafe") is not False or health.get("pipeline") != self.pipeline
                or compiler != self.compiler):
            raise ValueError("builder health or identity mismatch")
        revision = health.get("revision")
        if not isinstance(revision, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,128}", revision):
            raise ValueError("invalid builder revision")
        attestation = self.store.get("attest/" + revision + ".json", max_bytes=1024 * 1024)
        if not attestation:
            raise ValueError("builder revision has no attestation")
        document = _json(attestation[0])
        if not isinstance(document, dict) or document.get("pipeline") != self.pipeline:
            raise ValueError("builder attestation mismatch")
        self.revision = revision
        return revision

    def build(self, module, tag, commit):
        if not self.revision:
            raise RuntimeError("builder has not been admitted")
        data = json.dumps({"module": module, "tag": tag, "commit": commit},
                          separators=(",", ":")).encode()
        # An instance takes one request at a time, so a second build can reach one that
        # is still booting. That is a wait, not a failed build.
        deadline = time.monotonic() + BUILDER_BOOT_WAIT
        while True:
            try:
                raw, headers = self._request("POST", "/build", data, {
                    "Content-Type": "application/json",
                    "X-Docs-Expect-Revision": self.revision,
                }, timeout=910, limit=MAX_ARCHIVE)
                break
            except urllib.error.HTTPError as error:
                if not (error.code == 503 and starting_up(error)) or time.monotonic() >= deadline:
                    raise
            time.sleep(5)
        if headers.get_content_type() != "application/gzip":
            raise ValueError("builder response is not a gzip archive")
        if headers.get("X-Docs-Pipeline") != self.pipeline or headers.get("X-Docs-Compiler") != self.compiler["version"]:
            raise ValueError("builder response headers disagree")
        try:
            seconds = int(headers["X-Docs-Builder-Seconds"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("missing builder duration") from error
        if not 0 <= seconds <= 900:
            raise ValueError("invalid builder duration")
        record, export, log = validate_result(raw, module, tag, commit,
                                               self.compiler["version"], self.pipeline)
        return record, export, log, seconds


def remote_versions(module):
    try:
        with tempfile.TemporaryDirectory(prefix="docs-refs-") as home:
            return list_remote(module, home)
    except RuntimeError as error:
        detail = str(error).lower()
        if ("repository not found" in detail or "could not read username" in detail
                or re.search(r"\b404\b", detail)):
            raise FileNotFoundError("repository missing or private") from error
        raise


def run_publisher(payload, timeout=300, command=None):
    """Bound publication, including all remote I/O, in a killable process group."""
    command = command or [sys.executable, str(Path(__file__).resolve()), "--publish"]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = process.communicate(json.dumps(payload).encode(), timeout=timeout)
    except subprocess.TimeoutExpired as error:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise TimeoutError("publication deadline exceeded") from error
    if process.returncode != 0:
        # The child's last lines name the cause, such as a standard library group
        # check that refused the publication; its stderr would otherwise be lost.
        detail = err.decode("utf-8", "replace").strip()[-2048:]
        raise RuntimeError("publication subprocess failed" + (": " + detail if detail else ""))
    result = _json(out)
    if not isinstance(result, dict) or type(result.get("published")) is not bool:
        raise ValueError("invalid publisher response")
    return result


def publication_child():
    from docs_remote_publish import publish, publish_filtered
    payload = _json(sys.stdin.buffer.read(65537))
    worker = configured_worker()
    worker.holder = payload["holder"]
    worker.publisher = publish
    worker.filtered_publisher = publish_filtered
    os.environ["DOCS_PUBLICATION_TEMP_DIR"] = payload["temp_dir"]
    deadline = time.monotonic() + payload["seconds"]
    result = (worker.pin_generation(payload["pin"], deadline) if payload.get("pin")
              else worker.publication(deadline=deadline))
    result["fuse"] = worker.fuse
    sys.stdout.write(json.dumps(result, separators=(",", ":")))


def publish_child():
    from docs_remote_publish import publish, publish_filtered
    payload = _json(sys.stdin.buffer.read(4 * 1024 * 1024 + 1))
    if payload["allowed_modules"] is not None:
        result = publish_filtered(payload["bucket"], payload["allowed_modules"],
                                  source_generation=payload["pin_generation"],
                                  expected_generation=payload["expected_generation"])
    else:
        result = publish(payload["bucket"], payload["std_dir"], payload["catalog_source"],
                         payload["target"], payload["plan_path"], payload["results_dir"],
                         payload["image"], pin_generation=payload["pin_generation"],
                         expected_generation=payload["expected_generation"],
                         categories=STD_CATEGORIES)
    sys.stdout.write(json.dumps(result, separators=(",", ":")))


class Worker:
    def __init__(self, db, store, builder, requests=False, budgets=(28800, 14400, 7200),
                 root=Path("/opt/docs"), docs_dir=Path("/docs-store"), publisher=None, filtered_publisher=None):
        self.db, self.store, self.builder = db, store, builder
        self.root, self.docs_dir = Path(root), Path(docs_dir)
        self.publisher = publisher
        self.filtered_publisher = filtered_publisher
        self.requests = requests
        self.budgets = budgets
        self.compiler = builder.compiler["version"]
        self.pipeline = builder.pipeline
        self.last_tick = None
        self.fuse = {"ok": False, "generation": None, "lag_seconds": None, "error": "not checked"}
        self.publication_counts = {"modules": None, "versions": None}
        self.holder = None
        self.activity = False
        self.fence_active = threading.Event()

    def require_lease(self):
        if self.holder is None:
            return
        if self.db.query("""
            SELECT 1 FROM docs_settings WHERE lease_holder=:'holder' AND lease_until>now()
        """, holder=self.holder) != "1":
            raise LeaseLost("worker lease lost")

    def sync_catalog(self):
        rows = self.db.rows("""
            SELECT l.module, l.repo, l.name, l.description, l.kind, p.readme
            FROM listed l JOIN packages p ON p.slug=l.slug
        """)
        for row in rows:
            self.require_lease()
            try:
                parse_module(row["module"])
            except (TypeError, ValueError):
                logging.warning("skipping catalog row with invalid module")
                continue
            self.db.query("""
                INSERT INTO docs_modules (module,repo,name,description,readme_markdown,source,kind)
                VALUES (:'module',:'repo',:'name',:'description',:'readme','catalog',:'kind')
                ON CONFLICT (module) DO UPDATE SET source='catalog',hidden=false,
                  repo=EXCLUDED.repo,name=EXCLUDED.name,description=EXCLUDED.description,
                  readme_markdown=EXCLUDED.readme_markdown,kind=EXCLUDED.kind;
            """, module=row["module"], repo=row["repo"] or "", name=row["name"] or row["module"],
                          description=row["description"] or "", readme=row["readme"] or "",
                          kind=row["kind"])
        self.activity = True
        self.db.query("""
            UPDATE docs_modules m SET hidden=EXISTS(
              SELECT 1 FROM overrides o WHERE lower(o.repo)=lower(m.repo) AND o.hidden=1);
            UPDATE docs_modules m SET source='request'
            WHERE m.source='catalog' AND NOT EXISTS(SELECT 1 FROM listed l WHERE l.module=m.module);
            UPDATE docs_settings SET catalog_synced_at=now();
        """)

    def manifest_rejection(self, module, tag, commit):
        try:
            manifest = fetch_manifest(module, commit)
            valid, release_kind, reason = manifest_identity(manifest, module)
        except ValueError:
            valid, release_kind, reason = False, "package", "invalid module manifest"
        verdict = "package" if valid and release_kind == "package" else (
            "application" if valid else "not_module")
        if verdict == "package":
            return verdict, None
        reason = ("application: manifest at " + commit + " declares kind application"
                  if verdict == "application" else "not_module: " + reason)
        record = {"tag": tag, "commit": commit, "date": None, "mod": None,
                  "install": {"alias": "", "get": {"command": "iyi get " + module + "@" + tag, "ok": False}},
                  "imports": [], "build": {"image": self.pipeline, "compiler": self.compiler, "inputs": None},
                  "docs": {"status": "failed", "kind": "rejected", "reason": reason[:1024], "retryable": False}}
        return verdict, record

    def discover(self, module, versions=None, kind=None):
        self.require_lease()
        if versions is None:
            versions = remote_versions(module)
        selected = versions[:8]
        if kind is None:
            entries = self.db.rows("SELECT source,kind FROM docs_modules WHERE module=:'module'",
                                   module=module)
            if entries and entries[0]["source"] == "catalog":
                kind = entries[0]["kind"]
            elif selected:
                manifest = fetch_manifest(module, selected[0]["object"])
                valid, kind, reason = manifest_identity(manifest, module)
                if not valid:
                    raise ValueError(reason)
            else:
                kind = "package"
        checked = []
        if kind == "package":
            for i, item in enumerate(selected):
                commit, tag = item["object"], item["tag"]
                verdict, result = self.manifest_rejection(module, tag, commit)
                checked.append({"tag": tag, "object": commit, "ord": i + 1,
                                "verdict": verdict, "record": result,
                                "reason": result["docs"]["reason"] if result else ""})
        self.require_lease()
        self.activity = True
        self.db.query("""
            BEGIN;
            UPDATE docs_modules SET kind=:'kind', discovery='complete', discovery_error='',
              tags_total=:'count'::integer, discovered_at=now() WHERE module=:'module';
            UPDATE docs_builds SET selected=false
              WHERE module=:'module' AND compiler=:'compiler' AND pipeline=:'pipeline';
            INSERT INTO docs_builds(module,tag,commit_sha,compiler,pipeline,origin,priority,selected,
                                    state,kind,reason,record,finished_at)
            SELECT :'module',v.tag,v.object,:'compiler',:'pipeline',m.source,
              CASE WHEN v.ord=1 AND m.source='catalog' THEN 1
                   WHEN v.ord=1 AND m.source='request' THEN 2 ELSE 0 END,
              v.verdict<>'application',CASE WHEN v.verdict='package' THEN 'queued' ELSE 'failed' END,
              CASE WHEN v.verdict='package' THEN '' ELSE 'rejected' END,v.reason,v.record::text,
              CASE WHEN v.verdict='package' THEN NULL ELSE now() END
            FROM jsonb_to_recordset(:'versions'::jsonb)
              AS v(tag text,object text,ord integer,verdict text,record jsonb,reason text)
            JOIN docs_modules m ON m.module=:'module'
            ON CONFLICT(module,tag,commit_sha,compiler,pipeline) DO UPDATE
              SET selected=EXCLUDED.selected,priority=GREATEST(docs_builds.priority,EXCLUDED.priority),
                state=CASE WHEN EXCLUDED.kind='rejected' THEN 'failed' ELSE docs_builds.state END,
                kind=CASE WHEN EXCLUDED.kind='rejected' THEN EXCLUDED.kind ELSE docs_builds.kind END,
                reason=CASE WHEN EXCLUDED.kind='rejected' THEN EXCLUDED.reason ELSE docs_builds.reason END,
                record=CASE WHEN EXCLUDED.kind='rejected' THEN EXCLUDED.record ELSE docs_builds.record END,
                export_sha256=CASE WHEN EXCLUDED.kind='rejected' THEN NULL ELSE docs_builds.export_sha256 END,
                export_bytes=CASE WHEN EXCLUDED.kind='rejected' THEN NULL ELSE docs_builds.export_bytes END,
                finished_at=CASE WHEN EXCLUDED.kind='rejected' THEN EXCLUDED.finished_at ELSE docs_builds.finished_at END;
            UPDATE docs_requests r SET state='invalid',reason_kind='application',reason='',
              build_id=NULL,updated_at=now(),next_attempt_at=NULL
            FROM docs_builds b WHERE r.build_id=b.id AND b.module=:'module'
              AND b.compiler=:'compiler' AND b.pipeline=:'pipeline'
              AND b.kind='rejected' AND b.reason LIKE 'application:%';
            COMMIT;
        """, module=module, count=len(versions), kind=kind, compiler=self.compiler,
                      pipeline=self.pipeline, versions=json.dumps(checked))
        return versions

    def refresh_due_modules(self, deadline=None):
        rows = self.db.rows("""
            SELECT module FROM docs_modules WHERE NOT hidden AND kind <> 'application'
              AND (source='catalog' OR discovery='pending' OR last_requested_at > now()-interval '30 days')
              AND (discovered_at IS NULL OR discovered_at < now()-
                CASE WHEN discovery_error LIKE 'not_module:%' THEN interval '24 hours' ELSE interval '1 hour' END)
            ORDER BY discovered_at NULLS FIRST LIMIT 20
        """)
        for row in rows:
            if deadline is not None and time.monotonic() >= deadline:
                break
            module = row["module"]
            try:
                self.discover(module)
            except (OSError, RuntimeError, ValueError) as error:
                logging.warning("discovery failed for %s: %s", module, type(error).__name__)
                reason = ("not_module: " if isinstance(error, ValueError) else "upstream_error: ") + str(error)
                self.db.query("""
                    UPDATE docs_modules SET discovery='deferred',discovery_error=:'reason',
                      discovered_at=now() WHERE module=:'module'
                """, module=module, reason=reason[:1024])

    def invalidate_request(self, module, tag, kind, reason=""):
        self.activity = True
        self.db.query("""
            UPDATE docs_requests SET state='invalid',reason_kind=:'kind',reason=:'reason',
              build_id=NULL,updated_at=now(),next_attempt_at=NULL WHERE module=:'module' AND tag=:'tag'
        """, module=module, tag=tag, kind=kind, reason=reason[:512])

    def defer_request(self, module, tag):
        self.activity = True
        self.db.query("""
            UPDATE docs_requests SET
              state=CASE WHEN attempts+1>=4 OR requested_at<now()-interval '24 hours'
                THEN 'invalid' ELSE 'queued' END,
              reason_kind='upstream_error', attempts=attempts+1, updated_at=now(),
              next_attempt_at=CASE WHEN attempts+1>=4 OR requested_at<now()-interval '24 hours'
                THEN NULL ELSE now()+CASE WHEN attempts=0 THEN interval '10 minutes'
                  WHEN attempts=1 THEN interval '1 hour' ELSE interval '6 hours' END END
            WHERE module=:'module' AND tag=:'tag'
        """, module=module, tag=tag)

    def resolve_requests(self, deadline=None):
        if not self.requests:
            return
        rows = self.db.rows("""
            WITH pending AS (
              SELECT module,tag,state,requested_at,updated_at,next_attempt_at,
                row_number() OVER (ORDER BY requested_at,module,tag) AS global_rank,
                row_number() OVER (PARTITION BY owner ORDER BY requested_at,module,tag) AS owner_rank
              FROM docs_requests
              WHERE state IN ('queued','checking') OR (state='invalid' AND requested_at>updated_at)
            )
            SELECT module,tag FROM pending
            WHERE global_rank<=500 AND owner_rank<=20
              AND ((state IN ('queued','checking') AND (next_attempt_at IS NULL OR next_attempt_at<=now()))
                   OR (state='invalid' AND requested_at>updated_at))
            ORDER BY requested_at,module,tag LIMIT 20
        """)
        for row in rows:
            if deadline is not None and time.monotonic() >= deadline:
                break
            module, tag = row["module"], row["tag"]
            self.require_lease()
            self.db.query("""
                UPDATE docs_requests SET state='checking',updated_at=now(),
                  attempts=CASE WHEN state='invalid' THEN 0 ELSE attempts END,next_attempt_at=NULL
                WHERE module=:'module' AND tag=:'tag'
            """, module=module, tag=tag)
            try:
                entries = self.db.rows("SELECT * FROM docs_modules WHERE module=:'module'", module=module)
                owner, repo, _ = parse_module(module)
                hidden = self.db.rows("""
                    SELECT repo FROM overrides WHERE lower(repo)=lower(:'repo') AND hidden=1
                """, repo=owner + "/" + repo)
                if hidden or (entries and entries[0]["hidden"]):
                    self.invalidate_request(module, tag, "hidden")
                    continue
                if entries and entries[0]["kind"] == "application" and entries[0]["source"] == "catalog":
                    self.invalidate_request(module, tag, "application")
                    continue
                if entries and entries[0]["discovery"] == "complete" and entries[0]["kind"] == "package":
                    known = self.db.rows("""
                        SELECT id,tag FROM docs_builds WHERE module=:'module' AND selected
                          AND compiler=:'compiler' AND pipeline=:'pipeline'
                    """, module=module, compiler=self.compiler, pipeline=self.pipeline)
                    known.sort(key=lambda build: version_sort_key(build["tag"]), reverse=True)
                    selected = next((build for build in known if not tag or build["tag"] == tag), None)
                    if not tag and selected:
                        rejected = self.db.rows("""
                            SELECT id FROM docs_builds WHERE module=:'module' AND compiler=:'compiler'
                              AND pipeline=:'pipeline' AND kind='rejected' AND reason LIKE 'application:%' LIMIT 1
                        """, module=module, compiler=self.compiler, pipeline=self.pipeline)
                        if rejected:
                            selected = None
                    if selected:
                        self.db.query("""
                            UPDATE docs_modules SET last_requested_at=now() WHERE module=:'module';
                            UPDATE docs_builds SET priority=GREATEST(priority,:'priority'::smallint)
                              WHERE id=:'id'::bigint;
                            UPDATE docs_requests SET state='linked',reason_kind='',reason='',
                              build_id=:'id'::bigint,updated_at=now(),next_attempt_at=NULL
                              WHERE module=:'module' AND tag=:'tag';
                        """, module=module, tag=tag, id=selected["id"], priority=3 if tag else 2)
                        self.activity = True
                        continue
                versions = remote_versions(module)
                self.require_lease()
                if not versions:
                    self.invalidate_request(module, tag, "no_releases")
                    continue
                manifest = fetch_manifest(module, versions[0]["object"])
                valid, kind, reason = manifest_identity(manifest, module)
                if manifest is None:
                    reason = "no iyi.mod at the root of " + versions[0]["tag"]
                self.require_lease()
                if not valid:
                    self.invalidate_request(module, tag, "not_module", reason)
                    continue
                if not entries:
                    self.db.query("""
                        INSERT INTO docs_modules(module,source,repo,name,kind,last_requested_at)
                        VALUES (:'module','request',:'repo',:'name',:'kind',now())
                        ON CONFLICT(module) DO NOTHING
                    """, module=module, repo=owner + "/" + repo,
                                  name=repo, kind=kind)
                self.db.query("UPDATE docs_modules SET kind=:'kind', last_requested_at=now() WHERE module=:'module'",
                              module=module, kind=kind)
                if kind == "application":
                    self.invalidate_request(module, tag, "application")
                    continue
                chosen = tag or versions[0]["tag"]
                index = next((i for i, version in enumerate(versions) if version["tag"] == chosen), None)
                if index is None:
                    self.invalidate_request(module, tag, "version_not_found")
                    continue
                if index >= 8:
                    self.invalidate_request(module, tag, "outside_window")
                    continue
                self.discover(module, versions, kind)
                selected = versions[index]
                self.db.query("""
                    UPDATE docs_builds SET priority=GREATEST(priority,:'priority'::smallint)
                    WHERE module=:'module' AND tag=:'tag' AND commit_sha=:'commit'
                      AND compiler=:'compiler' AND pipeline=:'pipeline'
                """, module=module, tag=chosen, commit=selected["object"], compiler=self.compiler,
                          pipeline=self.pipeline, priority=3 if tag else 2)
                builds = self.db.rows("""
                    SELECT id,kind,reason FROM docs_builds
                    WHERE module=:'module' AND tag=:'tag' AND commit_sha=:'commit'
                      AND compiler=:'compiler' AND pipeline=:'pipeline'
                """, module=module, tag=chosen, commit=selected["object"], compiler=self.compiler,
                                      pipeline=self.pipeline)
                if not builds:
                    raise RuntimeError("selected tag changed during discovery")
                if builds[0]["kind"] == "rejected" and builds[0]["reason"].startswith("application:"):
                    self.invalidate_request(module, tag, "application")
                    continue
                self.activity = True
                self.db.query("""
                    UPDATE docs_requests SET state='linked',reason_kind='',reason='',build_id=:'id'::bigint,
                      updated_at=now(),next_attempt_at=NULL WHERE module=:'module' AND tag=:'tag'
                """, module=module, tag=tag, id=builds[0]["id"])
            except FileNotFoundError:
                self.invalidate_request(module, tag, "not_found")
            except ValueError:
                self.invalidate_request(module, tag, "not_module", "invalid module manifest")
            except (OSError, RuntimeError):
                self.defer_request(module, tag)

    def claim(self, holder):
        # The settings row serializes candidate selection and reservation with
        # every other claimant. Bucket limits are evaluated before LIMIT 1.
        raw = self.db.query(r"""
            BEGIN;
            UPDATE docs_settings SET lease_until=lease_until
              WHERE lease_holder=:'holder' AND lease_until>now();
            UPDATE docs_builds SET next_attempt_at=date_trunc('day',now() AT TIME ZONE 'UTC')
              AT TIME ZONE 'UTC'+interval '1 day'
            WHERE state='queued' AND attempt_day=(now() AT TIME ZONE 'UTC')::date AND day_attempts>=6
              AND next_attempt_at < date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'+interval '1 day'
              AND EXISTS(SELECT 1 FROM docs_settings WHERE lease_holder=:'holder' AND lease_until>now());
            INSERT INTO docs_budget(day,bucket,seconds)
              SELECT (now() AT TIME ZONE 'UTC')::date, bucket, 0
              FROM (VALUES ('total'),('request')) AS buckets(bucket)
              WHERE EXISTS(SELECT 1 FROM docs_settings WHERE lease_holder=:'holder' AND lease_until>now())
              ON CONFLICT(day,bucket) DO NOTHING;
            UPDATE docs_settings SET capacity_until=CASE
              WHEN COALESCE((SELECT seconds FROM docs_budget
                WHERE day=(now() AT TIME ZONE 'UTC')::date AND bucket='total'),0)+900 > :'total'::integer
              THEN date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'+interval '1 day'
              ELSE NULL END
              WHERE lease_holder=:'holder' AND lease_until>now();
            SELECT COALESCE((
              SELECT b.id FROM docs_builds b JOIN docs_modules m USING(module)
              WHERE b.state='queued' AND b.next_attempt_at<=now() AND b.selected
                AND b.compiler=:'compiler' AND b.pipeline=:'pipeline'
                AND NOT m.hidden AND m.kind='package'
                AND EXISTS(SELECT 1 FROM docs_settings WHERE lease_holder=:'holder' AND lease_until>now())
                AND COALESCE((SELECT seconds FROM docs_budget WHERE day=(now() AT TIME ZONE 'UTC')::date
                  AND bucket='total'),0)+900<=:'total'::integer
                AND (b.origin<>'request' OR COALESCE((SELECT seconds FROM docs_budget
                  WHERE day=(now() AT TIME ZONE 'UTC')::date AND bucket='request'),0)+900<=:'request'::integer)
                AND COALESCE((SELECT seconds FROM docs_budget WHERE day=(now() AT TIME ZONE 'UTC')::date
                  AND bucket='owner:'||b.owner),0)+900<=:'owner'::integer
              ORDER BY b.priority DESC,b.enqueued_at,b.id LIMIT 1 FOR UPDATE OF b
            ),0) AS candidate \gset
            INSERT INTO docs_budget(day,bucket,seconds)
              SELECT (now() AT TIME ZONE 'UTC')::date, 'owner:'||b.owner, 0
              FROM docs_builds b WHERE b.id=:'candidate'::bigint
              ON CONFLICT(day,bucket) DO NOTHING;
            WITH claimed AS (
              UPDATE docs_builds b SET state='building',started_at=now(),
                attempts=CASE WHEN b.attempt_day=(now() AT TIME ZONE 'UTC')::date
                  THEN b.attempts+1 ELSE 1 END,
                day_attempts=CASE WHEN b.attempt_day=(now() AT TIME ZONE 'UTC')::date
                  THEN b.day_attempts+1 ELSE 1 END,
                attempt_day=(now() AT TIME ZONE 'UTC')::date
              WHERE b.id=:'candidate'::bigint AND b.state='queued'
                AND EXISTS(SELECT 1 FROM docs_settings WHERE lease_holder=:'holder' AND lease_until>now())
              RETURNING b.*
            ), reservation AS (
              UPDATE docs_budget d SET seconds=d.seconds+900 FROM claimed c
              WHERE d.day=(now() AT TIME ZONE 'UTC')::date AND
                (d.bucket='total' OR d.bucket='owner:'||c.owner OR (d.bucket='request' AND c.origin='request'))
              RETURNING d.bucket
            )
            SELECT row_to_json(claimed) FROM claimed WHERE (SELECT count(*) FROM reservation)>=2;
            COMMIT;
        """, holder=holder, compiler=self.compiler, pipeline=self.pipeline,
                            total=self.budgets[0], request=self.budgets[1], owner=self.budgets[2])
        if not raw:
            self.require_lease()
            return None
        self.activity = True
        return json.loads(raw)

    def _finish(self, build, seconds, state, kind, reason, record="", digest="", size="", delay="",
                attempts=1, quarantine=False, request_kind="", request_reason=""):
        # Finish and settle in one statement so a restart cannot settle twice.
        settled = self.db.query("""
            WITH finished AS (
              UPDATE docs_builds SET state=:'state',kind=:'kind',reason=:'reason',attempts=:'attempts'::integer,
                selected=CASE WHEN :'quarantine'='true' THEN false ELSE selected END,
                record=NULLIF(:'record',''),export_sha256=NULLIF(:'digest',''),
                export_bytes=NULLIF(:'size','')::bigint,builder_seconds=:'seconds'::integer,
                finished_at=CASE WHEN :'record'='' THEN NULL ELSE now() END,
                next_attempt_at=CASE WHEN :'delay'='tomorrow'
                  THEN date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'+interval '1 day'
                  WHEN :'delay'='60s' THEN now()+interval '60 seconds'
                  WHEN :'delay'='10m' THEN now()+interval '10 minutes'
                  WHEN :'delay'='1h' THEN now()+interval '1 hour' ELSE now() END
              WHERE id=:'id'::bigint AND state='building'
                AND (:'holder'='' OR EXISTS(SELECT 1 FROM docs_settings
                     WHERE lease_holder=:'holder' AND lease_until>now()))
              RETURNING id,owner,origin,started_at
            ), settled AS (
              UPDATE docs_budget d SET seconds=GREATEST(0,d.seconds-900+:'seconds'::integer)
              FROM finished f WHERE d.day=(f.started_at AT TIME ZONE 'UTC')::date
                AND (d.bucket='total' OR d.bucket='owner:'||f.owner OR (d.bucket='request' AND f.origin='request'))
              RETURNING d.bucket
            ), requests AS (
              UPDATE docs_requests r SET state='invalid',reason_kind=:'request_kind',reason=:'request_reason',
                build_id=NULL,updated_at=now(),next_attempt_at=NULL
              FROM finished f WHERE r.build_id=f.id AND :'request_kind'<>''
              RETURNING r.module
            ) SELECT count(*) FROM settled WHERE (SELECT count(*) FROM requests)>=0
        """, id=build["id"], state=state, kind=kind, reason=reason[:1024], record=record,
                      digest=digest, size=size, seconds=seconds, delay=delay, attempts=attempts,
                      holder=self.holder or "", quarantine=str(quarantine).lower(),
                      request_kind=request_kind, request_reason=request_reason[:512])
        if int(settled) != (3 if build["origin"] == "request" else 2):
            raise RuntimeError("budget reservation could not be settled")

    def complete_build(self, build, result, seconds):
        record, export, _ = result
        self.require_lease()
        docs = record["docs"]
        if export is not None:
            self.store.create(docs["exports"], export)
        status, kind = docs["status"], docs.get("kind", "")
        application = status == "failed" and kind == "rejected" and docs.get("reason", "").startswith("application:")
        attempts = build["attempts"] if build["kind"] == kind else 1
        delay = ""
        if status == "failed" and not application and docs.get("retryable") is not False:
            if kind in ("compile", "rejected") and attempts < 2:
                delay = "1h"
            elif kind in ("fetch", "budget") and attempts < 3:
                delay = "1h"
        if delay and build["day_attempts"] >= 6:
            delay = "tomorrow"
        state = "queued" if delay else status
        self._finish(build, seconds, state, kind, docs.get("reason", ""),
                     json.dumps(record, separators=(",", ":"), ensure_ascii=False),
                     hashlib.sha256(export).hexdigest() if export is not None else "",
                     len(export) if export is not None else "", delay, attempts, quarantine=application,
                     request_kind="application" if application else "")

    def quarantine_inflight(self, build, seconds):
        self._finish(build, seconds, "failed", "rejected",
                     "builder result failed structural validation", quarantine=True,
                     request_kind="upstream_error", request_reason="builder result failed validation")

    def fail_transport(self, build, seconds):
        attempts = build["attempts"] if build["kind"] == "transport" else 1
        delay = "60s" if attempts <= 1 else ("10m" if attempts == 2 else "1h")
        if build["day_attempts"] >= 6:
            delay = "tomorrow"
        self._finish(build, seconds, "queued", "transport", "builder transport failed",
                     delay=delay, attempts=attempts)

    def publish(self, plan_path=None, results_dir=None, pin=None, timeout=300, expected_generation=None,
                allowed_modules=None):
        payload = {"bucket": os.environ["DOCS_BUCKET"], "std_dir": str(self.root / "std"),
                   "catalog_source": "https://packs.iyi.dev/packages.json",
                   "target": (self.root / "compiler-target").read_text().strip() if not pin and allowed_modules is None else None,
                   "plan_path": str(plan_path) if plan_path else None,
                   "results_dir": str(results_dir) if results_dir else None,
                   "image": self.pipeline, "pin_generation": pin, "expected_generation": expected_generation,
                   "allowed_modules": allowed_modules}
        if allowed_modules is not None and self.filtered_publisher is not None:
            return self.filtered_publisher(payload["bucket"], allowed_modules, gcs=self.store,
                                           source_generation=pin, expected_generation=expected_generation,
                                           reader=str(self.root / "bin" / "docs_read_current"))
        if allowed_modules is None and self.publisher is not None:
            return self.publisher(payload["bucket"], self.root / "std", payload["catalog_source"],
                                  payload["target"], plan_path, results_dir, self.pipeline,
                                  gcs=self.store, publisher=str(self.root / "bin" / "docs_publish"),
                                  pin_generation=pin, expected_generation=expected_generation,
                                  categories=STD_CATEGORIES)
        return run_publisher(payload, timeout=timeout)

    def fenced_publish(self, plan_path=None, results_dir=None, pin=None, timeout=300, expected_generation=0,
                       allowed_modules=None):
        if self.holder is None:
            raise LeaseLost("publication needs an active lease")
        self.require_lease()
        self.fence_active.set()
        try:
            with self.db.publication_fence(self.holder) as fence:
                answer = self.publish(plan_path, results_dir, pin=pin, timeout=timeout,
                                      expected_generation=expected_generation, allowed_modules=allowed_modules)
                if answer.get("generation"):
                    fence.set_generation(answer["generation"])
                return answer
        finally:
            self.fence_active.clear()

    def allowed_snapshot_modules(self, index):
        packages = index.get("modules")
        if not isinstance(packages, list) or len(packages) > 100000:
            raise ValueError("invalid snapshot modules")
        names = [package.get("module") if isinstance(package, dict) else None for package in packages]
        if any(not isinstance(name, str) for name in names):
            raise ValueError("invalid snapshot module")
        encoded = json.dumps(names)
        if len(encoded.encode()) > 4 * 1024 * 1024:
            raise ValueError("snapshot module list exceeds limit")
        rows = self.db.rows("""
            SELECT m.module FROM docs_modules m
            WHERE m.module IN (SELECT jsonb_array_elements_text(:'names'::jsonb))
              AND NOT m.hidden AND m.kind='package'
              AND NOT EXISTS(SELECT 1 FROM overrides o WHERE lower(o.repo)=lower(m.repo) AND o.hidden=1)
        """, names=encoded)
        return sorted(row["module"] for row in rows)

    def quarantine_stored(self, build):
        self.require_lease()
        self.db.query("""
            BEGIN;
            UPDATE docs_builds SET selected=false,state='failed',kind='rejected',
              reason='stored result failed validation',record=NULL,export_sha256=NULL,export_bytes=NULL
              WHERE id=:'id'::bigint;
            UPDATE docs_requests SET state='invalid',reason_kind='upstream_error',
              reason='stored result failed validation',build_id=NULL,updated_at=now(),next_attempt_at=NULL
              WHERE build_id=:'id'::bigint;
            COMMIT;
        """, id=build["id"])

    def bounded_publication(self, deadline, pin=None):
        if self.publisher is not None:
            return self.pin_generation(pin, deadline) if pin else self.publication(deadline=deadline)
        remaining = min(300, deadline - time.monotonic())
        if remaining <= 1:
            raise TimeoutError("no time left for publication")
        if not self.holder or not self.db.lease(self.holder):
            raise LeaseLost("publication needs an active lease")
        self.fence_active.set()
        try:
            with tempfile.TemporaryDirectory(prefix="docs-worker-stage-") as temp:
                result = run_publisher({"holder": self.holder, "seconds": max(1, remaining - 2),
                                        "pin": pin, "temp_dir": temp},
                                       timeout=remaining,
                                       command=[sys.executable, str(Path(__file__).resolve()), "--stage-and-publish"])
                if isinstance(result.get("fuse"), dict):
                    self.fuse = result["fuse"]
                return result
        finally:
            self.fence_active.clear()

    def pin_generation(self, pin, deadline):
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+", pin) or pin in (".", ".."):
            raise ValueError("invalid pinned generation")
        current = self.store.get("current", max_bytes=1024)
        target = self.store.get("index/" + pin + ".json", max_bytes=64 * 1024 * 1024)
        if not target:
            raise ValueError("pinned index is missing")
        allowed = self.allowed_snapshot_modules(_json(target[0]))
        timeout = min(300, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("no time left for pin")
        return self.fenced_publish(pin=pin, allowed_modules=allowed, timeout=timeout,
                                   expected_generation=int(current[1]) if current else 0)

    def selected_results(self):
        return self.db.rows("""
            SELECT wanted.module,wanted.tag,chosen.id,chosen.commit_sha,chosen.record_bytes,
                   chosen.export_sha256,chosen.export_bytes
            FROM docs_builds wanted JOIN docs_modules m ON m.module=wanted.module
            JOIN LATERAL (
              SELECT b.id,b.commit_sha,octet_length(b.record) AS record_bytes,b.export_sha256,b.export_bytes
              FROM docs_builds b
              WHERE b.module=wanted.module AND b.tag=wanted.tag
                AND b.compiler=wanted.compiler AND b.pipeline=wanted.pipeline AND b.record IS NOT NULL
              ORDER BY (b.commit_sha=wanted.commit_sha) DESC,b.finished_at DESC NULLS LAST,b.id DESC
              LIMIT 1
            ) chosen ON true
            WHERE wanted.compiler=:'compiler' AND wanted.pipeline=:'pipeline' AND wanted.selected
              AND NOT m.hidden AND m.kind='package'
            ORDER BY (m.source='catalog') DESC,wanted.module,wanted.tag
            LIMIT :'limit'::integer
        """, compiler=self.compiler, pipeline=self.pipeline, limit=MAX_COMMUNITY_VERSIONS)

    def stage_carried(self, module, release, result_dir, budget, package):
        """Stage a version exactly as the current index published it, for a build not yet redone."""
        record = {key: value for key, value in release.items() if key != "record"}
        try:
            validate_record_structure(record, module["module"])
            record_text = json.dumps(record)
            export = None
            export_size = record["docs"]["bytes"] if record["docs"]["status"] == "built" else 0
            if not isinstance(export_size, int) or not 0 <= export_size <= LIMITS["exports.json"]:
                raise ValueError("published export size invalid")
            if not budget.admit(module["source"], len(record_text.encode()) * 2 + 4096,
                                len(record["imports"]) + 1, len(record_text.encode()) + export_size):
                logging.warning("publication version capacity reached for %s", module["module"])
                return
            if record["docs"]["status"] == "built":
                key = record["docs"]["exports"]
                raw = self.store.get(key, max_bytes=LIMITS["exports.json"])
                if not raw or key != "exports/sha256/" + hashlib.sha256(raw[0]).hexdigest() + ".json":
                    raise ValueError("published export unavailable or corrupt")
                export = raw[0]
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            logging.warning("published version of %s could not be carried over", module["module"])
            return
        result = result_dir / result_id(module["module"], record["tag"], record["commit"],
                                        self.compiler, self.pipeline)
        result.mkdir()
        (result / "record.json").write_text(record_text)
        if export is not None:
            (result / "exports.json").write_bytes(export)
        package["versions"].append({"tag": record["tag"], "object": record["commit"]})

    def publication(self, pin=None, deadline=None):
        all_modules = self.db.rows("""
            WITH ranked AS (
              SELECT module,source,discovery,tags_total,
                CASE WHEN octet_length(name)<=512 THEN name ELSE module END AS name,
                CASE WHEN octet_length(description)<=4096 THEN description ELSE '' END AS description,
                CASE WHEN octet_length(readme_markdown)<=16384 THEN readme_markdown ELSE NULL END AS readme_markdown,
                row_number() OVER (PARTITION BY source ORDER BY module) AS position
              FROM docs_modules WHERE NOT hidden AND kind='package'
            )
            SELECT module,source,discovery,tags_total,name,description,readme_markdown
            FROM ranked WHERE (source='catalog' AND position<=:'catalog_limit'::integer)
               OR (source='request' AND position<=:'request_limit'::integer)
            ORDER BY (source='catalog') DESC,module
        """, catalog_limit=MAX_CATALOG_MODULES + 1, request_limit=MAX_REQUEST_MODULES + 1)
        catalog_capped = sum(module["source"] == "catalog" for module in all_modules) > MAX_CATALOG_MODULES
        request_capped = sum(module["source"] == "request" for module in all_modules) > MAX_REQUEST_MODULES
        counts = {"catalog": 0, "request": 0}
        kept_modules = []
        for module in all_modules:
            source = module["source"]
            counts[source] += 1
            limit = MAX_CATALOG_MODULES if source == "catalog" else MAX_REQUEST_MODULES
            if counts[source] <= limit:
                kept_modules.append(module)
        all_modules = kept_modules
        desired = self.db.rows("""
            SELECT b.module,b.tag,b.commit_sha,b.record IS NOT NULL AS complete FROM docs_builds b
            JOIN docs_modules m ON m.module=b.module
            WHERE b.compiler=:'compiler' AND b.pipeline=:'pipeline' AND b.selected
              AND NOT m.hidden AND m.kind='package'
            ORDER BY (m.source='catalog') DESC,b.module,b.tag
            LIMIT :'limit'::integer
        """, compiler=self.compiler, pipeline=self.pipeline, limit=MAX_COMMUNITY_VERSIONS + 1)
        versions_capped = len(desired) > MAX_COMMUNITY_VERSIONS
        desired = desired[:MAX_COMMUNITY_VERSIONS]
        eligible_modules = {module["module"] for module in all_modules}
        desired = [build for build in desired if build["module"] in eligible_modules]
        desired_tags = {(build["module"], build["tag"]) for build in desired}
        builds = self.selected_results()
        builds = [build for build in builds if (build["module"], build["tag"]) in desired_tags]
        by_module = {}
        for build in builds:
            by_module.setdefault(build["module"], []).append(build)
        previous = {}
        compiler_changed = False
        current = self.store.get("current", max_bytes=1024)
        if current:
            pointer = current[0].decode("ascii").strip().split(" ")
            if len(pointer) != 2 or not re.fullmatch(r"index/[A-Za-z0-9._-]+\.json", pointer[0]) or not re.fullmatch(r"[0-9a-f]{64}", pointer[1]):
                raise ValueError("invalid current pointer")
            source = self.store.get(pointer[0], max_bytes=64 * 1024 * 1024)
            if not source or hashlib.sha256(source[0]).hexdigest() != pointer[1]:
                raise ValueError("current index unavailable or corrupt")
            index = _json(source[0])
            allowed = self.allowed_snapshot_modules(index)
            if len(allowed) != len(index.get("modules", [])):
                timeout = min(300, deadline - time.monotonic()) if deadline is not None else 300
                if timeout <= 0:
                    raise TimeoutError("no time left for moderation")
                return self.fenced_publish(allowed_modules=allowed, timeout=timeout,
                                           expected_generation=int(current[1]))
            compiler_changed = index.get("compiler", {}).get("version") != self.compiler
            previous = {package["module"]: package for package in index.get("modules", [])}
        eligible = {row["module"] for row in all_modules}
        previous = {name: package for name, package in previous.items() if name in eligible}
        incomplete = any(module["discovery"] != "complete" for module in all_modules)
        incomplete = incomplete or any(not build["complete"] for build in desired)
        hold = self.db.rows("""
            SELECT identity_changed_at IS NOT NULL AND
                   identity_changed_at > now()-interval '24 hours' AS active
            FROM docs_settings
        """)[0]["active"]
        # A new compiler replaces the whole corpus at once, because one index names one
        # compiler. A new builder image does not: versions it has not rebuilt yet are
        # carried over, so a finished build is published straight away.
        if (compiler_changed and not pin and incomplete and hold
                and any(package.get("versions") for package in previous.values())):
            return {"published": False, "held": True}
        carried = {} if compiler_changed or pin else previous
        modules = [module for module in all_modules
                   if module["discovery"] == "complete" or module["module"] in carried]
        with tempfile.TemporaryDirectory(prefix="docs-publication-",
                                         dir=os.environ.get("DOCS_PUBLICATION_TEMP_DIR")) as temp:
            root = Path(temp)
            result_dir = root / "results"
            result_dir.mkdir()
            plan = {"schema": 1, "modules": []}
            budget = CorpusBudget()
            for module in modules:
                versions = list(by_module.get(module["module"], []))
                rebuilt = {build["tag"] for build in versions}
                versions += [
                    {"tag": release["tag"], "commit_sha": release["commit"], "carried": release}
                    for release in carried.get(module["module"], {}).get("versions", [])
                    if release["tag"] not in rebuilt
                    and (module["discovery"] != "complete" or (module["module"], release["tag"]) in desired_tags)
                ]
                if not versions and module["tags_total"]:
                    continue
                versions.sort(key=lambda item: version_sort_key(item["tag"]), reverse=True)
                package = {key: module[key] for key in ("module", "name", "description", "readme_markdown")}
                owner, repo, _ = parse_module(module["module"])
                package["repo"] = "github.com/" + owner + "/" + repo
                package.update(discovery={"status": "complete"}, versions=[],
                               listed=module["source"] == "catalog")
                metadata_bytes = len(json.dumps(package, ensure_ascii=True).encode()) + 4096
                if not budget.admit(module["source"], metadata_bytes, 1, metadata_bytes):
                    logging.warning("publication module capacity reached for %s", module["module"])
                    continue
                for build in versions[:8]:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError("publication staging deadline exceeded")
                    if "carried" in build:
                        self.stage_carried(module, build["carried"], result_dir, budget, package)
                        continue
                    try:
                        if (not isinstance(build["record_bytes"], int)
                                or not 0 < build["record_bytes"] <= LIMITS["record.json"]):
                            raise ValueError("stored record size invalid")
                        rows = self.db.rows("SELECT record FROM docs_builds WHERE id=:'id'::bigint", id=build["id"])
                        if not rows or not isinstance(rows[0]["record"], str):
                            raise ValueError("stored result unavailable")
                        record_text = rows[0]["record"]
                        record = _json(record_text)
                        if not isinstance(record, dict):
                            raise ValueError("stored result is not an object")
                        validate_record_structure(record, module["module"])
                        build_metadata = record.get("build")
                        if (not isinstance(build_metadata, dict)
                                or record.get("tag") != build["tag"] or record.get("commit") != build["commit_sha"]
                                or build_metadata.get("compiler") != self.compiler
                                or build_metadata.get("image") != self.pipeline):
                            raise ValueError("stored result identity mismatch")
                        export = None
                        export_size = build["export_bytes"] if build["export_sha256"] else 0
                        if not isinstance(export_size, int) or not 0 <= export_size <= LIMITS["exports.json"]:
                            raise ValueError("stored export size invalid")
                        index_bytes = len(record_text.encode()) * 2 + 4096
                        stage_bytes = build["record_bytes"] + export_size
                        if not budget.admit(module["source"], index_bytes, len(record["imports"]) + 1, stage_bytes):
                            logging.warning("publication version capacity reached for %s", module["module"])
                            continue
                        if record["docs"]["status"] == "built":
                            digest = build["export_sha256"]
                            if not digest or record["docs"].get("exports") != "exports/sha256/" + digest + ".json":
                                raise ValueError("stored export identity mismatch")
                            raw = self.store.get("exports/sha256/" + digest + ".json", max_bytes=LIMITS["exports.json"])
                            if not raw or hashlib.sha256(raw[0]).hexdigest() != digest:
                                raise ValueError("stored export unavailable or corrupt")
                            export = raw[0]
                            if (type(record["docs"].get("bytes")) is not int
                                    or record["docs"]["bytes"] != len(export) or export_size != len(export)):
                                raise ValueError("stored export size mismatch")
                            validate_export(export, module["module"], self.compiler)
                        elif build["export_sha256"]:
                            raise ValueError("non-built result has export")
                    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                        self.quarantine_stored(build)
                        continue
                    result = result_dir / result_id(module["module"], build["tag"], build["commit_sha"],
                                                     self.compiler, self.pipeline)
                    result.mkdir()
                    (result / "record.json").write_text(record_text)
                    if export is not None:
                        (result / "exports.json").write_bytes(export)
                    package["versions"].append({"tag": build["tag"], "object": build["commit_sha"]})
                if not package["versions"] and module["tags_total"]:
                    continue
                package["latest"] = package["versions"][0]["tag"] if package["versions"] else None
                plan["modules"].append(package)
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(plan))
            timeout = min(300, deadline - time.monotonic()) if deadline is not None else 300
            if timeout <= 0:
                raise TimeoutError("no time left for publication")
            answer = self.fenced_publish(plan_path, result_dir, pin=pin or None, timeout=timeout,
                                         expected_generation=int(current[1]) if current else 0)
            answer["capacity"] = {"omitted": budget.refused, "index_bytes": budget.index,
                                  "entries": budget.entries, "stage_bytes": budget.stage,
                                  "catalog_capped": catalog_capped, "request_capped": request_capped,
                                  "versions_capped": versions_capped}
        if answer.get("published"):
            began = time.monotonic()
            while time.monotonic() - began < 120 and (deadline is None or time.monotonic() < deadline):
                self.check_fuse()
                if self.fuse["generation"] == answer["generation"]:
                    self.fuse["lag_seconds"] = int(time.monotonic() - began)
                    break
                time.sleep(5)
        return answer

    def check_fuse(self):
        try:
            env = os.environ.copy()
            env["DOCS_DIR"] = str(self.docs_dir)
            result = subprocess.run([str(self.root / "bin" / "docs_read_current")], capture_output=True,
                                    text=True, timeout=20, env=env, check=True)
            index = _json(result.stdout.splitlines()[0])
            self.fuse.update(ok=True, generation=index["generation"], error="")
            modules = index["modules"]
            self.publication_counts = {"modules": len(modules),
                                       "versions": sum(len(module["versions"]) for module in modules)}
        except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
            self.fuse.update(ok=False, generation=None, error="cannot read current store")
            self.publication_counts = {"modules": None, "versions": None}

    def status(self):
        settings = self.db.rows("""
            SELECT lease_holder,lease_until,generation,published_at,capacity_until FROM docs_settings
        """)[0]
        queues = self.db.rows("""
            SELECT (SELECT count(*) FROM docs_requests WHERE state IN ('queued','checking')) AS requests_pending,
              (SELECT count(*) FROM docs_builds WHERE state='queued') AS builds_queued,
              (SELECT count(*) FROM docs_builds WHERE state='building') AS builds_building
        """)[0]
        budget = self.db.rows("""
            SELECT bucket,seconds FROM docs_budget WHERE day=(now() AT TIME ZONE 'UTC')::date
            ORDER BY seconds DESC
        """)
        self.check_fuse()
        counts = self.publication_counts if self.fuse["generation"] == settings["generation"] else {
            "modules": None, "versions": None}
        return {"db": {"ok": True, "roles_ok": self.db.roles_ok()},
                "lease": {"holder": settings["lease_holder"], "until": settings["lease_until"]},
                "last_tick": self.last_tick,
                "last_publication": {"generation": settings["generation"], "at": settings["published_at"],
                                     **counts},
                "fuse": self.fuse, "queue": queues,
                "budget": {"day": time.strftime("%Y-%m-%d", time.gmtime()),
                           "total": next((b["seconds"] for b in budget if b["bucket"] == "total"), 0),
                           "request": next((b["seconds"] for b in budget if b["bucket"] == "request"), 0),
                           "top_owners": [b for b in budget if b["bucket"].startswith("owner:")][:10]},
                "builder": {"revision": self.builder.revision,
                            "attested": bool(self.builder.revision),
                            "pipeline_match": bool(self.builder.revision)}}

    def tick(self):
        holder = str(uuid.uuid4())
        if not self.db.lease(holder):
            return None
        self.holder = holder
        self.activity = False
        start = time.monotonic()
        stop = threading.Event()
        lease_lost = threading.Event()

        def renew():
            while not stop.wait(60):
                if self.fence_active.is_set():
                    continue
                try:
                    if not self.db.lease(holder):
                        lease_lost.set()
                        return
                except Exception:
                    lease_lost.set()
                    return

        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        try:
            pin = os.environ.get("DOCS_PIN_GENERATION", "")
            if pin:
                return self.bounded_publication(start + 1680, pin=pin)
            self.builder.admit()
            identity = self.db.rows("""
                SELECT compiler<>:'compiler' OR pipeline<>:'pipeline' AS changed FROM docs_settings
            """, compiler=self.compiler, pipeline=self.pipeline)[0]["changed"]
            if identity:
                self.db.query("""
                    UPDATE docs_settings SET identity_changed_at=now(),compiler=:'compiler',pipeline=:'pipeline';
                    UPDATE docs_modules SET discovered_at=NULL,discovery='pending' WHERE kind='package';
                """, compiler=self.compiler, pipeline=self.pipeline)
            due = self.db.rows("""
                SELECT catalog_synced_at IS NULL OR catalog_synced_at < now()-interval '1 hour'
                  OR catalog_synced_at < (SELECT refreshed_at FROM catalog_state WHERE id) AS due
                FROM docs_settings
            """)[0]["due"]
            if due:
                self.sync_catalog()
            deadline = start + 500
            self.db.query("""
                UPDATE docs_builds SET state='queued',next_attempt_at=now(),
                  reason='builder did not return before recovery'
                WHERE state='building' AND started_at < now()-interval '16 minutes'
            """)
            self.resolve_requests(deadline)
            self.refresh_due_modules(deadline)
            futures = {}
            completed = 0
            request_future = None
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool, \
                    concurrent.futures.ThreadPoolExecutor(max_workers=1) as request_pool:
                while not lease_lost.is_set() and (time.monotonic() < deadline or futures):
                    while len(futures) < 2 and time.monotonic() < deadline and not lease_lost.is_set():
                        build = self.claim(holder)
                        if not build:
                            break
                        began = time.monotonic()
                        try:
                            _, refusal = self.manifest_rejection(build["module"], build["tag"], build["commit_sha"])
                            self.require_lease()
                        except (OSError, RuntimeError):
                            self.fail_transport(build, min(900, int(time.monotonic()-began)))
                            continue
                        if refusal is not None:
                            self.complete_build(build, (refusal, None, b""), min(900, int(time.monotonic()-began)))
                            completed += 1
                            continue
                        future = pool.submit(self.builder.build, build["module"], build["tag"], build["commit_sha"])
                        futures[future] = (build, began)
                    if not futures:
                        break
                    done, _ = concurrent.futures.wait(futures, timeout=5,
                                                      return_when=concurrent.futures.FIRST_COMPLETED)
                    if self.requests and time.monotonic() < deadline:
                        if request_future is not None and request_future.done():
                            request_future.result()
                            request_future = None
                        if request_future is None:
                            request_future = request_pool.submit(
                                self.resolve_requests, min(deadline, time.monotonic() + 1))
                    for future in done:
                        build, began = futures.pop(future)
                        if lease_lost.is_set():
                            continue
                        try:
                            record, export, log, seconds = future.result()
                        except ValueError:
                            logging.warning("builder result rejected for %s", build["module"])
                            self.quarantine_inflight(build, min(900, int(time.monotonic()-began)))
                            continue
                        except Exception:
                            logging.exception("builder transport failed")
                            self.fail_transport(build, min(900, int(time.monotonic()-began)))
                            continue
                        try:
                            self.complete_build(build, (record, export, log), seconds)
                            completed += 1
                        except Exception:
                            logging.exception("builder result could not be stored")
                            self.fail_transport(build, min(900, int(time.monotonic()-began)))
                            continue
                        # Priority 2 and up means someone is waiting on the docs page.
                        if build.get("priority", 0) >= 2:
                            self.bounded_publication(deadline=start + 1680)
            if request_future is not None:
                request_future.result()
            if lease_lost.is_set():
                raise LeaseLost("worker lease lost")
            self.require_lease()
            if time.monotonic() >= start + 1680:
                raise TimeoutError("no time left for publication")
            publication = self.bounded_publication(deadline=start + 1680)
            capacity = publication.get("capacity", {})
            capped = any(capacity.get(key) for key in ("omitted", "catalog_capped", "request_capped", "versions_capped"))
            if not self.activity and not publication.get("published") and not capped:
                return None
            return {"completed": completed, "publication": publication}
        finally:
            stop.set()
            thread.join(timeout=2)
            self.db.release(holder)
            self.holder = None


def configured_worker():
    from docs_gcs import GCS
    values = {name: os.environ.get(name, "") for name in
              ("DOCS_BUCKET", "DOCS_BUILDER_URL", "DATABASE_URL", "DOCS_REQUESTS",
               "DOCS_BUILDER_CONCURRENCY", "DOCS_BUDGET_TOTAL_SECONDS",
               "DOCS_BUDGET_REQUEST_SECONDS", "DOCS_BUDGET_OWNER_SECONDS")}
    if not all(values.values()) or values["DOCS_REQUESTS"] not in ("0", "1"):
        raise ValueError("worker configuration incomplete")
    if values["DOCS_BUILDER_CONCURRENCY"] != "2":
        raise ValueError("unsupported builder concurrency")
    budgets = tuple(int(values[key]) for key in ("DOCS_BUDGET_TOTAL_SECONDS",
                    "DOCS_BUDGET_REQUEST_SECONDS", "DOCS_BUDGET_OWNER_SECONDS"))
    if any(value <= 0 for value in budgets):
        raise ValueError("invalid budget")
    pipeline = Path("/opt/docs/pipeline-id").read_text().strip()
    compiler_sha = Path("/opt/docs/compiler-sha256").read_text().strip()
    manifest = _json(Path("/opt/docs/std/std.json").read_bytes())
    compiler = {"version": manifest["compiler"]["version"], "sha256": compiler_sha}
    if not re.fullmatch(r"[0-9a-f]{64}", pipeline) or not re.fullmatch(r"[0-9a-f]{64}", compiler_sha):
        raise ValueError("invalid pipeline identity")
    store = GCS(values["DOCS_BUCKET"])
    return Worker(Database(values["DATABASE_URL"]), store,
                  Builder(values["DOCS_BUILDER_URL"], pipeline, compiler, store),
                  requests=values["DOCS_REQUESTS"] == "1", budgets=budgets,
                  docs_dir=Path(os.environ.get("DOCS_DIR", "/docs-store")))


class Handler(BaseHTTPRequestHandler):
    server_version = "iyi-docs-worker"
    def log_message(self, format, *args):
        logging.info("%s %s", self.command, self.path)

    def respond(self, status, payload=None):
        data = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_GET(self):
        try:
            worker = self.server.worker
            if self.path == "/health":
                ok = worker is not None and worker.db.healthy()
                self.respond(200 if ok else 503, {"ok": ok})
            elif self.path == "/status":
                self.respond(200, worker.status())
            else:
                self.respond(404)
        except Exception:
            logging.exception("worker read failed")
            self.respond(503, {"ok": False, "db": {"ok": False, "roles_ok": False}})

    def do_POST(self):
        if self.path != "/tick":
            self.respond(404)
            return
        try:
            summary = self.server.worker.tick()
            self.server.worker.last_tick = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self.respond(200, summary) if summary is not None else self.respond(204)
        except Exception:
            logging.exception("worker tick failed")
            self.respond(503, {"ok": False})


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        worker = configured_worker()
    except (ValueError, KeyError, OSError):
        logging.error("worker configuration incomplete")
        worker = None
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler)
    server.worker = worker
    server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1:] == ["--publish"]:
        publish_child()
    elif sys.argv[1:] == ["--stage-and-publish"]:
        publication_child()
    else:
        main()
