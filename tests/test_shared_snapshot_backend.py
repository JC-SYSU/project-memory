"""Real Rust subprocesses and SQLite transactions against an isolated HOME."""
import concurrent.futures
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from memory_palace import session_snapshot_recall as recall

ROOT = Path(__file__).resolve().parents[1]
BINARY = ROOT / 'native/transcript/target/release/snapshot-backend'
SID = '00000000-0000-0000-0000-000000000001'


class SharedSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.project = self.home / "projects/甲 & B's"
        self.project.mkdir(parents=True)
        self.source = self.home / '.claude/projects/test' / (SID + '.jsonl')
        self.source.parent.mkdir(parents=True)
        self.env = patch.dict(os.environ, {'HOME': str(self.home),
                                         'MEMORY_SNAPSHOT_BACKEND': str(BINARY)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.source.write_text(self.line('共同快照 baseline'))

    def line(self, text):
        return json.dumps(dict(type='user', origin=dict(kind='human'), cwd=str(self.project),
                              timestamp='2026-12-12T00:00:00Z', message=dict(content=text))) + '\n'

    def request(self, ok=True, project=None):
        target = str(project if project is not None else self.project)
        result = subprocess.run([str(BINARY), 'refresh', str(self.home), target],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        return json.loads(result.stdout if ok else result.stderr)

    def state(self):
        with sqlite3.connect(recall.shared_path()) as db:
            return db.execute('SELECT revision,count FROM bodies WHERE id=?', (SID,)).fetchone(), \
                db.execute('SELECT body FROM messages WHERE id=? ORDER BY ord', (SID,)).fetchall()

    def test_append_rewrite_and_stable_addresses(self):
        first = recall.recall(str(self.project), 'baseline')
        address = first['messages'][0]['address']
        old = self.state()
        self.assertEqual(self.request()['updated_sessions'], 0)
        with self.source.open('a') as f:
            f.write(self.line('新增 snapshotappend'))
        self.assertEqual(recall.recall(str(self.project), 'snapshotappend')['returned_count'], 1)
        self.assertGreater(self.state()[0][0], old[0][0])
        self.assertEqual(recall.read_message(str(self.project), address, 0)['body'], '共同快照 baseline')
        replacement = self.source.with_suffix('.new')
        replacement.write_text(self.line('原子替换 snapshotrewrite'))
        replacement.replace(self.source)
        self.assertEqual(recall.recall(str(self.project), 'baseline')['returned_count'], 0)
        self.assertEqual(recall.recall(str(self.project), 'snapshotrewrite')['returned_count'], 1)
        with self.assertRaisesRegex(recall.SnapshotRecallError, 'address_stale'):
            recall.read_message(str(self.project), address, 0)

    def test_snapshot_backend_standalone_without_extraction_database(self):
        # SnapshotBackend must depend only on session transcripts and its own
        # shared cache database, never on a project's legacy extraction DB.
        self.assertFalse((self.project / '.memory-palace').exists())
        ticket = self.request()
        self.assertEqual(ticket['status'], 'ready')
        self.assertEqual(ticket['updated_sessions'], 1)
        self.assertFalse((self.project / '.memory-palace').exists())
        result = recall.recall(str(self.project), 'baseline')
        self.assertEqual(result['returned_count'], 1)
        self.assertEqual(result['messages'][0]['body'], '共同快照 baseline')

    def test_partial_and_malformed_sources_preserve_committed_revision(self):
        self.request()
        before = self.state()
        with self.source.open('a') as f:
            f.write(self.line('半写 snapshotpartial')[:-1])
        ticket = self.request()
        self.assertEqual(ticket['status'], 'deferred')
        self.assertEqual(ticket['failures'][0]['state'], 'partial_tail')
        self.assertEqual(self.state(), before)
        with self.assertRaisesRegex(recall.SnapshotNotReady, 'not_ready'):
            recall.recall(str(self.project), 'snapshotpartial')
        with self.source.open('a') as f:
            f.write('\n')
        self.assertEqual(recall.recall(str(self.project), 'snapshotpartial')['returned_count'], 1)
        before = self.state()
        with self.source.open('a') as f:
            f.write('{broken}\n')
        self.assertEqual(self.request()['failures'][0]['state'], 'parse_failed')
        self.assertEqual(self.state(), before)
        self.source.write_text(self.line('修复 snapshotrepaired'))
        self.assertEqual(recall.recall(str(self.project), 'snapshotrepaired')['returned_count'], 1)

    def test_upgrades_reader_database_without_deleting_retained_snapshot(self):
        path = recall.shared_path()
        path.parent.mkdir(parents=True)
        signature = json.dumps([[str(self.source), 0, 0, 0, 0, 0, 0, 0]])
        self.source.unlink()
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE epoch(n INTEGER NOT NULL);
                INSERT INTO epoch VALUES(9);
                CREATE TABLE bodies(path TEXT,id TEXT,client TEXT,manifest TEXT,rules INTEGER,
                    title TEXT,time REAL,count INTEGER,revision INTEGER,palace_title TEXT,
                    PRIMARY KEY(path,id,client));
                CREATE TABLE messages(path TEXT,id TEXT,client TEXT,ord INTEGER,body TEXT,user INTEGER,
                    time REAL,PRIMARY KEY(path,id,client,ord)) WITHOUT ROWID;
            """)
            db.execute("INSERT INTO bodies VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (str(self.project), SID, 'claude-code', signature, 2, 'Title', 0, 1, 9, 'Kept title'))
            db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                       (str(self.project), SID, 'claude-code', 0, 'legacy archivalmessage', 1, 0))
        ticket = self.request()
        self.assertEqual((ticket['epoch'], ticket['sessions'][0]['revision']), (10, 9))
        self.assertEqual(ticket['sessions'][0]['state'], 'missing')
        self.assertEqual(recall.recall(str(self.project), 'archivalmessage')['returned_count'], 1)
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute('SELECT palace_title FROM bodies').fetchone()[0], 'Kept title')

    def test_first_build_failure_then_source_removal_recovers(self):
        self.source.write_text(self.line('first') + '{broken}\n')
        self.assertEqual(self.request()['status'], 'deferred')
        self.source.unlink()
        self.assertEqual(self.request()['status'], 'ready')

    def test_source_deletion_and_project_offline_keep_snapshot(self):
        self.request()
        before = self.state()
        self.source.unlink()
        self.assertEqual(self.request()['sessions'][0]['state'], 'missing')
        self.assertEqual(self.state(), before)
        self.assertEqual(recall.recall(str(self.project), 'baseline')['returned_count'], 1)
        parked = self.project.with_name('offline')
        self.project.rename(parked)
        self.assertEqual(self.request()['sessions'][0]['state'], 'project_offline')
        self.assertEqual(self.state(), before)
        with self.assertRaisesRegex(recall.SnapshotRecallError, 'project_offline'):
            recall.recall(str(self.project), 'baseline')
        self.assertFalse(self.project.exists())
        parked.rename(self.project)
        self.source.write_text(self.line('恢复 snapshotbackonline'))
        self.assertEqual(recall.recall(str(self.project), 'snapshotbackonline')['returned_count'], 1)

    def test_permission_failure_is_distinct_and_recovers(self):
        self.request()
        before = self.state()
        self.source.chmod(0)
        try:
            ticket = self.request()
            self.assertEqual(ticket['sessions'][0]['state'], 'permission_denied')
            self.assertEqual(self.state(), before)
        finally:
            self.source.chmod(0o600)
        self.assertEqual(self.request()['sessions'][0]['state'], 'ready')

    def test_commit_failure_never_returns_ready_ticket(self):
        self.request()
        before = self.state()
        with sqlite3.connect(recall.shared_path()) as db:
            epoch = db.execute('SELECT n FROM epoch').fetchone()
            db.execute("CREATE TRIGGER fail_epoch BEFORE UPDATE ON epoch BEGIN SELECT RAISE(ABORT,'fixture commit failed'); END")
        with self.source.open('a') as f:
            f.write(self.line('commit recovery'))
        self.assertEqual(self.request(ok=False)['status'], 'failed')
        self.assertEqual(self.state(), before)
        with sqlite3.connect(recall.shared_path()) as db:
            self.assertEqual(db.execute('SELECT n FROM epoch').fetchone(), epoch)
            db.execute('DROP TRIGGER fail_epoch')
        self.assertEqual(self.request()['status'], 'ready')
        self.assertEqual(self.state()[0][1], 2)

    def test_simultaneous_requests_reuse_one_revision_and_restart(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            tickets = list(pool.map(lambda _: self.request(), range(6)))
        self.assertEqual(sum(t['updated_sessions'] for t in tickets), 1)
        self.assertEqual(len({t['sessions'][0]['revision'] for t in tickets}), 1)
        self.assertEqual(len({t['epoch'] for t in tickets}), 6)
        with sqlite3.connect(recall.shared_path()) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
        self.assertEqual(self.request()['updated_sessions'], 0)

    def test_parallel_first_recalls_share_wal_and_projection(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: recall.recall(str(self.project), 'baseline'), range(6)))
        self.assertTrue(all(r['returned_count'] == 1 for r in results))
        self.assertEqual(len({r['snapshot_id'] for r in results}), 1)
        with sqlite3.connect(recall.index_path(str(self.project))) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone()[0], 1)

    def test_search_and_read_pin_same_committed_shared_view(self):
        with recall._snapshot_reader(str(self.project)) as (db, _):
            hit = recall._candidate_plan(db, 'baseline')[0]
            self.source.write_text(self.line('new snapshotconcurrent'))
            self.assertEqual(self.request()['status'], 'ready')
            self.assertEqual(recall._read_row(db, hit)['body'], '共同快照 baseline')
        self.assertEqual(recall.recall(str(self.project), 'snapshotconcurrent')['returned_count'], 1)

    def test_complete_body_is_in_shared_store_and_index_is_bounded(self):
        body = 'snapshotlong ' + '长内容' * 7000 + ' 最后结论'
        self.source.write_text(self.line(body))
        result = recall.recall(str(self.project), 'snapshotlong')
        message = result['messages'][0]
        self.assertTrue(message['truncated'])
        self.assertLessEqual(message['estimated_tokens'], 4000)
        self.assertEqual(self.state()[1][0][0], body)
        with sqlite3.connect(recall.index_path(str(self.project))) as db:
            self.assertLess(len(db.execute('SELECT body FROM messages').fetchone()[0]), len(body))
        offset = message['next_offset']
        restored = message['body'][:-len(recall.VIEW_MARKER)]
        while offset is not None:
            page = recall.read_message(str(self.project), message['address'], offset)
            offset = page['next_offset']
            restored += page['body'][:-len(recall.VIEW_MARKER)] if offset is not None else page['body']
        self.assertEqual(restored, body)

    def test_previous_backend_is_used_only_before_paired_install(self):
        from memory_palace.session_browser import _cc_project_dir

        previous_source = Path(_cc_project_dir(str(self.project))) / self.source.name
        previous_source.parent.mkdir()
        self.source.rename(previous_source)
        with patch.dict(os.environ, {'MEMORY_SNAPSHOT_BACKEND': ''}), \
                patch.object(recall, '_INSTALLED_BACKEND', self.home / 'not-installed'):
            self.assertEqual(recall.recall(str(self.project), 'baseline')['returned_count'], 1)
            self.assertFalse(recall.shared_path().exists())
            self.assertFalse(recall.index_path(str(self.project)).exists())
        self.assertEqual(recall.recall(str(self.project), 'baseline')['returned_count'], 1)
        self.assertTrue(recall.shared_path().exists())
        self.assertTrue(recall.index_path(str(self.project)).exists())
        with patch.dict(os.environ, {'MEMORY_SNAPSHOT_BACKEND': str(self.home / 'missing-helper')}):
            with self.assertRaisesRegex(recall.SnapshotRecallError, 'backend_unavailable'):
                recall.recall(str(self.project), 'baseline')

    def test_source_owner_changed_keeps_only_old_project_revision(self):
        self.request()
        other = self.project.with_name('new-owner')
        other.mkdir()
        self.source.write_text(self.line('newoverlap').replace(json.dumps(str(self.project)), json.dumps(str(other))))
        self.assertEqual(self.request()['sessions'][0]['error'], 'source_identity_changed')
        self.assertEqual(recall.recall(str(self.project), 'baseline')['returned_count'], 1)
        self.assertEqual(recall.recall(str(self.project), 'newoverlap')['returned_count'], 0)
        self.assertEqual(recall.recall(str(other), 'newoverlap')['returned_count'], 1)

    def test_codex_fork_registry_edits_and_timestamp_preserve_recall_semantics(self):
        codex_id = '01234567-0000-0000-0000-000000000001'
        source = self.home / '.codex/sessions/codex.jsonl'
        source.parent.mkdir(parents=True)
        timestamp = '2026-12-12T00:00:00.0123000+00:00'
        def write(*events):
            source.write_text(''.join(json.dumps(row) + '\n' for row in events))
        meta = dict(type='session_meta', payload=dict(id=codex_id, cwd=str(self.project), source='cli'))
        kept = dict(type='event_msg', ordinal=1, timestamp=timestamp,
                    payload=dict(type='user_message', message='originalcodex'))
        tail = dict(type='event_msg', ordinal=8, timestamp=timestamp,
                    payload=dict(type='user_message', message='forktailmessage'))
        hidden = dict(type='event_msg', ordinal=9, timestamp=timestamp, active=False,
                    payload=dict(type='user_message', message='supersededhidden'))
        write(meta, kept, tail, hidden)
        baseline = recall.recall(str(self.project), 'originalcodex')['messages'][0]
        self.assertEqual(baseline['timestamp'], timestamp)
        self.assertEqual(recall.recall(str(self.project), 'forktailmessage')['returned_count'], 1)
        self.assertEqual(recall.recall(str(self.project), 'supersededhidden')['returned_count'], 0)
        forks = self.project / '.memory-palace/forks'
        forks.mkdir()
        edge = forks / (codex_id + '.json')
        edge.write_text(json.dumps(dict(children=[dict(fork_ordinal=8, forked_at='2026-12-12T00:01:00Z')])))
        self.assertEqual(recall.recall(str(self.project), 'forktailmessage')['returned_count'], 0)
        self.assertEqual(recall.read_message(str(self.project), baseline['address'], 0)['body'], 'originalcodex')
        write(meta, kept, tail, hidden, dict(type='event_msg', ordinal=10,
              timestamp='2026-12-12T00:02:00Z', payload=dict(type='task_started')))
        self.assertEqual(recall.recall(str(self.project), 'forktailmessage')['returned_count'], 1)

    def test_exact_project_scope_and_excluded_codex_sessions(self):
        source = self.home / '.codex/sessions/codex.jsonl'
        source.parent.mkdir(parents=True)
        def codex(kind):
            return ''.join(json.dumps(r) + '\n' for r in [
                dict(type='session_meta', payload=dict(id='00000000-0000-0000-0000-000000000002',
                     cwd=str(self.project), source=kind)),
                dict(type='event_msg', timestamp='2026-12-12T00:00:00Z',
                     payload=dict(type='user_message', message='codexscope'))])
        source.write_text(codex('cli'))
        self.assertEqual(recall.recall(str(self.project), 'codexscope')['returned_count'], 1)
        source.write_text(codex('exec'))
        self.assertEqual(recall.recall(str(self.project), 'codexscope')['returned_count'], 0)
        other = self.project.with_name('other')
        other.mkdir()
        self.assertEqual(recall.recall(str(other), 'baseline')['returned_count'], 0)


    def _codex_state(self, session, cwd):
        path = self.home / '.codex/state_5.sqlite'
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT NOT NULL, project_id TEXT);
                CREATE TABLE project_roots(
                    project_id TEXT NOT NULL, position INTEGER NOT NULL, path TEXT NOT NULL);
            """)
            db.execute('INSERT INTO threads VALUES(?,?,NULL)', (session, cwd))

    def test_codex_session_migrated_to_new_project_recalls_old_and_new_memory(self):
        old = self.home / 'projects/old'
        new = self.home / 'projects/new'
        old.mkdir(parents=True)
        new.mkdir()
        rollout = self.home / '.codex/sessions/2026/12/29' / (
            f'rollout-2026-12-29T00-00-00-{SID}.jsonl')
        rollout.parent.mkdir(parents=True)

        def message(ordinal, text):
            return json.dumps(dict(
                timestamp=f'2026-12-29T00:00:{ordinal:02d}Z', ordinal=ordinal,
                type='event_msg',
                payload=dict(type='item_completed', item=dict(
                    type='UserMessage', content=[dict(type='text', text=text)])),
            ), ensure_ascii=False) + '\n'

        rollout.write_text(json.dumps(dict(
            timestamp='2026-12-29T00:00:00Z', ordinal=0, type='session_meta',
            payload=dict(cwd=str(old), id=SID)), ensure_ascii=False) + '\n'
            + message(1, '迁移前记忆 ALPHAOLD'))
        self._codex_state(SID, str(new))
        self.request(project=old)
        self.assertEqual(recall.recall(str(old), 'ALPHAOLD')['returned_count'], 1)

        with rollout.open('a') as handle:
            handle.write(message(2, '迁移后新增 BETAONLY'))
        found = recall.recall(str(new), 'ALPHAOLD')
        self.assertEqual(found['returned_count'], 1)
        self.assertEqual(recall.recall(str(new), 'BETAONLY')['returned_count'], 1)
        address = found['messages'][0]['address']
        self.assertEqual(recall.read_message(str(new), address, 0)['body'], '迁移前记忆 ALPHAOLD')


if __name__ == '__main__':
    unittest.main()
