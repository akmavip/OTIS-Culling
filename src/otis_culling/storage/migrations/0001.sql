-- CM02: minimal durable project/session/assets/decision schema.
-- All DDL and version bookkeeping are committed together; customer source
-- folders are NEVER opened for write.
BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS schema_meta (
    version INTEGER PRIMARY KEY,
    installed_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_roots (
    root_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    canonical_path TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('JPG','RAW')),
    scan_recursively INTEGER NOT NULL CHECK(scan_recursively IN (0,1)),
    UNIQUE(project_id,canonical_path,kind)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    generation INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS photo_assets (
    asset_id TEXT PRIMARY KEY,
    root_id TEXT NOT NULL REFERENCES source_roots(root_id),
    relative_path TEXT NOT NULL,
    normalized_rel TEXT NOT NULL,
    source_path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    UNIQUE(root_id, normalized_rel, media_type)
);
CREATE TABLE IF NOT EXISTS run_assets (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    asset_id TEXT NOT NULL REFERENCES photo_assets(asset_id),
    PRIMARY KEY(run_id, asset_id)
);
CREATE TABLE IF NOT EXISTS decisions (
    run_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    auto_decision TEXT NOT NULL,
    manual_override TEXT,
    effective_decision TEXT NOT NULL,
    issue_tags_json TEXT NOT NULL DEFAULT '[]',
    reasons_json TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY(run_id,asset_id),
    FOREIGN KEY(run_id,asset_id) REFERENCES run_assets(run_id,asset_id)
);
CREATE TABLE IF NOT EXISTS decision_history (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT NOT NULL,
    run_revision INTEGER NOT NULL,
    created_at_utc TEXT NOT NULL,
    FOREIGN KEY(run_id,asset_id) REFERENCES run_assets(run_id,asset_id)
);
CREATE TABLE IF NOT EXISTS legacy_imports (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    legacy_sha256 TEXT NOT NULL,
    imported_count INTEGER NOT NULL,
    imported_at_utc TEXT NOT NULL,
    PRIMARY KEY(run_id,legacy_sha256)
);
CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project_id);
CREATE INDEX IF NOT EXISTS idx_run_assets_run ON run_assets(run_id);
CREATE INDEX IF NOT EXISTS idx_decisions_run_effective ON decisions(run_id,effective_decision);
CREATE INDEX IF NOT EXISTS idx_history_run_revision ON decision_history(run_id,run_revision);

INSERT OR IGNORE INTO schema_meta(version,installed_at_utc)
VALUES(1, strftime('%Y-%m-%dT%H:%M:%fZ','now'));
PRAGMA user_version = 1;
COMMIT;
