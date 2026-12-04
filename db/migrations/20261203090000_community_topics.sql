-- +miyrate Up
-- Old module paths were reconstructed from GitHub's spelling, not recorded
-- from iyi.mod. Leave them intact, but do not present them as verified.
ALTER TABLE packages ADD COLUMN manifest_module TEXT;

-- Topics are stored as space-separated GitHub topic names. A reserved slug
-- outside GitHub's topic alphabet represents modules with no specific topic.
CREATE VIEW package_topics AS
WITH RECURSIVE words(slug, topic, remaining) AS (
  SELECT slug, '', trim(lower(replace(replace(replace(topics, char(9), ' '), char(10), ' '), char(13), ' '))) || ' '
  FROM packages WHERE distribution = 'GitHub'
  UNION ALL
  SELECT slug, substr(remaining, 1, instr(remaining, ' ') - 1),
         ltrim(substr(remaining, instr(remaining, ' ') + 1))
  FROM words WHERE remaining <> ''
)
SELECT DISTINCT slug, topic FROM words
WHERE topic <> '' AND topic <> 'iyi'
  AND topic NOT GLOB '*[^a-z0-9-]*'
  AND substr(topic, 1, 1) GLOB '[a-z0-9]';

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
            ELSE 'manifest' END AS module_status
FROM packages p
LEFT JOIN overrides o ON o.repo = p.repo
LEFT JOIN package_topics t ON t.slug = p.slug
WHERE p.distribution = 'GitHub' AND COALESCE(o.hidden, 0) = 0
GROUP BY p.slug;

-- +miyrate Down
DROP VIEW listed;
DROP VIEW package_topics;
ALTER TABLE packages DROP COLUMN manifest_module;
CREATE VIEW listed AS
SELECT p.slug, p.name, p.module, p.repo,
       COALESCE(o.category, p.category) AS category,
       COALESCE(o.description, p.description) AS description,
       p.source, p.homepage, p.usage,
       COALESCE(o.note, p.note) AS note,
       p.license, p.distribution, p.stars, p.forks, p.issues, p.watchers,
       p.contributors, p.created, p.pushed, p.version, p.released,
       p.requires, p.dependents, p.topics
FROM packages p
LEFT JOIN overrides o ON o.repo = p.repo
WHERE COALESCE(o.hidden, 0) = 0;
