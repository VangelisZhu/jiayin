import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet


def stamp():
    return int(time.time())


class Store:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.path.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path / "manager.sqlite3", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS documents(kind TEXT, id TEXT, body TEXT NOT NULL,
                PRIMARY KEY(kind,id));
            CREATE INDEX IF NOT EXISTS track_server_id ON documents(json_extract(body,'$.server_id')) WHERE kind='track';
            CREATE INDEX IF NOT EXISTS track_publication ON documents(json_extract(body,'$.published_revision')) WHERE kind='track';
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS document_versions(kind TEXT PRIMARY KEY, version INTEGER NOT NULL);
            CREATE TRIGGER IF NOT EXISTS track_version_insert AFTER INSERT ON documents
            WHEN NEW.kind='track' BEGIN
                INSERT INTO document_versions VALUES('track',1)
                ON CONFLICT(kind) DO UPDATE SET version=version+1;
            END;
            CREATE TRIGGER IF NOT EXISTS track_version_update AFTER UPDATE ON documents
            WHEN OLD.kind='track' OR NEW.kind='track' BEGIN
                INSERT INTO document_versions VALUES('track',1)
                ON CONFLICT(kind) DO UPDATE SET version=version+1;
            END;
            CREATE TRIGGER IF NOT EXISTS track_version_delete AFTER DELETE ON documents
            WHEN OLD.kind='track' BEGIN
                INSERT INTO document_versions VALUES('track',1)
                ON CONFLICT(kind) DO UPDATE SET version=version+1;
            END;
        """)
        self.db.commit()
        self.epoch = secrets.token_hex(8)
        key_path = self.path / "vault.key"
        if not key_path.exists():
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(Fernet.generate_key())
        self.vault = Fernet(key_path.read_bytes())

    @contextmanager
    def transaction(self):
        with self.lock:
            # Each helper can join a caller's transaction without committing its siblings.
            self.db.execute("SAVEPOINT unit")
            try:
                yield self.db
                self.db.execute("RELEASE unit")
            except BaseException:
                self.db.execute("ROLLBACK TO unit")
                self.db.execute("RELEASE unit")
                raise

    def documents(self, kind, where="1", params=()):
        # SQL fragments are internal constants, input is always bound separately.
        with self.lock:
            rows = self.db.execute("SELECT body FROM documents WHERE kind=? AND " + where,
                                   (kind, *params)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def keyed(self, kind):
        with self.lock:
            return {r[0]: json.loads(r[1]) for r in self.db.execute(
                "SELECT id,body FROM documents WHERE kind=?", (kind,))}

    def put_many(self, entries):
        with self.transaction() as db:
            db.executemany("INSERT INTO documents VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body WHERE body<>excluded.body",
                           ((kind, key, json.dumps(value, ensure_ascii=False)) for kind, key, value in entries))

    def put(self, kind, key, value):
        with self.transaction() as db:
            db.execute("INSERT INTO documents VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body", (kind, key, json.dumps(value, ensure_ascii=False)))
        return value

    def get(self, kind, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT body FROM documents WHERE kind=? AND id=?", (kind, key)).fetchone()
        return json.loads(row[0]) if row else default

    def all(self, kind):
        with self.lock:
            rows = self.db.execute("SELECT body FROM documents WHERE kind=? ORDER BY rowid", (kind,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def bound_tracks(self, server_id):
        with self.lock:
            rows = self.db.execute("""SELECT body FROM documents WHERE kind='track'
                AND json_extract(body,'$.server_id')=? AND NOT COALESCE(json_extract(body,'$.missing'),0)""", (server_id,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def publications(self, after):
        with self.lock:
            rows = self.db.execute("""SELECT body FROM documents WHERE kind='track'
                AND json_extract(body,'$.published_revision')>?
                AND json_extract(body,'$.server_id') IS NOT NULL
                AND NOT COALESCE(json_extract(body,'$.missing'),0)
                AND COALESCE(json_extract(body,'$.published_hash'),json_extract(body,'$.hash'))=json_extract(body,'$.hash')
                ORDER BY json_extract(body,'$.published_revision') LIMIT 50""", (max(0,after),)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def track_revision(self):
        # Triggers also cover direct SQL restores, deletes and transaction rollback.
        with self.lock:
            row = self.db.execute("SELECT version FROM document_versions WHERE kind='track'").fetchone()
        return row[0] if row else 0

    def delete(self, kind, key):
        with self.transaction() as db:
            db.execute("DELETE FROM documents WHERE kind=? AND id=?", (kind, key))

    def set_secret(self, key, value):
        self.put("secret", key, self.vault.encrypt(value.encode()).decode())

    def secret(self, key):
        value = self.get("secret", key)
        return self.vault.decrypt(value.encode()).decode() if value else ""

    def session(self):
        token = secrets.token_urlsafe(32)
        with self.transaction() as db:
            db.execute("DELETE FROM sessions WHERE expires<?", (stamp(),))
            db.execute("INSERT INTO sessions VALUES(?,?)", (token, stamp() + 3600 * 12))
        return token

    def authenticated(self, token):
        with self.lock:
            return self.db.execute("SELECT 1 FROM sessions WHERE token=? AND expires>?", (token, stamp())).fetchone() is not None
