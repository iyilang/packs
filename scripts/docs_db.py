#!/usr/bin/env python3
"""PostgreSQL access for the docs worker, via psql and libpq environment."""
import base64
from contextlib import contextmanager
import json
import os
import re
import select
import subprocess
from urllib.parse import parse_qsl, unquote, urlsplit


class Database:
    def __init__(self, url):
        parsed = urlsplit(url)
        options = dict(parse_qsl(parsed.query, keep_blank_values=True))
        host = parsed.hostname or options.pop("host", "")
        if parsed.scheme not in ("postgres", "postgresql") or not host or not parsed.path.strip("/"):
            raise ValueError("invalid database configuration")
        self.env = os.environ.copy()
        self.env.update(PGHOST=host, PGDATABASE=unquote(parsed.path[1:]))
        if parsed.port:
            self.env["PGPORT"] = str(parsed.port)
        if parsed.username:
            self.env["PGUSER"] = unquote(parsed.username)
        if parsed.password:
            self.env["PGPASSWORD"] = unquote(parsed.password)
        allowed = {"sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT", "connect_timeout": "PGCONNECT_TIMEOUT"}
        for key, value in options.items():
            if key not in allowed:
                raise ValueError("unsupported database URL option")
            self.env[allowed[key]] = value

    def query(self, sql, **variables):
        args = ["psql", "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1"]
        stdin_vars = []
        for name, value in variables.items():
            if not name.isidentifier():
                raise ValueError("invalid SQL variable")
            value = str(value)
            if len(value.encode("utf-8")) > 16000:
                encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
                stdin_vars.append("\\set " + name + " '" + encoded + "'\n")
                expression = "convert_from(decode(:'" + name + "','base64'),'UTF8')"
                sql = sql.replace(":'" + name + "'", expression)
            else:
                args.extend(("-v", f"{name}={value}"))
        result = subprocess.run(args, input="".join(stdin_vars) + sql, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=self.env, timeout=30)
        if result.returncode:
            raise RuntimeError("database query failed")
        return result.stdout.strip()

    def rows(self, select, **variables):
        raw = self.query("SELECT COALESCE(json_agg(row_to_json(q)), '[]'::json) FROM (" + select + ") q;", **variables)
        return json.loads(raw)

    def lease(self, holder):
        return bool(self.query("UPDATE docs_settings SET lease_holder=:'holder', lease_until=now()+interval '1800 seconds' WHERE lease_until IS NULL OR lease_until < now() OR lease_holder=:'holder' RETURNING 1;", holder=holder))

    def release(self, holder):
        self.query("UPDATE docs_settings SET lease_holder='', lease_until=NULL WHERE lease_holder=:'holder';", holder=holder)

    def healthy(self):
        return self.query("SELECT 1;") == "1"

    @contextmanager
    def publication_fence(self, holder):
        """Hold the lease row lock through CAS and the matching settings update."""
        args = ["psql", "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-v", f"holder={holder}"]
        process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, bufsize=1, env=self.env)
        class Fence:
            generation = None

            def set_generation(self, value):
                if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]+", value):
                    raise ValueError("invalid generation")
                self.generation = value

        fence = Fence()
        try:
            process.stdin.write("""
                BEGIN;
                UPDATE docs_settings SET lease_until=now()+interval '1800 seconds'
                  WHERE lease_holder=:'holder' AND lease_until>now();
                SELECT CASE WHEN EXISTS(SELECT 1 FROM docs_settings
                  WHERE lease_holder=:'holder' AND lease_until>now())
                  THEN 'FENCED' ELSE 'DENIED' END;
            """)
            process.stdin.flush()
            ready, _, _ = select.select([process.stdout], [], [], 30)
            if not ready or process.stdout.readline().strip() != "FENCED":
                raise RuntimeError("publication lease unavailable")
            yield fence
            command = ""
            if fence.generation is not None:
                command += "\\set generation '" + fence.generation + "'\n"
                command += ("UPDATE docs_settings SET generation=:'generation',published_at=now() "
                            "WHERE lease_holder=:'holder' AND lease_until>now() RETURNING 'SAVED';\n")
            command += "COMMIT;\nSELECT 'COMMITTED';\n"
            output, _ = process.communicate(command, timeout=30)
            expected = ["SAVED", "COMMITTED"] if fence.generation is not None else ["COMMITTED"]
            if process.returncode or output.splitlines() != expected:
                raise RuntimeError("publication fence commit failed")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def roles_ok(self):
        checks = ["COALESCE(pg_has_role(current_user,to_regrole('docs_worker'),'MEMBER'),false)"]
        for table in ("docs_settings", "docs_modules", "docs_builds", "docs_requests", "docs_budget"):
            for privilege in ("SELECT", "INSERT", "UPDATE"):
                checks.append(f"has_table_privilege(current_user,'{table}','{privilege}')")
            checks.append(f"NOT has_table_privilege(current_user,'{table}','DELETE')")
        for table in ("listed", "overrides", "catalog_state"):
            checks.append(f"has_table_privilege(current_user,'{table}','SELECT')")
        for column in ("slug", "readme"):
            checks.append(f"has_column_privilege(current_user,'packages','{column}','SELECT')")
        for column in ("name", "repo", "description"):
            checks.append(f"NOT has_column_privilege(current_user,'packages','{column}','SELECT')")
        for privilege in ("INSERT", "UPDATE", "DELETE"):
            checks.append(f"NOT has_table_privilege(current_user,'packages','{privilege}')")
        checks.append("has_sequence_privilege(current_user,'docs_builds_id_seq','USAGE')")
        return self.query("SELECT (" + " AND ".join(checks) + ")::text;") == "true"
