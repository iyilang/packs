-- +miyrate Up
CREATE TABLE categories (slug TEXT COLLATE "C" PRIMARY KEY, name TEXT COLLATE "C" NOT NULL,
  description TEXT COLLATE "C" NOT NULL, icon TEXT COLLATE "C" NOT NULL, position BIGINT NOT NULL UNIQUE);
CREATE TABLE packages (
  slug TEXT COLLATE "C" PRIMARY KEY, name TEXT COLLATE "C" NOT NULL, module TEXT COLLATE "C" NOT NULL DEFAULT '',
  repo TEXT COLLATE "C", category TEXT COLLATE "C" NOT NULL REFERENCES categories (slug),
  description TEXT COLLATE "C" NOT NULL DEFAULT '', source TEXT COLLATE "C" NOT NULL,
  homepage TEXT COLLATE "C" NOT NULL DEFAULT '', usage TEXT COLLATE "C" NOT NULL, note TEXT COLLATE "C" NOT NULL DEFAULT '',
  license TEXT COLLATE "C" NOT NULL DEFAULT '',
  distribution TEXT COLLATE "C" NOT NULL CHECK (distribution IN ('Standard library', 'GitHub')),
  stars BIGINT, forks BIGINT, issues BIGINT, watchers BIGINT, contributors TEXT COLLATE "C",
  created TEXT COLLATE "C", pushed TEXT COLLATE "C", version TEXT COLLATE "C" NOT NULL DEFAULT '',
  released TEXT COLLATE "C" NOT NULL DEFAULT '', requires TEXT COLLATE "C" NOT NULL DEFAULT '', dependents BIGINT,
  topics TEXT COLLATE "C" NOT NULL DEFAULT '', readme TEXT COLLATE "C" NOT NULL DEFAULT '',
  readme_base TEXT COLLATE "C" NOT NULL DEFAULT '', manifest_module TEXT COLLATE "C",
  default_branch TEXT COLLATE "C" NOT NULL DEFAULT '');
CREATE UNIQUE INDEX packages_repo_key ON packages (lower(repo));
CREATE UNIQUE INDEX packages_github_module ON packages (lower(COALESCE(NULLIF(manifest_module, ''), module)))
  WHERE distribution = 'GitHub' AND COALESCE(NULLIF(manifest_module, ''), module) <> '';
CREATE TABLE overrides (repo TEXT COLLATE "C" PRIMARY KEY, category TEXT COLLATE "C" REFERENCES categories (slug),
  description TEXT COLLATE "C", note TEXT COLLATE "C", hidden BIGINT NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1)));
CREATE UNIQUE INDEX overrides_repo_key ON overrides (lower(repo));
CREATE TABLE moved (slug TEXT COLLATE "C" PRIMARY KEY, repo TEXT COLLATE "C" NOT NULL);
CREATE TABLE versions (
  slug TEXT COLLATE "C" NOT NULL REFERENCES packages (slug) ON DELETE CASCADE ON UPDATE CASCADE,
  position BIGINT NOT NULL CHECK (position >= 0), tag TEXT COLLATE "C" NOT NULL CHECK (tag ~ '^v[0-9]'),
  commit_sha TEXT COLLATE "C" NOT NULL, date TEXT COLLATE "C",
  iyi_mod TEXT COLLATE "C" CHECK (iyi_mod IS NULL OR length(iyi_mod) <= 65536),
  iyi_mod_state TEXT COLLATE "C" NOT NULL CHECK (iyi_mod_state IN ('present', 'absent', 'unknown')),
  CHECK ((iyi_mod IS NOT NULL) = (iyi_mod_state = 'present')), PRIMARY KEY (slug, tag), UNIQUE (slug, position));
CREATE TABLE catalog_state (id BOOLEAN PRIMARY KEY DEFAULT true CHECK (id), refreshed_at TIMESTAMPTZ NOT NULL,
  modules BIGINT NOT NULL, kept BIGINT NOT NULL);
CREATE VIEW package_topics AS
SELECT DISTINCT p.slug, t.topic FROM packages p
CROSS JOIN LATERAL regexp_split_to_table(lower(p.topics), '[ \t\n\r]+') AS t(topic)
WHERE p.distribution = 'GitHub' AND t.topic <> 'iyi' AND t.topic ~ '^[a-z0-9][a-z0-9-]*$';
CREATE VIEW listed AS
SELECT p.slug, p.name, COALESCE(NULLIF(p.manifest_module, ''), p.module) AS module, p.repo,
       COALESCE((SELECT min(t.topic) FROM package_topics t WHERE t.slug = p.slug), '~uncategorized') AS category,
       COALESCE(o.description, p.description) AS description, p.source, p.homepage,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN '' ELSE 'iyi get ' || p.manifest_module END AS usage,
       COALESCE(o.note, p.note) AS note, p.license, p.distribution, p.stars, p.forks, p.issues, p.watchers,
       p.contributors, p.created, p.pushed, p.version, p.released, p.requires, p.dependents, p.topics,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN 'unverified' ELSE 'manifest' END AS module_status,
       p.default_branch
FROM packages p LEFT JOIN overrides o ON lower(o.repo) = lower(p.repo)
WHERE p.distribution = 'GitHub' AND COALESCE(o.hidden, 0) = 0;
-- +miyrate StatementBegin
DO $$ BEGIN CREATE ROLE packs_read NOLOGIN; EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$;
-- +miyrate StatementEnd
GRANT USAGE ON SCHEMA public TO packs_read;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO packs_read;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO packs_read;
-- +miyrate Down
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM packs_read;
DROP VIEW listed;
DROP VIEW package_topics;
DROP TABLE catalog_state;
DROP TABLE versions;
DROP TABLE moved;
DROP TABLE overrides;
DROP TABLE packages;
DROP TABLE categories;
