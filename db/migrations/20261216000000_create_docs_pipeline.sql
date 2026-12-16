-- +miyrate Up
-- +miyrate StatementBegin
CREATE FUNCTION docs_valid_module(value TEXT) RETURNS BOOLEAN
LANGUAGE SQL IMMUTABLE STRICT PARALLEL SAFE AS $$
  SELECT value ~ '^github\.com/[a-z0-9]([a-z0-9-]{0,37}[a-z0-9])?/[a-z0-9][a-z0-9._-]{0,99}(/v([2-9]|[1-9][0-9]+))?$'
    AND strpos(split_part(value, '/', 3), '..') = 0
    AND (split_part(value, '/', 4) = '' OR
         length(substring(split_part(value, '/', 4) from 2)) < 10 OR
         (length(substring(split_part(value, '/', 4) from 2)) = 10 AND
          substring(split_part(value, '/', 4) from 2) COLLATE "C" <= '2147483647'));
$$;
-- +miyrate StatementEnd
-- +miyrate StatementBegin
CREATE FUNCTION docs_valid_tag(value TEXT) RETURNS BOOLEAN
LANGUAGE SQL IMMUTABLE STRICT PARALLEL SAFE AS $$
  SELECT value ~ '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-([0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*))?(\+([0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*))?$'
    AND NOT EXISTS (
      SELECT 1 FROM unnest(string_to_array(split_part(split_part(substring(value from 2), '-', 1), '+', 1), '.')) AS n
      WHERE length(n) > 10 OR (length(n) = 10 AND n COLLATE "C" > '2147483647')
    )
    AND NOT EXISTS (
      SELECT 1 FROM unnest(string_to_array(COALESCE(substring(split_part(value, '+', 1) from '^[^-]+-(.*)$'), ''), '.')) AS n
      WHERE n ~ '^0[0-9]+$'
    );
$$;
-- +miyrate StatementEnd
CREATE TABLE docs_settings (id BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
  compiler TEXT COLLATE "C" NOT NULL DEFAULT '', pipeline TEXT COLLATE "C" NOT NULL DEFAULT '', identity_changed_at TIMESTAMPTZ,
  generation TEXT COLLATE "C" NOT NULL DEFAULT '', published_at TIMESTAMPTZ, capacity_until TIMESTAMPTZ,
  catalog_synced_at TIMESTAMPTZ, lease_holder TEXT COLLATE "C" NOT NULL DEFAULT '', lease_until TIMESTAMPTZ);
INSERT INTO docs_settings DEFAULT VALUES;
CREATE TABLE docs_modules (module TEXT COLLATE "C" PRIMARY KEY CHECK (docs_valid_module(module)),
  owner TEXT COLLATE "C" GENERATED ALWAYS AS (split_part(module, '/', 2)) STORED,
  source TEXT COLLATE "C" NOT NULL CHECK (source IN ('catalog','request')), hidden BOOLEAN NOT NULL DEFAULT FALSE,
  kind TEXT COLLATE "C" NOT NULL DEFAULT 'package' CHECK (kind IN ('package','application')),
  repo TEXT COLLATE "C" NOT NULL, name TEXT COLLATE "C" NOT NULL, description TEXT COLLATE "C" NOT NULL DEFAULT '',
  readme_markdown TEXT, discovery TEXT COLLATE "C" NOT NULL DEFAULT 'pending' CHECK (discovery IN ('pending','complete','deferred')),
  discovery_error TEXT COLLATE "C" NOT NULL DEFAULT '', tags_total INTEGER NOT NULL DEFAULT 0,
  discovered_at TIMESTAMPTZ, last_requested_at TIMESTAMPTZ);
CREATE TABLE docs_builds (id BIGSERIAL PRIMARY KEY,
  module TEXT COLLATE "C" NOT NULL REFERENCES docs_modules (module),
  owner TEXT COLLATE "C" GENERATED ALWAYS AS (split_part(module, '/', 2)) STORED,
  tag TEXT COLLATE "C" NOT NULL CHECK (docs_valid_tag(tag)),
  commit_sha TEXT COLLATE "C" NOT NULL CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  compiler TEXT COLLATE "C" NOT NULL, pipeline TEXT COLLATE "C" NOT NULL CHECK (pipeline ~ '^[0-9a-f]{64}$'),
  origin TEXT COLLATE "C" NOT NULL CHECK (origin IN ('catalog','request')),
  selected BOOLEAN NOT NULL DEFAULT TRUE,
  priority SMALLINT NOT NULL CHECK (priority BETWEEN 0 AND 3),
  state TEXT COLLATE "C" NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','building','built','empty','failed')),
  kind TEXT COLLATE "C" NOT NULL DEFAULT '', reason TEXT COLLATE "C" NOT NULL DEFAULT '' CHECK (length(reason) <= 1024),
  attempts INTEGER NOT NULL DEFAULT 0, day_attempts INTEGER NOT NULL DEFAULT 0 CHECK (day_attempts >= 0),
  attempt_day DATE, next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  enqueued_at TIMESTAMPTZ NOT NULL DEFAULT now(), started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
  builder_seconds INTEGER NOT NULL DEFAULT 0,
  record TEXT CHECK (record IS NULL OR octet_length(record) <= 1048576),
  export_sha256 TEXT COLLATE "C" CHECK (export_sha256 IS NULL OR export_sha256 ~ '^[0-9a-f]{64}$'), export_bytes BIGINT,
  UNIQUE (module, tag, commit_sha, compiler, pipeline));
CREATE INDEX docs_builds_queue ON docs_builds (priority DESC, enqueued_at) WHERE state = 'queued';
CREATE TABLE docs_requests (module TEXT COLLATE "C" NOT NULL CHECK (docs_valid_module(module)),
  tag TEXT COLLATE "C" NOT NULL DEFAULT '' CHECK (tag = '' OR docs_valid_tag(tag)),
  owner TEXT COLLATE "C" GENERATED ALWAYS AS (split_part(module, '/', 2)) STORED,
  state TEXT COLLATE "C" NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','checking','linked','invalid')),
  reason_kind TEXT COLLATE "C" NOT NULL DEFAULT '' CHECK (reason_kind IN ('','not_found','not_module','no_releases',
    'version_not_found','outside_window','hidden','upstream_error','application')),
  reason TEXT COLLATE "C" NOT NULL DEFAULT '' CHECK (length(reason) <= 512),
  build_id BIGINT REFERENCES docs_builds (id),
  attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TIMESTAMPTZ,
  requested_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (module, tag));
CREATE INDEX docs_requests_pending ON docs_requests (requested_at) WHERE state IN ('queued','checking');
CREATE INDEX docs_requests_recent ON docs_requests (requested_at);
CREATE TABLE docs_budget (day DATE NOT NULL, bucket TEXT COLLATE "C" NOT NULL, seconds INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, bucket));
-- +miyrate StatementBegin
DO $$ BEGIN CREATE ROLE docs_worker NOLOGIN; EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$;
-- +miyrate StatementEnd
-- +miyrate StatementBegin
DO $$ BEGIN CREATE ROLE docs_web NOLOGIN; EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$;
-- +miyrate StatementEnd
GRANT USAGE ON SCHEMA public TO docs_worker, docs_web;
GRANT SELECT ON listed, overrides, catalog_state TO docs_worker;
GRANT SELECT (slug, readme) ON packages TO docs_worker;
GRANT SELECT, INSERT, UPDATE ON docs_settings, docs_modules, docs_builds, docs_requests, docs_budget TO docs_worker;
GRANT USAGE ON SEQUENCE docs_builds_id_seq TO docs_worker;
GRANT SELECT ON docs_settings TO docs_web;
GRANT SELECT (module, tag, owner, state, reason_kind, reason, build_id, requested_at, updated_at) ON docs_requests TO docs_web;
GRANT SELECT (id, module, tag, state, kind, reason, priority, enqueued_at, started_at, finished_at) ON docs_builds TO docs_web;
GRANT INSERT (module, tag) ON docs_requests TO docs_web;
GRANT UPDATE (requested_at) ON docs_requests TO docs_web;
-- +miyrate Down
DROP TABLE docs_requests;
DROP TABLE docs_builds;
DROP TABLE docs_modules;
DROP TABLE docs_budget;
DROP TABLE docs_settings;
DROP FUNCTION docs_valid_tag(TEXT);
DROP FUNCTION docs_valid_module(TEXT);
