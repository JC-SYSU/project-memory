#!/usr/bin/env python3
"""Exercise the production MCP and native reader on a real session copy."""
import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from memory_palace.session_browser import _collect, _load_messages

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'native/transcript/target/release/snapshot-backend'


def distribution(values):
    values = sorted(values)
    return {name: round(values[max(0, math.ceil(len(values) * q) - 1)], 2)
            for name, q in [('p50', .5), ('p95', .95), ('p99', .99), ('max', 1)]}


async def run(args):
    candidates = [s for s in _collect(args.project).values() if s.available
                  and s.client == 'claude-code' and len(s.files) == 1]
    source = max(candidates, key=lambda s: Path(s.files[0]).stat().st_size)
    original = Path(source.files[0])
    before = original.stat()
    raw = original.read_bytes()
    after = original.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        raise RuntimeError('source changed while copying')
    reference = _load_messages(source.client, source.files, project=args.project,
                               session_id=source.session_id)
    with tempfile.TemporaryDirectory(prefix='shared-snapshot-real-') as temporary:
        home = Path(temporary).resolve()
        project = home / 'project-copy'
        project.mkdir()
        copied = home / '.claude/projects/copy' / (source.session_id + '.jsonl')
        copied.parent.mkdir(parents=True)
        records = [json.loads(line) for line in raw.splitlines() if line.strip()]
        for record in records:
            if record.get('cwd') == args.project:
                record['cwd'] = str(project)
        copied.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in records))
        env = dict(os.environ, HOME=str(home), PYTHONPATH=str(ROOT / 'src'),
                   MEMORY_SNAPSHOT_BACKEND=str(args.backend))

        def native(mode='read', sid=source.session_id):
            process = subprocess.run([args.oracle, mode, str(home), str(project), sid],
                                     capture_output=True, text=True, env=env, check=True, timeout=60)
            return json.loads(process.stdout)

        started = time.perf_counter()
        first = native()
        cold_native = (time.perf_counter() - started) * 1000
        assert first['status'] == 'ready', first
        actual = [(r['body'], 'user' if r['user'] else 'assistant') for r in first['messages']]
        expected = [(r.text, r.role) for r in reference]
        assert actual == expected, (len(actual), len(expected))
        assert native('poll') is False
        params = StdioServerParameters(command=sys.executable,
                                      args=['-m', 'memory_palace.recall_mcp_server'],
                                      cwd=str(project), env=env)
        timings, both, unchanged, new_session, new_both = [], [], [], [], []
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert len([t for t in tools.tools if t.name == 'memory_recall']) == 1

                async def query(marker):
                    reply = await client.call_tool('memory_recall', {'query_groups': [
                        marker, marker + ' 结论', marker + ' 内容', marker + ' 记录']})
                    assert not reply.isError, reply
                    result = reply.structuredContent
                    assert result is not None, reply
                    assert any(marker in row['summary'] for row in result['results']), result
                    return result

                marker = 'sharedsnapshotwarmup'
                def append(text):
                    record = dict(type='user', origin=dict(kind='human'), cwd=str(project),
                                  timestamp='2026-12-12T00:00:00Z', uuid=str(uuid.uuid4()),
                                  message=dict(content=text))
                    with copied.open('a') as handle:
                        handle.write(json.dumps(record) + '\n')

                append(marker)
                cold_start = time.perf_counter()
                await query(marker)
                cold_mcp = (time.perf_counter() - cold_start) * 1000
                for iteration in range(args.trials):
                    marker = f'sharedsnapshotprobe{iteration:03d}'
                    append(marker)
                    started = time.perf_counter()
                    await query(marker)
                    timings.append((time.perf_counter() - started) * 1000)
                    observed = native()
                    assert observed['messages'][-1]['body'] == marker
                    both.append((time.perf_counter() - started) * 1000)
                    repeat = time.perf_counter()
                    await query(marker)
                    unchanged.append((time.perf_counter() - repeat) * 1000)
                assert native('poll') is False
                with copied.open('a') as handle:
                    handle.write('{')
                assert native('poll') is True
                rejected = native()
                assert rejected['status'] == 'failed' and 'partial_tail' in rejected['error']
                copied.write_bytes(copied.read_bytes()[:-1])
                restored = native()
                assert restored['status'] == 'ready'
                copied.unlink()
                archived = native()
                assert archived['status'] == 'ready' and archived['messages'] == restored['messages']
                await query(marker)
                db = home / 'Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite'
                with sqlite3.connect(db) as c:
                    assert c.execute('SELECT count(*) FROM bodies').fetchone()[0] == 1
                    state = c.execute('SELECT state FROM snapshot_status').fetchone()[0]
                    assert state == 'missing', state
                for iteration in range(args.trials):
                    sid = str(uuid.uuid4())
                    marker = f'sharedsnapshotnewsession{iteration:03d}'
                    record = dict(type='user', origin=dict(kind='human'), cwd=str(project),
                                  timestamp='2026-12-12T00:00:00Z', uuid=str(uuid.uuid4()),
                                  message=dict(content=marker))
                    pending = copied.with_name(sid + '.pending')
                    pending.write_text(json.dumps(record) + '\n')
                    pending.replace(copied.with_name(sid + '.jsonl'))
                    started = time.perf_counter()
                    await query(marker)
                    new_session.append((time.perf_counter() - started) * 1000)
                    observed = native(sid=sid)
                    assert observed['messages'][-1]['body'] == marker
                    new_both.append((time.perf_counter() - started) * 1000)
        return {'source_project': args.project, 'source_session': source.session_id,
                'source_bytes': len(raw), 'reference_messages': len(reference),
                'native_reference_parity': True, 'trials': args.trials,
                'cold_native_ms': round(cold_native, 2), 'cold_mcp_recall_ms': round(cold_mcp, 2),
                'append_to_mcp_ms': distribution(timings),
                'append_to_both_consumers_ms': distribution(both),
                'unchanged_mcp_ms': distribution(unchanged),
                'new_session_to_mcp_ms': distribution(new_session),
                'new_session_to_both_consumers_ms': distribution(new_both),
                'partial_rejected': True, 'delete_retained': True,
                'poll_detected_changes': True, 'production_mcp_contract': True}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', required=True, help='真实项目目录（只读；探针在临时目录复制使用）')
    parser.add_argument('--oracle', default='/tmp/shared-snapshot-oracle')
    parser.add_argument('--backend', type=Path, default=BACKEND)
    parser.add_argument('--trials', type=int, default=20)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    result = asyncio.run(run(args))
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
