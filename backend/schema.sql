CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL CHECK(length(owner) BETWEEN 1 AND 64),
    source_hash TEXT NOT NULL,
    locale TEXT NOT NULL CHECK(locale IN ('en-US', 'de-DE', 'id-ID', 'ms-MY')),
    status TEXT NOT NULL CHECK(status IN ('processing', 'needs_review', 'confirmed', 'failed')),
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 0 CHECK(version BETWEEN 0 AND 40),
    error_code TEXT
);
CREATE INDEX IF NOT EXISTS document_expiry ON documents(expires_at);
CREATE INDEX IF NOT EXISTS document_owner_expiry ON documents(owner, expires_at);

CREATE TABLE IF NOT EXISTS ocr_runs (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    engine_version TEXT NOT NULL,
    preprocessing_version TEXT NOT NULL,
    latency_ms REAL NOT NULL,
    pages TEXT NOT NULL,
    tokens TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extracted_fields (
    document_id TEXT PRIMARY KEY REFERENCES ocr_runs(document_id) ON DELETE CASCADE,
    proposal TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_corrections (
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    actor TEXT NOT NULL CHECK(length(actor) BETWEEN 1 AND 64),
    reviewed_at INTEGER NOT NULL,
    values_json TEXT NOT NULL,
    difference_minor INTEGER,
    accepted_discrepancy INTEGER NOT NULL CHECK(accepted_discrepancy IN (0, 1)),
    PRIMARY KEY(document_id, version)
);
