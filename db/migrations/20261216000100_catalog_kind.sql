-- +miyrate Up
ALTER TABLE packages ADD COLUMN kind TEXT COLLATE "C" NOT NULL DEFAULT 'package' CHECK (kind IN ('package', 'application'));
CREATE OR REPLACE VIEW listed AS
SELECT p.slug, p.name, COALESCE(NULLIF(p.manifest_module, ''), p.module) AS module, p.repo,
       COALESCE((SELECT min(t.topic) FROM package_topics t WHERE t.slug = p.slug), '~uncategorized') AS category,
       COALESCE(o.description, p.description) AS description, p.source, p.homepage,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN '' ELSE 'iyi get ' || p.manifest_module END AS usage,
       COALESCE(o.note, p.note) AS note, p.license, p.distribution, p.stars, p.forks, p.issues, p.watchers,
       p.contributors, p.created, p.pushed, p.version, p.released, p.requires, p.dependents, p.topics,
       CASE WHEN p.manifest_module IS NULL OR p.manifest_module = '' THEN 'unverified' ELSE 'manifest' END AS module_status,
       p.default_branch, p.kind
FROM packages p LEFT JOIN overrides o ON lower(o.repo) = lower(p.repo)
WHERE p.distribution = 'GitHub' AND COALESCE(o.hidden, 0) = 0;
-- +miyrate Down
DROP VIEW listed;
ALTER TABLE packages DROP COLUMN kind;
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
GRANT SELECT ON listed TO packs_read, docs_worker;
