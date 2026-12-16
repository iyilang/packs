#!/usr/bin/env python3
"""PostgreSQL access for the docs worker, via psql and libpq environment."""
import base64
import json
import os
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
        for name, value in variables.items():
            if not name.isidentifier():
                raise ValueError("invalid SQL variable")
            value = str(value)
            if len(value.encode("utf-8")) > 16000:
                encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
                chunks = [encoded[i:i + 16000] for i in range(0, len(encoded), 16000)]
                expression = "convert_from(decode(" + "||".join(
                    ":'" + name + "_" + str(i) + "'" for i in range(len(chunks))) + ",'base64'),'UTF8')"
                sql = sql.replace(":'" + name + "'", expression)
                for i, chunk in enumerate(chunks):
                    args.extend(("-v", f"{name}_{i}={chunk}"))
            else:
                args.extend(("-v", f"{name}={value}"))
        result = subprocess.run(args, input=sql, text=True, stdout=subprocess.PIPE,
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
