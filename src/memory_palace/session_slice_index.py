"""Project-local, rebuildable search index for visible session messages.

The writer is explicit and independent of the reader app. The MCP side only
opens an existing index read-only; it never discovers sources or writes files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
from pathlib import Path
from contextlib import closing
from urllib.parse import quote

import jieba

from .diag_log import log_event, short_error
from .project_paths import project_paths_for_cwd
from .codex_auto_intake import excluded_from_auto_intake
from .session_browser import _collect, _load_messages
from .session_export import estimate_tokens

MESSAGE_CAP = 4_000
SLICE_CAP = 8_000
INDEX_NAME = "session-slices-v1.sqlite3"
MARKER = "\n[后续内容已省略；原始会话仍可读取]"
_ALNUM = re.compile(r"[A-Za-z0-9_./:#-]{3,}")
_CJK = re.compile(r"[\u3400-\u9fff]")


def index_path(project: str) -> Path:
    return Path(project_paths_for_cwd(project).state_directory) / INDEX_NAME


def _cap(text: str) -> str:
    if estimate_tokens(text) <= MESSAGE_CAP:
        return text
    allowance = MESSAGE_CAP - estimate_tokens(MARKER) - 1
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= allowance:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + MARKER


def _segmented(text: str) -> str:
    return " ".join(jieba.cut_for_search(unicodedata.normalize("NFKC", text).casefold(), HMM=False))


def _fingerprint(messages: list) -> str:
    digest = hashlib.sha256()
    for message in messages:
        digest.update(message.role.encode())
        digest.update(b"\0")
        digest.update(message.text.encode())
        digest.update(b"\0")
    return digest.hexdigest()


def _source_signature(files: list[str]) -> str:
    return json.dumps([(path, os.stat(path).st_size, os.stat(path).st_mtime_ns)
                       for path in files], separators=(",", ":"))


def _current(signature: str) -> bool:
    try:
        files = json.loads(signature)
        return bool(files) and all(
            (os.stat(path).st_size, os.stat(path).st_mtime_ns) == (size, modified)
            for path, size, modified in files
        )
    except (OSError, ValueError, TypeError):
        return False


def _writer(project: str) -> sqlite3.Connection:
    path = index_path(project)
    if not path.parent.is_dir():
        raise FileNotFoundError("project memory directory does not exist")
    db = sqlite3.connect(path, timeout=5)
    os.chmod(path, 0o600)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS state(session TEXT PRIMARY KEY, client TEXT NOT NULL,
            count INTEGER NOT NULL, digest TEXT NOT NULL, slice INTEGER NOT NULL,
            tokens INTEGER NOT NULL, source_signature TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS docs(docid INTEGER PRIMARY KEY, session TEXT NOT NULL,
            client TEXT NOT NULL, ord INTEGER NOT NULL, slice INTEGER NOT NULL,
            role TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(session,client,ord));
        CREATE INDEX IF NOT EXISTS docs_slice ON docs(session,slice,ord);
        CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(body, tokenize='unicode61');
    """)
    return db


def update_session(db: sqlite3.Connection, project: str, info) -> int:
    before = _source_signature(info.files)
    messages = _load_messages(info.client, info.files, project=project,
                              session_id=info.session_id)
    after = _source_signature(info.files)
    if before != after:
        raise ValueError("source changed during read")
    prior = db.execute("SELECT client,count,digest,slice,tokens,source_signature FROM state WHERE session=?",
                       (info.session_id,)).fetchone()
    count, number, tokens = 0, 0, 0
    replace = False
    if prior:
        client, count, digest, number, tokens, _ = prior
        replace = (client != info.client or len(messages) < count
                   or _fingerprint(messages[:count]) != digest)
    if replace:
        count, number, tokens = 0, 0, 0
    if prior and not replace and len(messages) == count:
        if prior[5] != after:
            with db:
                db.execute("UPDATE state SET source_signature=? WHERE session=?",
                           (after, info.session_id))
        return 0
    with db:
        if replace:
            ids = db.execute("SELECT docid FROM docs WHERE session=?", (info.session_id,)).fetchall()
            db.executemany("DELETE FROM fts WHERE rowid=?", ids)
            db.execute("DELETE FROM docs WHERE session=?", (info.session_id,))
        for ordinal, message in enumerate(messages[count:], count):
            body = _cap(message.text)
            cost = estimate_tokens(body)
            if tokens and tokens + cost > SLICE_CAP:
                number += 1
                tokens = 0
            tokens += cost
            cursor = db.execute(
                "INSERT INTO docs(session,client,ord,slice,role,body) VALUES(?,?,?,?,?,?)",
                (info.session_id, info.client, ordinal, number, message.role, body))
            db.execute("INSERT INTO fts(rowid,body) VALUES(?,?)",
                       (cursor.lastrowid, _segmented(body)))
        db.execute("INSERT INTO state VALUES(?,?,?,?,?,?,?) ON CONFLICT(session) DO UPDATE SET "
                   "client=excluded.client,count=excluded.count,digest=excluded.digest,"
                   "slice=excluded.slice,tokens=excluded.tokens,"
                   "source_signature=excluded.source_signature",
                   (info.session_id, info.client, len(messages), _fingerprint(messages),
                    number, tokens, after))
    return len(messages) - count


def refresh(project: str) -> dict:
    started = time.perf_counter()
    try:
        db = _writer(project)
    except Exception as exc:
        log_event("session_slice_index", "refresh_error", project=project,
                  error_type=type(exc).__name__, error=short_error(exc))
        raise
    updated = 0
    failures = []
    try:
        sessions = _collect(project)
        for info in sessions.values():
            if (not info.available or info.client == "codex" and info.files
                    and excluded_from_auto_intake(info.files[0])):
                continue
            try:
                updated += update_session(db, project, info)
            except (OSError, ValueError, UnicodeDecodeError) as exc:
                failures.append({"session": info.session_id, "error": type(exc).__name__})
                log_event("session_slice_index", "session_update_failed",
                          project=project, session_id=info.session_id,
                          client=info.client, error_type=type(exc).__name__,
                          error=short_error(exc))
        eligible = {sid for sid, info in sessions.items()
                    if info.available and not (info.client == "codex" and info.files
                    and excluded_from_auto_intake(info.files[0]))}
        obsolete = [sid for (sid,) in db.execute("SELECT session FROM state") if sid not in eligible]
        with db:
            for sid in obsolete:
                ids = db.execute("SELECT docid FROM docs WHERE session=?", (sid,)).fetchall()
                db.executemany("DELETE FROM fts WHERE rowid=?", ids)
                db.execute("DELETE FROM docs WHERE session=?", (sid,))
                db.execute("DELETE FROM state WHERE session=?", (sid,))
    except BaseException as exc:
        log_event("session_slice_index", "refresh_error", project=project,
                  error_type=type(exc).__name__, error=short_error(exc),
                  updated_messages=updated, failed_count=len(failures),
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        raise
    finally:
        db.close()
    log_event("session_slice_index", "refresh_ok", project=project,
              updated_messages=updated, removed_sessions=len(obsolete),
              failed_count=len(failures),
              failed_session_ids=[row["session"] for row in failures[:20]],
              duration_ms=round((time.perf_counter() - started) * 1000, 1))
    return {"updated_messages": updated, "removed_sessions": len(obsolete),
            "failed_sessions": failures}


def _reader(project: str) -> sqlite3.Connection:
    path = index_path(project)
    if not path.is_file():
        raise FileNotFoundError("session index unavailable")
    uri = "file:" + quote(str(path), safe="/:") + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=2)


def search(project: str, query: str, limit: int = 5) -> list[dict]:
    started = time.perf_counter()
    if not 1 <= limit <= 10:
        log_event("session_slice_index", "search_error", project=project,
                  error_code="invalid_limit", limit=limit, error_type="ValueError")
        raise ValueError("invalid limit")
    terms = list(dict.fromkeys(
        term for term in jieba.cut_for_search(unicodedata.normalize("NFKC", query).casefold(), HMM=False)
        if len(term.strip()) >= 2 and (_CJK.search(term) or _ALNUM.search(term))
    ))
    if not terms:
        log_event("session_slice_index", "search_ok", project=project, limit=limit,
                  query_chars=len(query), terms_count=0, hits_count=0,
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        return []
    expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
    try:
        with closing(_reader(project)) as db:
            rows = db.execute("SELECT d.session,d.slice,d.ord,d.body,s.source_signature FROM fts f "
                              "JOIN docs d ON d.docid=f.rowid JOIN state s ON s.session=d.session WHERE fts MATCH ? "
                              "ORDER BY bm25(fts) LIMIT 200", (expression,)).fetchall()
    except (FileNotFoundError, sqlite3.Error) as exc:
        log_event("session_slice_index", "search_error", project=project,
                  error_code="session_index_unavailable", limit=limit,
                  query_chars=len(query), terms_count=len(terms),
                  error_type=type(exc).__name__, error=short_error(exc),
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        raise
    result = []
    seen = set()
    for session, number, ordinal, body, signature in rows:
        if not _current(signature):
            continue
        key = (session, number)
        if key not in seen:
            result.append({"session_id": session, "slice": number,
                           "matched_message": ordinal, "preview": body[:240]})
            seen.add(key)
        if len(result) == limit:
            break
    log_event("session_slice_index", "search_ok", project=project, limit=limit,
              query_chars=len(query), terms_count=len(terms), rows_scanned=len(rows),
              hits_count=len(result),
              duration_ms=round((time.perf_counter() - started) * 1000, 1))
    return result


def read_slice(project: str, session: str, number: int) -> dict:
    started = time.perf_counter()
    if number < 0:
        log_event("session_slice_index", "read_slice_error", project=project,
                  session_id=session, slice=number, error_code="invalid_slice",
                  error_type="ValueError")
        raise ValueError("invalid slice")
    try:
        with closing(_reader(project)) as db:
            row = db.execute("SELECT source_signature FROM state WHERE session=?", (session,)).fetchone()
            if row is None or not _current(row[0]):
                raise LookupError("source unavailable or changed")
            rows = db.execute("SELECT ord,role,body FROM docs WHERE session=? AND slice=? ORDER BY ord",
                              (session, number)).fetchall()
    except (FileNotFoundError, sqlite3.Error) as exc:
        log_event("session_slice_index", "read_slice_error", project=project,
                  session_id=session, slice=number,
                  error_code="session_index_unavailable", error_type=type(exc).__name__,
                  error=short_error(exc))
        raise
    except LookupError as exc:
        log_event("session_slice_index", "read_slice_error", project=project,
                  session_id=session, slice=number, error_code="source_unavailable",
                  error_type=type(exc).__name__, error=short_error(exc))
        raise
    if not rows:
        log_event("session_slice_index", "read_slice_error", project=project,
                  session_id=session, slice=number, error_code="slice_not_found",
                  error_type="LookupError")
        raise LookupError("slice not found")
    estimated = sum(estimate_tokens(body) for _, _, body in rows)
    log_event("session_slice_index", "read_slice_ok", project=project,
              session_id=session, slice=number, message_count=len(rows),
              estimated_tokens=estimated,
              duration_ms=round((time.perf_counter() - started) * 1000, 1))
    return {"session_id": session, "slice": number,
            "estimated_tokens": estimated,
            "messages": [{"ordinal": ordinal, "role": role, "body": body}
                         for ordinal, role, body in rows]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("project")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args()
    if args.interval <= 0:
        parser.error("interval must be positive")
    while True:
        print(json.dumps(refresh(args.project), ensure_ascii=False), flush=True)
        if not args.watch:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
