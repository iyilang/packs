"""Exercise the docs schema against a migrated disposable PostgreSQL database."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = json.loads((ROOT / 'spec/fixtures/docs/module-paths.json').read_text())


def literal(value):
    return "'" + value.replace("'", "''") + "'"


class DocsDatabaseTest(unittest.TestCase):
    def test_checks_and_privileges(self):
        url = os.environ.get('PACKS_TEST_DATABASE_URL')
        if not url:
            self.skipTest('PACKS_TEST_DATABASE_URL is not set')
        statements = ['BEGIN;',
                      "INSERT INTO docs_modules (module, source, repo, name, kind) VALUES ('github.com/fixture/module', 'catalog', 'fixture/module', 'fixture', 'application');"]
        for key, function, expected in (
            ('valid_modules', 'docs_valid_module', 'true'),
            ('invalid_modules', 'docs_valid_module', 'false'),
            ('valid_tags', 'docs_valid_tag', 'true'),
            ('invalid_tags', 'docs_valid_tag', 'false'),
        ):
            for value in FIXTURES[key]:
                statements.append(
                    "DO $$ BEGIN IF %s(%s) IS DISTINCT FROM %s THEN RAISE EXCEPTION 'fixture mismatch'; END IF; END $$;"
                    % (function, literal(value), expected)
                )
                if function == 'docs_valid_module':
                    insert = ("INSERT INTO docs_modules (module, source, repo, name) VALUES (%s, 'request', 'fixture', 'fixture') ON CONFLICT DO NOTHING" % literal(value))
                    request = ("INSERT INTO docs_requests (module) VALUES (%s) ON CONFLICT DO NOTHING" % literal(value))
                else:
                    insert = ("INSERT INTO docs_builds (module, tag, commit_sha, compiler, pipeline, origin, priority) VALUES ('github.com/fixture/module', %s, repeat('a',40), '0.22.0', repeat('b',64), 'catalog', 1) ON CONFLICT DO NOTHING" % literal(value))
                    request = ("INSERT INTO docs_requests (module, tag) VALUES ('github.com/fixture/module', %s) ON CONFLICT DO NOTHING" % literal(value))
                for sql in (insert, request):
                    if expected == 'true':
                        statements.append(sql + ';')
                    else:
                        statements.append("DO $$ BEGIN BEGIN " + sql + "; RAISE EXCEPTION 'invalid fixture accepted'; EXCEPTION WHEN check_violation THEN NULL; END; END $$;")
        statements.append("""
INSERT INTO docs_builds (module, tag, commit_sha, compiler, pipeline, origin, priority)
VALUES ('github.com/fixture/module', 'v1.0.0', repeat('a',40), '0.22.0', repeat('b',64), 'catalog', 1);
SET LOCAL ROLE docs_web;
SELECT module, tag, state FROM docs_requests;
INSERT INTO docs_requests (module, tag) VALUES ('github.com/fixture/module', 'v1.0.0');
UPDATE docs_requests SET requested_at = now() WHERE module = 'github.com/fixture/module';
SELECT state, kind, reason FROM docs_builds;
DO $$ BEGIN
  BEGIN UPDATE docs_requests SET state = 'invalid'; RAISE EXCEPTION 'state update was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN INSERT INTO docs_builds (module) VALUES ('github.com/fixture/module'); RAISE EXCEPTION 'build insert was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN PERFORM record FROM docs_builds; RAISE EXCEPTION 'record read was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN PERFORM attempt_day FROM docs_builds; RAISE EXCEPTION 'attempt day read was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN PERFORM selected FROM docs_builds; RAISE EXCEPTION 'selection read was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN PERFORM day_attempts FROM docs_builds; RAISE EXCEPTION 'daily attempts read was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN PERFORM attempts, next_attempt_at FROM docs_requests; RAISE EXCEPTION 'retry read was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN PERFORM * FROM listed; RAISE EXCEPTION 'listed read was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
SET LOCAL ROLE docs_worker;
DO $$ BEGIN
  IF NOT (SELECT selected FROM docs_builds WHERE module = 'github.com/fixture/module' AND tag = 'v1.0.0') THEN
    RAISE EXCEPTION 'new build was not selected by default';
  END IF;
  IF (SELECT day_attempts FROM docs_builds WHERE module = 'github.com/fixture/module' AND tag = 'v1.0.0') <> 0 THEN
    RAISE EXCEPTION 'new build daily attempts were not zero';
  END IF;
END $$;
UPDATE docs_builds SET selected = FALSE, day_attempts = 2 WHERE module = 'github.com/fixture/module' AND tag = 'v1.0.0';
DO $$ BEGIN
  IF (SELECT selected FROM docs_builds WHERE module = 'github.com/fixture/module' AND tag = 'v1.0.0') THEN
    RAISE EXCEPTION 'worker could not clear build selection';
  END IF;
  IF (SELECT day_attempts FROM docs_builds WHERE module = 'github.com/fixture/module' AND tag = 'v1.0.0') <> 2 THEN
    RAISE EXCEPTION 'worker could not update daily attempts';
  END IF;
  BEGIN
    UPDATE docs_builds SET day_attempts = -1 WHERE module = 'github.com/fixture/module' AND tag = 'v1.0.0';
    RAISE EXCEPTION 'negative daily attempts accepted';
  EXCEPTION WHEN check_violation THEN NULL; END;
END $$;
UPDATE docs_settings SET compiler = '0.22.0', pipeline = repeat('a', 64), identity_changed_at = now()
WHERE compiler <> '0.22.0' OR pipeline <> repeat('a', 64);
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM docs_settings WHERE compiler = '0.22.0' AND pipeline = repeat('a', 64) AND identity_changed_at IS NOT NULL) THEN
    RAISE EXCEPTION 'identity timestamp not recorded';
  END IF;
END $$;
UPDATE docs_builds SET attempts = 4, attempt_day = (now() AT TIME ZONE 'UTC')::date - 1;
UPDATE docs_builds SET attempts = CASE WHEN attempt_day IS DISTINCT FROM (now() AT TIME ZONE 'UTC')::date THEN 0 ELSE attempts END + 1,
  attempt_day = (now() AT TIME ZONE 'UTC')::date;
DO $$ BEGIN
  IF (SELECT attempts FROM docs_builds WHERE module = 'github.com/fixture/module' AND tag = 'v1.0.0') <> 1 THEN
    RAISE EXCEPTION 'attempt count did not reset on new UTC day';
  END IF;
END $$;
UPDATE docs_requests SET attempts = 1, next_attempt_at = now(), reason_kind = 'application';
DO $$ BEGIN
  BEGIN DELETE FROM docs_requests; RAISE EXCEPTION 'worker delete was allowed';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
DO $$ BEGIN
  BEGIN INSERT INTO docs_modules (module, source, repo, name) VALUES ('github.com/o/a..b', 'catalog', 'x', 'x'); RAISE EXCEPTION 'bad module accepted';
  EXCEPTION WHEN check_violation THEN NULL; END;
  BEGIN INSERT INTO docs_requests (module, tag) VALUES ('github.com/o/p', 'v1.0.0-01'); RAISE EXCEPTION 'bad tag accepted';
  EXCEPTION WHEN check_violation THEN NULL; END;
  BEGIN UPDATE docs_modules SET kind = 'other'; RAISE EXCEPTION 'bad kind accepted';
  EXCEPTION WHEN check_violation THEN NULL; END;
END $$;
ROLLBACK;
""")
        parsed = urlsplit(url)
        env = {**os.environ, 'PGHOST': parsed.hostname or '', 'PGPORT': str(parsed.port or 5432),
               'PGUSER': unquote(parsed.username or ''), 'PGPASSWORD': unquote(parsed.password or ''),
               'PGDATABASE': parsed.path.lstrip('/'), 'PGSSLMODE': 'disable'}
        result = subprocess.run(['psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1'],
                                input='\n'.join(statements), text=True, capture_output=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
