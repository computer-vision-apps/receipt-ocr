"""Single-profile SQLite persistence with transactional review versioning."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import time
from uuid import uuid4

from backend.domain import LOCALES
from backend.pipeline import OCR_VERSION

SCHEMA = Path(__file__).with_name("schema.sql")
RETENTION_SECONDS = 24 * 60 * 60
MAX_DOCUMENTS = 40
MAX_VERSIONS = 40


class StoreError(Exception):
    pass


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def iso_time(timestamp):
    return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()


class Store:
    def __init__(self, path, *, retention_seconds=RETENTION_SECONDS):
        self.path = path
        self.retention_seconds = max(60, int(retention_seconds))

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")
            yield db

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA.read_text(encoding="utf-8") +
                                 "\nPRAGMA user_version = 2;\nCOMMIT;")
            elif version == 1:
                self._migrate_v1_to_v2(db)
            elif version != 2:
                raise RuntimeError("Unsupported receipt database version")
            db.execute("UPDATE documents SET status='failed', error_code='interrupted' WHERE status='processing'")
        self.expire()

    @staticmethod
    def _migrate_v1_to_v2(db):
        db.executescript(
            """
            PRAGMA foreign_keys = OFF;
            BEGIN IMMEDIATE;
            CREATE TABLE documents_v2 (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL CHECK(owner = 'local'),
                source_hash TEXT NOT NULL,
                locale TEXT NOT NULL CHECK(locale IN ('en-US', 'de-DE', 'id-ID', 'ms-MY')),
                status TEXT NOT NULL CHECK(status IN ('processing', 'needs_review', 'confirmed', 'failed')),
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                version INTEGER NOT NULL DEFAULT 0 CHECK(version BETWEEN 0 AND 40),
                error_code TEXT
            );
            INSERT INTO documents_v2 SELECT * FROM documents;
            DROP TABLE documents;
            ALTER TABLE documents_v2 RENAME TO documents;
            CREATE INDEX IF NOT EXISTS document_expiry ON documents(expires_at);
            PRAGMA user_version = 2;
            COMMIT;
            PRAGMA foreign_keys = ON;
            """
        )

    def expire(self):
        with self.connect() as db:
            db.execute("DELETE FROM documents WHERE owner='local' AND expires_at <= ?", (int(time()),))

    def create(self, raw, locale):
        document_id, now = str(uuid4()), int(time())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM documents WHERE owner='local' AND expires_at <= ?", (now,))
            if db.execute("SELECT count(*) FROM documents WHERE owner='local'").fetchone()[0] >= MAX_DOCUMENTS:
                raise StoreError("storage_limit")
            db.execute("INSERT INTO documents(id, owner, source_hash, locale, status, created_at, expires_at) "
                       "VALUES (?, 'local', ?, ?, 'processing', ?, ?)",
                       (document_id, hashlib.sha256(raw).hexdigest(), locale, now, now + self.retention_seconds))
        return document_id

    def finish(self, document_id, pages, tokens, fields, latency, geometry_version, *, engine_version=None):
        with self.connect() as db:
            updated = db.execute("UPDATE documents SET status='needs_review' "
                                 "WHERE id=? AND owner='local' AND status='processing' AND expires_at > ?",
                                 (document_id, int(time())))
            if updated.rowcount != 1:
                return False
            db.execute("INSERT INTO ocr_runs VALUES (?, ?, ?, ?, ?, ?)",
                       (document_id, engine_version or OCR_VERSION, geometry_version, latency,
                        json_text(pages), json_text(tokens)))
            db.execute("INSERT INTO extracted_fields VALUES (?, ?)", (document_id, json_text(fields)))
        return True

    def fail(self, document_id, code):
        with self.connect() as db:
            db.execute("UPDATE documents SET status='failed', error_code=? "
                       "WHERE id=? AND owner='local' AND status='processing'", (code, document_id))

    def reprocess(self, document_id, pages, tokens, fields, latency, geometry_version, *, engine_version=None):
        with self.connect() as db:
            updated = db.execute("UPDATE documents SET status='needs_review' "
                                 "WHERE id=? AND owner='local' AND status IN ('needs_review', 'confirmed') "
                                 "AND expires_at > ?",
                                 (document_id, int(time())))
            if updated.rowcount != 1:
                return False
            db.execute("UPDATE ocr_runs SET engine_version=?, preprocessing_version=?, latency_ms=?, pages=?, tokens=? "
                       "WHERE document_id=?",
                       (engine_version or OCR_VERSION, geometry_version, latency,
                        json_text(pages), json_text(tokens), document_id))
            db.execute("UPDATE extracted_fields SET proposal=? WHERE document_id=?", (json_text(fields), document_id))
        return True

    def list(self):
        with self.connect() as db:
            rows = db.execute("""
                SELECT d.*, f.proposal, c.values_json
                FROM documents d LEFT JOIN extracted_fields f ON f.document_id=d.id
                LEFT JOIN user_corrections c ON c.document_id=d.id AND c.version=d.version
                WHERE d.owner='local' AND d.expires_at > ? ORDER BY d.created_at DESC, d.rowid DESC
                """, (int(time()),))
            return [self.summary(row) for row in rows]

    @staticmethod
    def summary(row):
        values = json.loads(row["values_json"] or "null")
        if values is None and row["proposal"]:
            values = json.loads(row["proposal"])["values"]
        return {"documentId": row["id"], "status": row["status"], "locale": row["locale"],
                "currency": LOCALES[row["locale"]], "version": row["version"], "errorCode": row["error_code"],
                "createdAt": iso_time(row["created_at"]), "retentionExpiresAt": iso_time(row["expires_at"]),
                "merchant": values["merchant"] if values else None}

    def get(self, document_id):
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("""
                SELECT d.*, o.engine_version, o.preprocessing_version, o.latency_ms, o.pages, o.tokens,
                    f.proposal, c.values_json, c.difference_minor, c.reviewed_at, c.accepted_discrepancy
                FROM documents d LEFT JOIN ocr_runs o ON o.document_id=d.id
                LEFT JOIN extracted_fields f ON f.document_id=d.id
                LEFT JOIN user_corrections c ON c.document_id=d.id AND c.version=d.version
                WHERE d.id=? AND d.owner='local' AND d.expires_at > ?
                """, (document_id, int(time()))).fetchone()
            if not row:
                raise StoreError("not_found")
            result = self.summary(row)
            if row["proposal"]:
                result.update(proposal=json.loads(row["proposal"]), tokens=json.loads(row["tokens"]),
                              pages=json.loads(row["pages"]), run={"engine": row["engine_version"],
                              "preprocessing": row["preprocessing_version"], "latencyMs": row["latency_ms"]})
            if row["values_json"] and row["status"] == "confirmed":
                result.update(
                    review={
                        "values": json.loads(row["values_json"]),
                        "differenceMinor": row["difference_minor"],
                        "acceptedDiscrepancy": bool(row["accepted_discrepancy"]),
                        "reviewedAt": iso_time(row["reviewed_at"]),
                    }
                )
            return result

    def review(self, document_id, version, values, difference, accepted):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status, version FROM documents WHERE id=? AND owner='local' AND expires_at > ?",
                             (document_id, int(time()))).fetchone()
            if not row:
                raise StoreError("not_found")
            if row["status"] not in {"needs_review", "confirmed"}:
                raise StoreError("not_reviewable")
            if row["version"] != version:
                raise StoreError("version_conflict")
            if version == MAX_VERSIONS:
                raise StoreError("version_limit")
            db.execute(
                "INSERT INTO user_corrections VALUES (?, ?, 'local', ?, ?, ?, ?)",
                (
                    document_id,
                    version + 1,
                    int(time()),
                    json_text(values),
                    difference,
                    bool(difference and accepted),
                ),
            )
            db.execute("UPDATE documents SET version=?, status='confirmed' WHERE id=?", (version + 1, document_id))

    def delete(self, document_id):
        with self.connect() as db:
            result = db.execute("DELETE FROM documents WHERE id=? AND owner='local'", (document_id,))
            if not result.rowcount:
                raise StoreError("not_found")

    def clear(self):
        with self.connect() as db:
            db.execute("DELETE FROM documents WHERE owner='local'")
