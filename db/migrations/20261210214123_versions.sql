-- +miyrate Up
ALTER TABLE packages ADD COLUMN default_branch TEXT NOT NULL DEFAULT '';
CREATE TABLE versions (
  slug TEXT NOT NULL REFERENCES packages (slug) ON DELETE CASCADE ON UPDATE CASCADE,
  position INTEGER NOT NULL CHECK (position >= 0),          -- 0 = latest
  tag TEXT NOT NULL CHECK (tag GLOB 'v[0-9]*'),
  commit_sha TEXT NOT NULL,
  date TEXT,                                               -- RFC 3339; NULL = unknown
  iyi_mod TEXT CHECK (iyi_mod IS NULL OR length(iyi_mod) <= 65536),
  iyi_mod_state TEXT NOT NULL CHECK (iyi_mod_state IN ('present','absent','unknown')),
  CHECK ((iyi_mod IS NOT NULL) = (iyi_mod_state = 'present')),
  PRIMARY KEY (slug, tag), UNIQUE (slug, position));
CREATE UNIQUE INDEX packages_github_module ON packages
  (lower(COALESCE(NULLIF(manifest_module,''), module)))
  WHERE distribution = 'GitHub' AND COALESCE(NULLIF(manifest_module,''), module) <> '';
DROP VIEW listed;
CREATE VIEW listed AS
SELECT p.slug, p.name, COALESCE(NULLIF(p.manifest_module, ''), p.module) AS module, p.repo,
       COALESCE(MIN(t.topic), '~uncategorized') AS category,
       COALESCE(o.description, p.description) AS description,
       p.source, p.homepage,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN ''
            ELSE 'iyi get ' || p.manifest_module END AS usage,
       COALESCE(o.note, p.note) AS note,
       p.license, p.distribution, p.stars, p.forks, p.issues, p.watchers,
       p.contributors, p.created, p.pushed, p.version, p.released,
       p.requires, p.dependents, p.topics,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN 'unverified'
            ELSE 'manifest' END AS module_status,
       p.default_branch
FROM packages p
LEFT JOIN overrides o ON o.repo = p.repo
LEFT JOIN package_topics t ON t.slug = p.slug
WHERE p.distribution = 'GitHub' AND COALESCE(o.hidden, 0) = 0
GROUP BY p.slug;

-- +miyrate Down
DROP VIEW listed;
DROP INDEX packages_github_module;
DROP TABLE versions;
ALTER TABLE packages DROP COLUMN default_branch;
CREATE VIEW listed AS
SELECT p.slug, p.name, COALESCE(NULLIF(p.manifest_module, ''), p.module) AS module, p.repo,
       COALESCE(MIN(t.topic), '~uncategorized') AS category,
       COALESCE(o.description, p.description) AS description,
       p.source, p.homepage,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN ''
            ELSE 'iyi get ' || p.manifest_module END AS usage,
       COALESCE(o.note, p.note) AS note,
       p.license, p.distribution, p.stars, p.forks, p.issues, p.watchers,
       p.contributors, p.created, p.pushed, p.version, p.released,
       p.requires, p.dependents, p.topics,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN 'unverified'
            ELSE 'manifest' END AS module_status
FROM packages p
LEFT JOIN overrides o ON o.repo = p.repo
LEFT JOIN package_topics t ON t.slug = p.slug
WHERE p.distribution = 'GitHub' AND COALESCE(o.hidden, 0) = 0
GROUP BY p.slug;
