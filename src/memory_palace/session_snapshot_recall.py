"""Message-level recall over shared Rust deep-deshelled session snapshots.

The durable SQLite file is a derived archive of visible user/assistant message
text.  Search indexes only the first 4k estimated tokens of each message;
reads always come from the complete snapshot and are bounded per message and
per response.  The raw transcript is never used as an index or returned body.
"""

from __future__ import annotations

import hashlib
from contextlib import closing, contextmanager
import json
import subprocess
from datetime import datetime, timezone
import os
import re
import sqlite3
import time
import unicodedata
from pathlib import Path

import jieba

from .background import BACKGROUND_FLAGS
from .project_paths import project_paths_for_cwd
from .session_browser import Message
from .session_export import estimate_tokens
from .session_slice_index import _fingerprint, _segmented

INDEX_NAME = "session-snapshot-recall-fts-v2.sqlite3"
_INSTALLED_BACKEND = Path(__file__).resolve().parents[2] / "bin" / ("snapshot-backend.exe" if os.name == "nt" else "snapshot-backend")
MESSAGE_CAP = 4_000
READ_BUDGET = 8_000
_SNAPSHOT_WAIT_SECONDS = 2.0
_SNAPSHOT_POLL_SECONDS = 0.05
_RETRYABLE_REFRESH_STATES = ("partial_tail", "source_changed")
VIEW_MARKER = "\n[本次读取已截断；脱壳快照可按地址继续读取]"
_ALNUM = re.compile(r"[A-Za-z0-9_./:#-]{3,}")
_RUN = re.compile(r"(?<![a-z0-9_])(?:#[0-9]+|[a-z0-9_]+(?:[./-][a-z0-9_]+)*)(?![a-z0-9_])")
_SHORT_CODE = re.compile(r"(?=.*[a-z])(?=.*[0-9])[a-z0-9]{2,}")
_ROUND = re.compile(r"(?<![A-Za-z0-9_])R\d{1,2}(?![A-Za-z0-9_])", re.IGNORECASE)


class SnapshotRecallError(RuntimeError):
    """A deep-deshelled project snapshot could not be safely refreshed/read."""


class SnapshotNotReady(SnapshotRecallError):
    """A detected source write did not settle within the refresh window."""


def index_path(project: str) -> Path:
    return Path(project_paths_for_cwd(project).state_directory) / INDEX_NAME


def _object_terms(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    found = []
    for match in _RUN.finditer(normalized):
        value = match.group()
        if len(value) > 64:
            continue
        parts = re.split(r"[./_-]", value)
        candidates = [value] + [part for part in parts if _SHORT_CODE.fullmatch(part)]
        for candidate in candidates:
            if candidate.startswith("#") or "_" in candidate or _SHORT_CODE.fullmatch(candidate):
                found.append("obj" + candidate.encode("utf-8").hex())
    return list(dict.fromkeys(found))


def _terms(text: str) -> list[str]:
    return list(dict.fromkeys(
        term for term in jieba.cut_for_search(unicodedata.normalize("NFKC", text).casefold(), HMM=False)
        if len(term.strip()) >= 2 and (_CJK.search(term) or _ALNUM.search(term))
    ))


_CJK = re.compile(r"[\u3400-\u9fff]")


def _expression(text: str, include_objects: bool = True) -> str:
    terms = _terms(text)
    if include_objects:
        terms.extend(_object_terms(text))
    return " OR ".join('"' + term.replace('"', '""') + '"' for term in dict.fromkeys(terms))


def _connect_writer(project: str, path: Path | None = None) -> sqlite3.Connection:
    if not Path(project).is_dir():
        raise SnapshotRecallError("snapshot_project_offline")
    directory = Path(project_paths_for_cwd(project).state_directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = path if path is not None else index_path(project)
    created = not path.exists()
    db = sqlite3.connect(path, timeout=10, uri=True)
    if created:
        os.chmod(path, 0o600)
    deadline = time.monotonic() + 2
    while True:
        try:
            db.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                db.close()
                raise
            time.sleep(.02)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS state(
            session TEXT PRIMARY KEY, client TEXT NOT NULL, count INTEGER NOT NULL,
            digest TEXT NOT NULL, source_signature TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messages(
            docid INTEGER PRIMARY KEY, session TEXT NOT NULL, client TEXT NOT NULL,
            ordinal INTEGER NOT NULL, role TEXT NOT NULL, timestamp TEXT NOT NULL,
            body TEXT NOT NULL, digest TEXT NOT NULL, UNIQUE(session,ordinal));
        CREATE INDEX IF NOT EXISTS messages_address ON messages(session,ordinal,digest);
        CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(body, tokenize='unicode61');
        CREATE TABLE IF NOT EXISTS cache_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    """)
    return db


def _message_digest(role: str, timestamp: str, body: str) -> str:
    digest = hashlib.sha256()
    for value in (role, timestamp, body):
        digest.update(value.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _cap_view(text: str, cap: int = MESSAGE_CAP) -> str:
    if estimate_tokens(text) <= cap:
        return text
    allowance = cap - estimate_tokens(VIEW_MARKER) - 1
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= allowance:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + VIEW_MARKER


def shared_path() -> Path:
    return Path.home() / ".memory-palace-runtime/data/reader/snapshot-v1.sqlite"


def _backend_path() -> Path | None:
    override = os.environ.get("MEMORY_SNAPSHOT_BACKEND")
    if override:
        return Path(override)
    return _INSTALLED_BACKEND if _INSTALLED_BACKEND.is_file() else None


def _read_refresh_ticket(project: str, binary: Path, timeout: float) -> dict:
    result = subprocess.run([str(binary), "refresh", str(Path.home()), project],
                            creationflags=BACKGROUND_FLAGS,
                            capture_output=True, encoding="utf-8", timeout=timeout, check=False)
    try:
        ticket = json.loads(result.stdout) if result.returncode == 0 else None
    except ValueError as exc:
        raise SnapshotRecallError("snapshot_refresh_failed") from exc
    if (not isinstance(ticket, dict) or ticket.get("schema") != 1
            or ticket.get("project") != project
            or not isinstance(ticket.get("database"), str)
            or Path(ticket["database"]) != shared_path()
            or type(ticket.get("epoch")) is not int
            or ticket.get("status") not in ("ready", "deferred")):
        raise SnapshotRecallError("snapshot_refresh_failed")
    return ticket


def _pending_manifests(project: str, ticket: dict, failures: list[dict]) -> list[tuple]:
    """Copy the failed source manifests, then release the read view before polling."""
    uri = shared_path().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.execute("BEGIN")
        epoch = db.execute("SELECT n FROM epoch").fetchone()[0]
        if epoch < ticket["epoch"]:
            raise SnapshotRecallError("snapshot_ticket_not_committed")
        sources = []
        for failure in failures:
            row = db.execute(
                "SELECT manifest,state FROM snapshot_status WHERE path=? AND id=? AND client=?",
                (project, failure["id"], failure["client"]),
            ).fetchone()
            if row is None or row[1] != failure["state"]:
                # Another writer moved this session on. Ask for a current receipt.
                return []
            try:
                manifest = json.loads(row[0])
                if not isinstance(manifest, list) or not manifest:
                    raise ValueError("empty manifest")
                for entry in manifest:
                    path, *metadata = entry
                    if (not isinstance(path, str) or not Path(path).is_absolute()
                            or len(metadata) != 7 or any(type(value) is not int for value in metadata)):
                        raise ValueError("invalid source metadata")
                    sources.append((path, *metadata))
            except (TypeError, ValueError) as exc:
                raise SnapshotRecallError("snapshot_refresh_failed") from exc
        return sources


def _pending_sources_changed(sources: list[tuple]) -> bool:
    for path, dev, ino, mtime, mtime_ns, ctime, ctime_ns, size in sources:
        try:
            st = Path(path).stat()
        except FileNotFoundError:
            return True
        except OSError as exc:
            raise SnapshotRecallError("snapshot_source_unreadable") from exc
        if os.name == "nt":
            birth = getattr(st, "st_birthtime_ns", st.st_ctime_ns)
            if (st.st_mtime_ns, birth, st.st_size) != (mtime * 10**9 + mtime_ns, ctime * 10**9 + ctime_ns, size):
                return True
            continue
        if (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size) != (
            dev, ino, mtime * 10**9 + mtime_ns, ctime * 10**9 + ctime_ns, size
        ):
            return True
    return not sources


def _request_refresh(project: str, binary: Path) -> dict:
    try:
        ticket = _read_refresh_ticket(project, binary, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SnapshotRecallError("snapshot_backend_unavailable") from exc
    deadline = time.monotonic() + _SNAPSHOT_WAIT_SECONDS
    while ticket["status"] == "deferred":
        failures = ticket.get("failures")
        if (not isinstance(failures, list) or not failures
                or any(not isinstance(row, dict) or row.get("state") not in _RETRYABLE_REFRESH_STATES
                       or not isinstance(row.get("id"), str) or not isinstance(row.get("client"), str)
                       for row in failures)):
            raise SnapshotRecallError("snapshot_refresh_failed")
        sources = _pending_manifests(project, ticket, failures)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SnapshotNotReady("snapshot_not_ready")
            if _pending_sources_changed(sources):
                break
            time.sleep(min(_SNAPSHOT_POLL_SECONDS, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SnapshotNotReady("snapshot_not_ready")
        try:
            ticket = _read_refresh_ticket(project, binary, timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise SnapshotNotReady("snapshot_not_ready") from exc
        except OSError as exc:
            raise SnapshotRecallError("snapshot_backend_unavailable") from exc
    return ticket


def _timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def _sync_projection(db: sqlite3.Connection, project: str) -> int:
    """The local file is a disposable lexical index, never a source parser."""
    updated = 0
    present = set()
    sessions = db.execute(
        "SELECT b.id,b.client,b.revision,b.rules,b.count,b.manifest FROM archive.bodies b "
        "JOIN archive.snapshot_status s USING(path,id,client) "
        "WHERE b.path=? AND s.state IN ('ready','missing') "
        "ORDER BY b.id,(s.state='ready') DESC,(b.client='codex') DESC",
        (project,),
    ).fetchall()
    for session, client, revision, rules, count, manifest in sessions:
        if session in present:
            continue  # A live transcript wins; for a client collision Codex has priority.
        present.add(session)
        signature = json.dumps(["shared-rust-v1", client, revision, rules, manifest])
        prior = db.execute("SELECT source_signature FROM state WHERE session=?",
                           (session,)).fetchone()
        if prior and prior[0] == signature:
            continue
        messages = [Message(stamp if stamp is not None else _timestamp(seconds),
                            "user" if user else "assistant", body)
                    for body, user, seconds, stamp in db.execute(
                        "SELECT body,user,time,stamp FROM archive.messages "
                        "WHERE path=? AND id=? AND client=? ORDER BY ord", (project, session, client))]
        if len(messages) != count:
            raise SnapshotRecallError("snapshot_incomplete_body")
        old = db.execute("SELECT docid FROM messages WHERE session=?", (session,)).fetchall()
        db.executemany("DELETE FROM fts WHERE rowid=?", old)
        db.execute("DELETE FROM messages WHERE session=?", (session,))
        for ordinal, message in enumerate(messages):
            view = _cap_view(message.text)
            row = db.execute(
                "INSERT INTO messages(session,client,ordinal,role,timestamp,body,digest) "
                "VALUES(?,?,?,?,?,?,?)",
                (session, client, ordinal, message.role, message.timestamp, view,
                 _message_digest(message.role, message.timestamp, message.text)),
            )
            indexed = _segmented(view) + " " + " ".join(_object_terms(view))
            db.execute("INSERT INTO fts(rowid,body) VALUES(?,?)", (row.lastrowid, indexed))
        db.execute("INSERT OR REPLACE INTO state VALUES(?,?,?,?,?)",
                   (session, client, count, _fingerprint(messages), signature))
        updated += count
    for (session,) in db.execute("SELECT session FROM state").fetchall():
        if session not in present:
            old = db.execute("SELECT docid FROM messages WHERE session=?", (session,)).fetchall()
            db.executemany("DELETE FROM fts WHERE rowid=?", old)
            db.execute("DELETE FROM messages WHERE session=?", (session,))
            db.execute("DELETE FROM state WHERE session=?", (session,))
    db.execute("INSERT OR REPLACE INTO cache_meta VALUES('project',?)", (project,))
    return updated


@contextmanager
def _snapshot_reader(project: str):
    binary = _backend_path()
    if binary is None:
        # New MCP processes can start before the paired App is released.
        from ._snapshot_recall_pre_cutover import reader

        with reader(project) as view:
            yield view
        return
    ticket = _request_refresh(project, binary)
    db = _connect_writer(project)
    try:
        uri = shared_path().as_uri() + "?mode=ro"
        db.execute("ATTACH DATABASE ? AS archive", (uri,))
        # Pin the committed shared view for index synchronization AND body reads.
        # Concurrent Rust commits become visible on the next request.
        db.execute("BEGIN")
        db.execute("UPDATE cache_meta SET value=value WHERE 0")
        epoch = db.execute("SELECT n FROM archive.epoch").fetchone()[0]
        if epoch < ticket["epoch"]:
            raise SnapshotRecallError("snapshot_ticket_not_committed")
        pending = db.execute(
            "SELECT DISTINCT state FROM archive.snapshot_status WHERE path=? "
            "AND state NOT IN ('ready','missing','project_offline','permission_denied','excluded')",
            (project,),
        ).fetchall()
        if pending:
            # A competing refresh can become visible after our ready receipt.
            # Never serve the now-incomplete project or hold the writer to wait.
            if all(state in _RETRYABLE_REFRESH_STATES for (state,) in pending):
                raise SnapshotNotReady("snapshot_not_ready")
            raise SnapshotRecallError("snapshot_refresh_failed")
        updated = _sync_projection(db, project)
        yield db, {"updated_messages": updated, "epoch": epoch,
                   "status": ticket["status"], "updated_sessions": ticket["updated_sessions"]}
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def refresh(project: str) -> dict:
    """Request Rust maintenance and synchronize a disposable search projection."""
    with _snapshot_reader(project) as (_, report):
        return report


def _ranked(db: sqlite3.Connection, query: str, limit: int) -> list[dict]:
    match = _expression(query)
    if not match:
        return []
    rows = db.execute(
        "SELECT m.session,m.ordinal,m.role,m.timestamp,m.digest,bm25(fts) "
        "FROM fts JOIN messages m ON m.docid=fts.rowid WHERE fts MATCH ? "
        "ORDER BY bm25(fts),m.docid LIMIT ?", (match, limit),
    ).fetchall()
    return [{"session": row[0], "ordinal": row[1], "role": row[2], "timestamp": row[3],
             "digest": row[4], "ref": f"{row[0]}:{row[1]}:{row[4]}", "score": row[5]}
            for row in rows]


def _object_hits(db: sqlite3.Connection, item: str, query: str) -> list[dict]:
    encoded = _object_terms(item)
    if not encoded:
        return []
    rows = db.execute(
        "SELECT m.session,m.ordinal,m.role,m.timestamp,m.digest,m.body "
        "FROM fts JOIN messages m ON m.docid=fts.rowid WHERE fts MATCH ?",
        ('"' + encoded[0].replace('"', '""') + '"',),
    ).fetchall()
    terms = set(_terms(query))
    hits = []
    for session, ordinal, role, timestamp, digest, body in rows:
        segmented = _segmented(_cap_view(body))
        overlap = sum(term in segmented for term in terms)
        hits.append({"session": session, "ordinal": ordinal, "role": role,
                     "timestamp": timestamp, "digest": digest,
                     "ref": f"{session}:{ordinal}:{digest}", "overlap": overlap})
    hits.sort(key=lambda row: (-row["overlap"], row["session"], -row["ordinal"]))
    return hits


def _explicit_objects(query: str) -> list[str]:
    rounds = list(dict.fromkeys(match.group().upper() for match in _ROUND.finditer(query)))
    if rounds:
        return rounds[:3]
    return [bytes.fromhex(term[3:]).decode("utf-8")
            for term in _object_terms(query)[:3]]


def _candidate_plan(db: sqlite3.Connection, query: str) -> list[dict]:
    global_hits = _ranked(db, query, 500)
    objects = _explicit_objects(query)
    groups = [_object_hits(db, item, query) for item in objects]
    selected = []
    seen = set()
    for depth in range(8):
        for group in groups:
            if depth < len(group) and group[depth]["ref"] not in seen:
                selected.append(group[depth])
                seen.add(group[depth]["ref"])
    for hit in global_hits[:20]:
        if hit["ref"] not in seen:
            selected.append(hit)
            seen.add(hit["ref"])
    return selected


def _grouped_candidate_plan(db: sqlite3.Connection, groups: list[str]) -> list[dict]:
    """Merge four same-direction query variants without letting one dominate."""
    ranked_groups = [_candidate_plan(db, group) for group in groups]
    selected, seen = [], set()
    for depth in range(max((len(items) for items in ranked_groups), default=0)):
        for items in ranked_groups:
            if depth < len(items) and items[depth]["ref"] not in seen:
                selected.append(items[depth])
                seen.add(items[depth]["ref"])
    return selected


def _read_row(db: sqlite3.Connection, hit: dict, offset: int = 0) -> dict:
    if any(row[1] == "archive" for row in db.execute("PRAGMA database_list")):
        row = db.execute(
            "SELECT m.role,m.timestamp,a.body,m.digest FROM messages m "
            "JOIN archive.messages a ON a.id=m.session AND a.client=m.client AND a.ord=m.ordinal "
            "AND a.path=(SELECT value FROM cache_meta WHERE key='project') "
            "WHERE m.session=? AND m.ordinal=?", (hit["session"], hit["ordinal"]),
        ).fetchone()
    else:
        row = db.execute("SELECT role,timestamp,body,digest FROM messages WHERE session=? AND ordinal=?",
                         (hit["session"], hit["ordinal"])).fetchone()
    if row is None or row[3] != hit["digest"]:
        raise SnapshotRecallError("snapshot_address_stale")
    role, timestamp, body, digest = row
    if offset < 0 or offset > len(body):
        raise ValueError("invalid_offset")
    remainder = body[offset:]
    if estimate_tokens(remainder) <= MESSAGE_CAP:
        viewed, next_offset = remainder, None
    else:
        viewed = _cap_view(remainder)
        next_offset = offset + len(viewed) - len(VIEW_MARKER)
    address = f"{hit['session']}:{hit['ordinal']}:{digest}"
    return {"address": address, "session_id": hit["session"],
            "ordinal": hit["ordinal"], "role": role, "timestamp": timestamp,
            "body": viewed, "estimated_tokens": estimate_tokens(viewed),
            "offset": offset, "next_offset": next_offset,
            "truncated": next_offset is not None}


def recall(project: str, query: str, *, groups: list[str] | None = None,
           result_limit: int = 10) -> dict:
    """Search original query plus object terms, then read selected hits under 8k."""
    if (not isinstance(query, str) or not query.strip()
            or type(result_limit) is not int or result_limit <= 0):
        raise ValueError("invalid_query")
    queries = groups or [query]
    if not queries or any(not isinstance(item, str) or not item.strip() for item in queries):
        raise ValueError("invalid_query")
    with _snapshot_reader(project) as (db, _):
        snapshot_digest = hashlib.sha256()
        for session, digest in db.execute("SELECT session,digest FROM state ORDER BY session"):
            snapshot_digest.update(session.encode())
            snapshot_digest.update(digest.encode())
        snapshot_id = snapshot_digest.hexdigest()
        candidates = (_grouped_candidate_plan(db, queries) if groups
                      else _candidate_plan(db, query))
        expressions = list(dict.fromkeys(_expression(item) for item in queries))
        expressions = [expression for expression in expressions if expression]
        if expressions:
            predicates = " OR ".join("rowid IN (SELECT rowid FROM fts WHERE fts MATCH ?)"
                                     for _ in expressions)
            total_matches = db.execute(
                f"SELECT COUNT(*) FROM messages WHERE {predicates}", expressions
            ).fetchone()[0]
        else:
            total_matches = 0
        messages = []
        spent = 0
        for hit in candidates:
            if len(messages) >= result_limit:
                break
            row = _read_row(db, hit)
            header = f"[{row['address']}] time={row['timestamp']} role={row['role']}\n"
            charge = estimate_tokens(header + row["body"] + "\n\n")
            if spent + charge > READ_BUDGET:
                continue
            messages.append(row)
            spent += charge
        return {"query": query, "snapshot_id": snapshot_id,
                "returned_count": len(messages), "candidate_count": len(candidates),
                "total_matches": total_matches,
                "estimated_tokens": spent, "has_more": len(messages) < total_matches,
                "messages": messages}


def read_message(project: str, address: str, offset: int) -> dict:
    """Read the next bounded page using a session/ordinal/content-digest address."""
    try:
        session, ordinal, digest = address.rsplit(":", 2)
        hit = {"session": session, "ordinal": int(ordinal), "digest": digest}
    except (ValueError, AttributeError):
        raise ValueError("invalid_address") from None
    if not session or len(digest) != 64:
        raise ValueError("invalid_address")
    with _snapshot_reader(project) as (db, _):
        return _read_row(db, hit, offset)
