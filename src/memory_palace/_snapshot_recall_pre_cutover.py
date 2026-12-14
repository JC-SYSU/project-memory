"""Unchanged recall source before the paired App/helper is installed.

Do not fall back here after the Rust backend has been selected. The previous
index file is kept isolated because it contains full bodies, not 4k projections.
Remove this transition path once the paired production rollout is complete.
"""
from contextlib import contextmanager
import sqlite3

from .codex_auto_intake import excluded_from_auto_intake
from .session_browser import _collect, _load_messages
from .session_slice_index import _current, _fingerprint, _segmented, _source_signature
from .session_snapshot_recall import (
    SnapshotRecallError, _cap_view, _connect_writer, _message_digest,
    _object_terms, index_path,
)

PREVIOUS_INDEX = "session-snapshot-recall-v1.sqlite3"


def _upsert_session(db: sqlite3.Connection, project: str, info) -> int:
    before = _source_signature(info.files)
    prior = db.execute("SELECT client,count,digest,source_signature FROM state WHERE session=?",
                       (info.session_id,)).fetchone()
    if prior and prior[0] == info.client and prior[3] == before and _current(before):
        return 0
    messages = _load_messages(info.client, info.files, project=project,
                              session_id=info.session_id)
    after = _source_signature(info.files)
    if before != after:
        raise SnapshotRecallError("source_changed_during_read")
    digest = _fingerprint(messages)
    if prior and prior == (info.client, len(messages), digest, after):
        return 0
    with db:
        old = db.execute("SELECT docid FROM messages WHERE session=?", (info.session_id,)).fetchall()
        db.executemany("DELETE FROM fts WHERE rowid=?", old)
        db.execute("DELETE FROM messages WHERE session=?", (info.session_id,))
        for ordinal, message in enumerate(messages):
            body = message.text
            row = db.execute(
                "INSERT INTO messages(session,client,ordinal,role,timestamp,body,digest) "
                "VALUES(?,?,?,?,?,?,?)",
                (info.session_id, info.client, ordinal, message.role, message.timestamp, body,
                 _message_digest(message.role, message.timestamp, body)),
            )
            indexed = _segmented(_cap_view(body)) + " " + " ".join(_object_terms(_cap_view(body)))
            db.execute("INSERT INTO fts(rowid,body) VALUES(?,?)", (row.lastrowid, indexed))
        db.execute(
            "INSERT INTO state VALUES(?,?,?,?,?) ON CONFLICT(session) DO UPDATE SET "
            "client=excluded.client,count=excluded.count,digest=excluded.digest,"
            "source_signature=excluded.source_signature",
            (info.session_id, info.client, len(messages), digest, after),
        )
    return len(messages)


@contextmanager
def reader(project: str):
    """Incrementally refresh eligible sessions while preserving archived snapshots."""
    path = index_path(project).with_name(PREVIOUS_INDEX)
    db = _connect_writer(project, path)
    try:
        updated = _refresh(db, project)
        db.execute("BEGIN")
        yield db, {"updated_messages": updated, "updated_sessions": 0, "status": "legacy"}
    finally:
        db.close()


def _refresh(db: sqlite3.Connection, project: str) -> int:
    updated = 0
    failures = []
    sessions = _collect(project)
    for info in sessions.values():
        if (not info.available or info.client == "codex" and info.files
                and excluded_from_auto_intake(info.files[0])):
            continue
        try:
            updated += _upsert_session(db, project, info)
        except (OSError, ValueError, UnicodeDecodeError, SnapshotRecallError) as exc:
            failures.append({"session": info.session_id, "error": type(exc).__name__})
    if failures:
        raise SnapshotRecallError("snapshot_refresh_incomplete")
    return updated
