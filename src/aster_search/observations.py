"""Private, bounded storage for an operator's single-project source observations."""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from .inventory import _stamp
from .security import parse_http_url

MAX_OBSERVATIONS = 4096
MAX_NOTE_CHARS = 4096


class ObservationStore:
    """Use a dedicated store per authorized project/client trust boundary."""

    def __init__(self, directory: str):
        root = Path(directory)
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise ValueError("Observation storage requires an existing absolute private directory.")
        info = root.stat()
        if os.name != "posix" or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Observation storage requires a private directory owned by the service.")
        path = root / "observations.sqlite3"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise ValueError("The observation database must be a private, service-owned file.")
        finally:
            os.close(fd)
        self.uri = path.as_uri() + "?mode=rw"
        with self._connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS source_observations (
                observation_id TEXT PRIMARY KEY, revision TEXT NOT NULL,
                source_url TEXT NOT NULL, observed_at TEXT NOT NULL, note TEXT NOT NULL,
                saved_at TEXT NOT NULL)""")

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self.uri, uri=True, timeout=3)) as db, db:
                db.row_factory = sqlite3.Row
                if write:
                    db.execute("PRAGMA max_page_count = 32768")
                    db.execute("BEGIN IMMEDIATE")
                yield db
        except sqlite3.Error as exc:
            raise ValueError("Observation storage is unavailable.") from exc

    def save(self, observation_id: UUID, source_url: str, observed_at: str, note: str) -> dict:
        parse_http_url(source_url)
        timestamp = _stamp(observed_at)
        if timestamp is None:
            raise ValueError("observed_at requires an ISO 8601 timestamp with timezone.")
        if not note.strip() or len(note) > MAX_NOTE_CHARS:
            raise ValueError("An observation requires a note of 1 to 4096 characters.")
        # Keep the submitted citation, including its fragment, in the evidence record.
        value = (source_url, timestamp.isoformat(), note)
        key = str(observation_id)
        with self._connection(write=True) as db:
            prior = db.execute(
                "SELECT source_url, observed_at, note, revision FROM source_observations WHERE observation_id = ?",
                (key,),
            ).fetchone()
            if prior is not None:
                if prior[:3] != value:
                    return {"status": "conflict", "observation_id": key}
                return {"status": "ok", "observation_id": key, "revision": prior["revision"], "created": False}
            if db.execute("SELECT count(*) FROM source_observations").fetchone()[0] >= MAX_OBSERVATIONS:
                return {"status": "limit_reached", "limit": MAX_OBSERVATIONS}
            revision = str(uuid4())
            db.execute(
                "INSERT INTO source_observations (observation_id, revision, source_url, observed_at, note, saved_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (key, revision, *value, datetime.now(UTC).isoformat()),
            )
            return {"status": "ok", "observation_id": key, "revision": revision, "created": True}

    def get(self, observation_id: UUID) -> dict:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM source_observations WHERE observation_id = ?", (str(observation_id),),
            ).fetchone()
        if row is None:
            return {"status": "not_found", "observation_id": str(observation_id)}
        return {"status": "ok", "observation": {**dict(row), "source_verification": "caller_supplied_unverified"}}

    def delete(self, observation_id: UUID, expected_revision: UUID) -> dict:
        key = str(observation_id)
        with self._connection(write=True) as db:
            deleted = db.execute(
                "DELETE FROM source_observations WHERE observation_id = ? AND revision = ?",
                (key, str(expected_revision)),
            )
            if deleted.rowcount == 1:
                return {"status": "ok", "observation_id": key, "deleted": True}
            exists = db.execute(
                "SELECT 1 FROM source_observations WHERE observation_id = ?", (key,),
            ).fetchone()
            return {"status": "conflict" if exists else "not_found", "observation_id": key}
