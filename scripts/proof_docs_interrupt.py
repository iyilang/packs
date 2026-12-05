#!/usr/bin/env python3
"""Exercise interrupted docs publication with real Linux syscalls and readers.

SIGKILL tests process interruption and atomic visibility, not power-loss durability.
Run outside another ptrace-based tool such as stoop.
"""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

from docs_catalog_build import result_id
from docs_publication import make_std_publication
from proof_docs_http import build_fixture, write_json, MODULE, COMPILER, COMMIT, TAG, IMAGE

ROOT = Path(__file__).resolve().parent.parent
STORE_SYSCALLS = ("fsync", "fdatasync", "mkdirat", "linkat", "renameat", "renameat2", "unlinkat")
MAX_INTERRUPTS = 256


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def run(command, env, timeout=30):
    process = subprocess.Popen(
        [str(part) for part in command], cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise RuntimeError(f"timed out: {command[0]}")
    return process.returncode, stdout, stderr


def run_ok(command, env, timeout=30):
    status, stdout, stderr = run(command, env, timeout)
    check(status == 0, f"command failed ({status}): {command[0]}\n{stdout}\n{stderr}")
    return stdout


def publisher_env(env, store, publication):
    return dict(env, DOCS_DIR=str(store), DOCS_PUBLICATION=str(publication))


def publish(publisher, env, store, publication):
    output = run_ok([publisher], publisher_env(env, store, publication))
    check("docs store: published " in output, "publisher did not report publication")


def read_snapshot(reader, env, store):
    output = run_ok([reader], dict(env, DOCS_DIR=str(store)))
    lines = output.splitlines()
    check(len(lines) == 2, f"reader did not return index and exports: {output!r}")
    return json.loads(lines[0]), json.loads(lines[1])


def calls(trace, name):
    return [(number, line) for number, line in enumerate(trace.splitlines())
            if line.startswith(name + "(")]


def successful(line):
    return re.search(r"\)\s+=\s+0(?:\s|$)", line) is not None


def store_path(path, store):
    root = str(store.resolve())
    return path == root or path.startswith(root + "/")


def in_store(line, store):
    # The store uses directory-relative syscalls; -yy must resolve their fds.
    # AT_FDCWD is classifiable only with an absolute, unescaped pathname.
    paths = re.findall(r"\d+<([^>]+)>", line)
    cwd_paths = re.findall(r'AT_FDCWD(?:<[^>]*>)?,\s*"((?:[^"\\]|\\.)*)"', line)
    check(line.count("AT_FDCWD") == len(cwd_paths), f"cannot resolve AT_FDCWD: {line}")
    check(all(path.startswith("/") and "\\" not in path for path in cwd_paths),
          f"cannot resolve relative or escaped AT_FDCWD path: {line}")
    check(paths or cwd_paths, f"strace did not decode a file descriptor: {line}")
    return any(store_path(path.removesuffix(" (deleted)"), store) for path in paths + cwd_paths)


def current_rename(line, store):
    root = re.escape(str(store.resolve()))
    match = re.match(r'^renameat2?\(\d+<' + root + r'>, "(\.docs-tmp-\d+)",\s*'
                     + r'\d+<' + root + r'>, "current"(?:,|\))', line)
    return match.group(1) if match else None


def stage_fsync(line, store, staged):
    return re.match(r"^fsync\(\d+<" + re.escape(str(store.resolve() / staged)) + r">\)", line) is not None


def index_link(line, store, generation):
    index = str(store.resolve() / "index")
    return (line.startswith("linkat(") and line.count("<" + index + ">") == 2
            and json.dumps(generation + ".json") in line)


def mkdir_parent(line, store):
    if not line.startswith("mkdirat(") or not successful(line) or not in_store(line, store):
        return None
    match = re.match(r'^mkdirat\(\d+<([^>]+)>, "([^"\\]+)",', line)
    check(match is not None, f"cannot decode successful store mkdirat: {line}")
    parent, child = match.groups()
    check(store_path(parent, store), f"mkdirat parent outside store: {line}")
    return parent, child


def traced_publish(strace, publisher, env, store, publication, trace_path, injection=None):
    child_calls = ("clone", "clone3", "fork", "vfork")
    command = [strace, "-yy", "-s", "4096", "-e",
               "trace=" + ",".join(STORE_SYSCALLS + child_calls), "-o", trace_path]
    if injection:
        command += ["-e", "inject=" + injection]
    command.append(publisher)
    result = run(command, publisher_env(env, store, publication))
    check(trace_path.is_file(), "strace produced no trace file")
    trace = trace_path.read_text(encoding="utf-8", errors="strict")
    for syscall in child_calls:
        for _, line in calls(trace, syscall):
            outcome = re.search(r"\)\s+=\s+(-?\d+)(?:\s|$)", line)
            check(outcome and int(outcome.group(1)) < 0,
                  f"publisher created an untraced process or thread: {line}")
    return result, trace


def event_signature(line, store):
    # Ignore fd numbers and return values, but retain both paths and all arguments.
    prefix = line.split(" = ", 1)[0].split(" <unfinished ...>", 1)[0].removesuffix(")")
    prefix = prefix.replace(str(store.resolve()), "$STORE")
    return re.sub(r"\b\d+<", "FD<", prefix)


def trace_events(trace, store):
    counts = Counter()
    events = []
    for position, line in enumerate(trace.splitlines()):
        match = re.match(r"^(\w+)\(", line)
        if not match or match.group(1) not in STORE_SYSCALLS:
            continue
        name = match.group(1)
        counts[name] += 1
        if in_store(line, store):
            events.append({"position": position, "syscall": name, "count": counts[name],
                           "line": line, "signature": event_signature(line, store)})
    return events


def calibration_targets(trace, store, generation):
    events = trace_events(trace, store)
    check(events and len(events) <= MAX_INTERRUPTS,
          f"expected 1..{MAX_INTERRUPTS} store syscall events, observed {len(events)}")
    renames = [event for event in events if current_rename(event["line"], store)]
    check(len(renames) == 1 and successful(renames[0]["line"]),
          "calibration did not observe exactly one successful current rename")
    rename = renames[0]
    staged = current_rename(rename["line"], store)
    prior_fsyncs = [event for event in events if event["syscall"] == "fsync"
                    and event["position"] < rename["position"]]
    check(prior_fsyncs and stage_fsync(prior_fsyncs[-1]["line"], store, staged)
          and successful(prior_fsyncs[-1]["line"]),
          "calibration did not observe fsync of the root-level pointer temp file")
    check(any(index_link(event["line"], store, generation) and successful(event["line"])
              for event in events if event["syscall"] == "linkat"),
          "calibration did not observe the generation linked into index/")
    directories = [mkdir_parent(event["line"], store) for event in events
                   if event["syscall"] == "mkdirat"]
    check(any(item and item[1] == "charlie" for item in directories),
          "calibration did not create the new charlie directory")
    for event in events:
        event["expected"] = "new" if event["position"] > rename["position"] else "old"
    return events


def require_sigkill(result, trace, name):
    status, stdout, stderr = result
    check(status in (-signal.SIGKILL, 128 + signal.SIGKILL) and "+++ killed by SIGKILL +++" in trace,
          f"{name}: SIGKILL injection did not fire (status {status})\n{stdout}\n{stderr}")


def check_killed(result, trace, event, store):
    name, syscall, count = event["name"], event["syscall"], event["count"]
    require_sigkill(result, trace, name)
    observed = calls(trace, syscall)
    check(len(observed) == count,
          f"{name}: expected syscall #{count}, observed {len(observed)} {syscall} calls")
    target = observed[-1][1]
    check(event_signature(target, store) == event["signature"],
          f"{name}: injected syscall was not the calibrated target: {target}")
    renames = [line for syscall_name in ("renameat", "renameat2")
               for _, line in calls(trace, syscall_name) if current_rename(line, store)]
    completed = [line for line in renames if successful(line)]
    check(len(completed) == (1 if event["expected"] == "new" else 0),
          f"{name}: unexpected completed pointer renames: {renames}")
    print(f"  interrupted syscall: {target}")
    if completed:
        print(f"  completed pointer swap: {completed[0]}")
    print("  +++ killed by SIGKILL +++")


def recovery_missing_syncs(killed_trace, recovery_trace, store):
    # R2: a completed mkdirat(P, X) needs a later fsync(P), either completed in the
    # killed run or in the recovery run before the pointer swap.
    created = []
    for position, line in calls(killed_trace, "mkdirat"):
        item = mkdir_parent(line, store)
        if item is not None:
            created.append((position, item))
    killed_synced = []
    for position, line in calls(killed_trace, "fsync"):
        match = re.match(r"^fsync\(\d+<([^>]+)>\)", line)
        if match and successful(line):
            killed_synced.append((position, match.group(1)))
    renames = [(position, line) for name in ("renameat", "renameat2")
               for position, line in calls(recovery_trace, name)
               if current_rename(line, store) and successful(line)]
    check(len(renames) == 1, "recovery did not complete exactly one current-pointer rename")
    rename_position = renames[0][0]
    recovery_synced = set()
    for position, line in calls(recovery_trace, "fsync"):
        if position >= rename_position or not successful(line):
            continue
        match = re.match(r"^fsync\(\d+<([^>]+)>\)", line)
        check(match is not None, f"cannot decode recovery fsync: {line}")
        recovery_synced.add(match.group(1))
    missing = []
    for position, (parent, child) in created:
        if any(synced_position > position and path == parent for synced_position, path in killed_synced):
            continue
        if parent not in recovery_synced:
            missing.append((parent, child))
    return sorted(missing)


def assert_fixture(snapshot, fixture):
    index, exports = snapshot
    package = index["modules"][0]
    export_key = package["versions"][0]["docs"]["exports"]
    check(package["description"] == fixture["description"], "fixture metadata mismatch")
    check(package["readme_markdown"] == fixture["readme"], "fixture README mismatch")
    check(exports[export_key] == fixture["export"], "fixture export mismatch")
    return export_key


def charlie_fixture(root):
    # Start from the existing real publication fixture, then add a new module
    # whose record path requires a directory chain absent from the old store.
    _, fixture = build_fixture(root, "http://new.invalid")
    module = "github.com/example/charlie"
    plan_path = root / "plan.json"
    plan = json.loads(plan_path.read_text())
    package = plan["modules"][0]
    existing = dict(package)
    package.update(module=module, repo="example/charlie", name="charlie")
    plan["modules"].append(existing)
    write_json(plan_path, plan)

    results = root / "results"
    original = results / result_id(MODULE, TAG, COMMIT, COMPILER, IMAGE)
    destination = results / result_id(module, TAG, COMMIT, COMPILER, IMAGE)
    destination.mkdir()
    export = fixture["export"]
    export["package"] = module
    export["modules"][0]["module"] = "charlie"
    raw = (json.dumps(export, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    digest = hashlib.sha256(raw).hexdigest()
    (destination / "exports.json").write_bytes(raw)
    record = json.loads((original / "record.json").read_text())
    record["mod"]["module"] = module
    record["install"]["alias"] = "charlie"
    record["install"]["get"]["command"] = f"iyi get {module}@{TAG}"
    record["docs"].update(exports=f"exports/sha256/{digest}.json", bytes=len(raw))
    write_json(destination / "record.json", record)
    fixture.update(export=export, raw=raw, digest=digest)
    publication = root / "publication-charlie"
    make_std_publication(root / "std", "local-fixture", "proof-target", publication,
                         plan_path, results, IMAGE)
    return publication, fixture


def make_store(root, name, publisher, env, old_publication):
    store = root / name
    store.mkdir()
    publish(publisher, env, store, old_publication)
    return store


def copied_store(reference, root, name):
    store = root / name
    shutil.copytree(reference, store)
    return store


def main():
    check(sys.platform == "linux", "this proof requires Linux and strace; it cannot run on this host")
    compiler = shutil.which(os.environ.get("IYI") or "iyi")
    strace = shutil.which("strace")
    check(compiler is not None, "set IYI to an executable iyi compiler")
    check(strace is not None, "strace is required")
    with tempfile.TemporaryDirectory(prefix="docs-interrupt-proof-") as temporary:
        root = Path(temporary).resolve()
        env = dict(os.environ, TMPDIR=temporary)
        publisher, reader = root / "docs-publish", root / "docs-read-current"
        run_ok([compiler, "build", "scripts/docs_publish.iyi", "--no-color", "-o", publisher], env, 180)
        run_ok([compiler, "build", "scripts/docs_read_current.iyi", "--no-color", "-o", reader], env, 180)

        old_root, new_root = root / "fixture-old", root / "fixture-new"
        old_root.mkdir()
        new_root.mkdir()
        old_publication, old_fixture = build_fixture(old_root, "http://old.invalid")
        new_publication, new_fixture = charlie_fixture(new_root)
        reference = make_store(root, "reference", publisher, env, old_publication)
        old = read_snapshot(reader, env, reference)
        old_key = assert_fixture(old, old_fixture)
        store = copied_store(reference, root, "calibration")
        result, trace = traced_publish(strace, publisher, env, store, new_publication, root / "calibration.trace")
        check(result[0] == 0 and "docs store: published " in result[1],
              f"calibration publisher failed: {result}")
        new = read_snapshot(reader, env, store)
        new_key = assert_fixture(new, new_fixture)
        check(new[0]["modules"][0]["module"] == "github.com/example/charlie",
              "new snapshot did not contain charlie")
        check(old != new and old_key != new_key and old[0]["generation"] != new[0]["generation"],
              "old and new fixtures do not contain distinct generations and exports")
        events = calibration_targets(trace, store, new[0]["generation"])
        coverage = Counter(event["syscall"] for event in events)
        print(f"calibration: old={old[0]['generation']} new={new[0]['generation']}")
        print("observed store calls: " + ", ".join(f"{name}={coverage[name]}" for name in STORE_SYSCALLS))
        print("zero means no such store call occurred in the baseline publication")

        observed, failures = set(), []
        for number, event in enumerate(events, 1):
            name = f"{number:03d}-{event['syscall']}-{event['count']}"
            event["name"] = name
            store = copied_store(reference, root, name)
            check(read_snapshot(reader, env, store) == old, f"{name}: initial state is not old")
            # EINTR suppresses the targeted operation; SIGKILL stops its caller.
            injection = f"{event['syscall']}:error=EINTR:signal=SIGKILL:when={event['count']}"
            result, killed_trace = traced_publish(strace, publisher, env, store, new_publication,
                                                  root / f"{name}.trace", injection)
            print(f"{name}: baseline {event['line']}")
            check_killed(result, killed_trace, event, store)
            actual = read_snapshot(reader, env, store)
            expected = event["expected"]
            check(actual == (old if expected == "old" else new),
                  f"{name}: reader returned a mixed, corrupt, or unexpected snapshot")
            observed.add(expected)
            print(f"  read_current: {expected} generation, complete index and exports")
            result, recovery_trace = traced_publish(strace, publisher, env, store, new_publication,
                                                     root / f"{name}-recovery.trace")
            check(result[0] == 0 and "docs store: published " in result[1],
                  f"{name}: retry failed: {result}")
            check(read_snapshot(reader, env, store) == new, f"{name}: retry did not restore new snapshot")
            missing = recovery_missing_syncs(killed_trace, recovery_trace, store)
            if missing:
                detail = f"{name}: recovery did not fsync mkdir parents before current rename: {missing}"
                print("  R2 FAIL: " + detail)
                failures.append(detail)
            else:
                print("  retry: new snapshot; every completed mkdir parent fsynced before pointer swap")
        check(observed == {"old", "new"}, "did not observe both old and new after interruption")

        store = copied_store(reference, root, "corrupt-control")
        export = store / old_key
        original = export.read_bytes()
        check(original == old_fixture["raw"] and original, "negative-control export mismatch")
        export.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        status, stdout, stderr = run([reader], dict(env, DOCS_DIR=str(store)))
        check(status != 0 and "object digest mismatch" in stdout + stderr,
              f"corrupt object was not rejected by read_current: {status} {stdout} {stderr}")
        export.write_bytes(original)
        check(read_snapshot(reader, env, store) == old, "reader did not recover after restoring object")
        print("negative control: read_current rejected a corrupted export and accepted it after restore")

        store = copied_store(reference, root, "unhit-control")
        result, trace = traced_publish(strace, publisher, env, store, new_publication,
                                       root / "unhit.trace", "fsync:error=EINTR:signal=SIGKILL:when=65535")
        check(result[0] == 0 and read_snapshot(reader, env, store) == new,
              "unhit-injection control did not finish normally")
        try:
            require_sigkill(result, trace, "unhit-control")
        except AssertionError as error:
            check("SIGKILL injection did not fire" in str(error),
                  f"unhit control failed for the wrong reason: {error}")
        else:
            raise AssertionError("unhit injection was incorrectly accepted")
        print("negative control: an unhit SIGKILL selector was rejected")
        print("limit: SIGKILL does not prove power-loss durability")
        check(not failures, f"{len(failures)} recovery directory-fsync audits failed; see R2 FAIL lines")
        print("docs interruption proof: all observed store calls, visibility and retry passed")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError) as error:
        print(f"docs interruption proof: {error}", file=sys.stderr)
        sys.exit(1)
