#!/usr/bin/env python3
"""Unit tests for histmgr and miner (run: python3 test_histmgr.py)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import histmgr as hm
import miner


def _write_skill(home: Path, skill_id: str, description: str, extra_body: str = '') -> None:
    d = home / 'skills' / skill_id
    d.mkdir(parents=True, exist_ok=True)
    text = f'---\nname: "{skill_id}"\ndescription: "{description}"\n---\n\n# {skill_id}\n{extra_body}\n'
    (d / 'SKILL.md').write_text(text, encoding='utf-8')


def _write_command(home: Path, cmd_name: str, description: str) -> None:
    d = home / 'commands'
    d.mkdir(parents=True, exist_ok=True)
    (d / f'{cmd_name}.md').write_text(f'---\ndescription: "{description}"\n---\n\nBody\n', encoding='utf-8')


def _seed_catalog_home(home: Path) -> Path:
    _write_skill(
        home,
        'dev-project-todo-implement',
        'Implement a tracked TODO item from todo.md or trackers/todo and update tracker status.',
        extra_body='## Triggers\n- implement todo-<id>\n- trackers/todo.md\n- close this todo\n',
    )
    _write_skill(
        home,
        'dev-kamailio-platform-manage',
        'Manage Kamailio SIP platform: kamailio.cfg routing, modparam, kamcmd, kamctl, dsiprouter, pike, dispatcher.',
    )
    _write_skill(
        home,
        'infra-terraform-any-manage',
        'Write, review, or debug Terraform modules, HCL, tfvars, terraform plan, terraform test, and remote state.',
    )
    _write_skill(
        home,
        'sec-dev-threatModel-create',
        'Build an application threat model with trust boundaries, abuse paths, STRIDE analysis, and mitigations.',
    )
    _write_skill(
        home,
        'docs-notion-knowledge-capture',
        'Capture structured engineering documentation and research pages in Notion workspaces.',
    )
    _write_command(home, 'histmgr', 'Manage coding-agent session history and mine reusable skills or commands.')
    return home


class HistmgrUnit(unittest.TestCase):
    def setUp(self) -> None:
        hm._CATALOG_CACHE.clear()

    def test_safe_session_dir_rejects_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertIsNone(hm._safe_session_dir(root, '../etc'))
            self.assertIsNone(hm._safe_session_dir(root, 'a/b'))
            self.assertIsNone(hm._safe_session_dir(root, ''))
            p = hm._safe_session_dir(root, 'session-abc')
            self.assertIsNotNone(p)
            assert p is not None
            self.assertEqual(p, (root / 'session-abc').resolve())

    def test_apply_filters_since_until_and_query(self) -> None:
        rows = [
            hm.SessionRow('a', 'todo work', '/p/isen', 'finished', 1_700_000_000_000, 1_700_000_000_000, 5000, None),
            hm.SessionRow('b', 'other', '/p/other', 'finished', 1_600_000_000_000, 1_600_000_000_000, 100, None),
        ]
        rows[0].updated_at = int(hm._parse_day_ms('2024-06-01'))
        rows[1].updated_at = int(hm._parse_day_ms('2023-01-01'))
        out = hm.apply_filters(rows, project='isen')
        self.assertEqual([r.session_id for r in out], ['a'])
        out = hm.apply_filters(rows, query='todo')
        self.assertEqual([r.session_id for r in out], ['a'])
        out = hm.apply_filters(rows, since='2024-01-01')
        self.assertEqual([r.session_id for r in out], ['a'])
        out = hm.apply_filters(rows, until='2023-12-31')
        self.assertEqual([r.session_id for r in out], ['b'])

    def test_invalid_query_exits(self) -> None:
        with self.assertRaises(SystemExit):
            hm._compile_query('(')

    def test_read_transcript_head_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sess = Path(td) / 'session-1'
            sess.mkdir()
            (sess / 'transcript.md').write_text('abcdefghij' * 100, encoding='utf-8')
            self.assertEqual(len(hm.read_transcript_head(sess, limit=25)), 25)

    def test_delete_protects_current(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            sess = home / 'sessions' / 'session-live'
            sess.mkdir(parents=True)
            (sess / 'transcript.md').write_text('hi', encoding='utf-8')
            other = home / 'sessions' / 'session-old'
            other.mkdir(parents=True)
            (other / 'transcript.md').write_text('old', encoding='utf-8')
            idx = home / 'sessions' / 'index.jsonl'
            idx.write_text(
                json.dumps({'sessionId': 'session-live'})
                + '\n'
                + json.dumps({'sessionId': 'session-old'})
                + '\n',
                encoding='utf-8',
            )

            env = {'JUNIE_HOME': str(home), 'JUNIE_SESSION_ID': 'session-live', 'AGENT_TARGET': 'junie'}
            with mock.patch.dict(os.environ, env):
                ns = hm.build_parser().parse_args(
                    ['delete', 'session-live', 'session-old', '--yes', '--dry-run']
                )
                rc = hm.cmd_delete(ns)
                self.assertEqual(rc, 0)

            with mock.patch.dict(os.environ, env):
                ns = hm.build_parser().parse_args(['delete', 'session-live', 'session-old', '--yes'])
                rc = hm.cmd_delete(ns)
                self.assertEqual(rc, 0)
                self.assertTrue(sess.is_dir(), 'live session must remain')
                self.assertFalse(other.is_dir(), 'old session should be removed')

    def test_annotate_existence_ignores_hidden_and_requires_skill_md(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            _write_skill(home, 'dev-project-todo-implement', 'Implement tracked TODOs')
            (home / 'skills' / '.trash').mkdir(parents=True)
            (home / 'skills' / 'incomplete-skill').mkdir(parents=True)
            _write_command(home, 'histmgr', 'History manager')
            cands = [
                {'suggested_name': 'dev-project-todo-implement', 'kind': 'skill'},
                {'suggested_name': 'histmgr', 'kind': 'command'},
                {'suggested_name': 'incomplete-skill', 'kind': 'skill'},
                {'suggested_name': '.trash', 'kind': 'skill'},
                {'suggested_name': 'missing-skill', 'kind': 'skill'},
            ]
            hm.annotate_existence(cands, home)
            self.assertTrue(cands[0]['already_exists'])
            self.assertTrue(cands[1]['already_exists'])
            self.assertFalse(cands[2]['already_exists'])
            self.assertFalse(cands[3]['already_exists'])
            self.assertFalse(cands[4]['already_exists'])

    def test_check_args_touches_no_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / 'no-such-home')
            with mock.patch.dict(os.environ, {'JUNIE_HOME': missing}):
                with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                    rc = hm.main(['--check-args', 'list', '-p', 'x', '-n', '5'])
                self.assertEqual(rc, 0)
                ns = json.loads(out.getvalue())
                self.assertEqual((ns['cmd'], ns['project'], ns['limit']), ('list', 'x', 5))
                self.assertNotIn('func', ns)
                with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                    self.assertEqual(hm.main(['--check-args']), 0)
                self.assertEqual(json.loads(out.getvalue())['cmd'], 'mine')
                with self.assertRaises(SystemExit) as cm:
                    hm.main(['--check-args', 'list', '--bogus'])
                self.assertEqual(cm.exception.code, 2)
            self.assertFalse(Path(missing).exists())

    def test_tag_filter_dynamic_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = _seed_catalog_home(Path(td))
            cat = miner.load_artifact_catalog(home)
            rows = [
                hm.SessionRow('a', 'implement todo-deadbeef from trackers/todo.md', '/p', None, None, None, 0, None),
                hm.SessionRow('b', 'refactor terraform module and tfvars plan', '/p', None, None, None, 0, None),
                hm.SessionRow('c', 'random unrelated gardening question', '/p', None, None, None, 0, None),
            ]
            out = hm.apply_filters(rows, tag='todo', catalog=cat)
            self.assertEqual([r.session_id for r in out], ['a'])
            out = hm.apply_filters(rows, tag='infra-terraform-any-manage', catalog=cat)
            self.assertEqual([r.session_id for r in out], ['b'])
            out = hm.apply_filters(rows, tag='terraform', catalog=cat)
            self.assertEqual([r.session_id for r in out], ['b'])
            out = hm.apply_filters(rows, tag='other', catalog=cat)
            self.assertEqual([r.session_id for r in out], ['c'])


class MinerSignalsAndCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        hm._CATALOG_CACHE.clear()

    def test_catalog_parses_multiline_frontmatter_and_ignores_trash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            d = home / 'skills' / 'custom-sip-debug'
            d.mkdir(parents=True)
            (d / 'SKILL.md').write_text(
                '---\n'
                'name: custom-sip-debug\n'
                'description: >\n'
                '  Diagnose SIP INVITE failures with sngrep\n'
                '  and rtpengine pcap captures.\n'
                '---\n'
                '\n'
                '## Triggers\n'
                '- sngrep capture\n',
                encoding='utf-8',
            )
            (home / 'skills' / '.trash').mkdir(parents=True)
            ((home / 'skills' / '.trash') / 'SKILL.md').write_text('---\nname: trash\n---\n', encoding='utf-8')
            cat = miner.load_artifact_catalog(home)
            self.assertEqual(list(cat.by_id), ['custom-sip-debug'])
            art = cat.by_id['custom-sip-debug']
            self.assertIn('sngrep', art.description)
            self.assertIn('rtpengine', art.description)
            self.assertIn('sngrep', art.weights)

    def test_extract_cli_commands_strips_loops_heredocs_and_quotes(self) -> None:
        cmd = (
            'for f in *.sh; do shellcheck "$f"; done && '
            'env -C /tmp terraform plan -out=tfplan | tee /tmp/p.log && '
            "grep -rn 'security_group|cidr_blocks' . && "
            'git status && git commit -m "msg" && '
            "python3 - <<'EOF'\nconst x = 1;\nEOF"
        )
        cmds = miner.extract_cli_commands(cmd)
        self.assertIn('shellcheck', cmds)
        self.assertIn('terraform', cmds)
        self.assertIn('terraform plan', cmds)
        self.assertIn('git commit', cmds)
        for bad in ('for', 'do', 'done', 'git status', 'security_group', 'cidr_blocks', 'const', 'tee', 'grep'):
            self.assertNotIn(bad, cmds)

    def test_junie_signals_ignore_thinking_and_fenced_tool_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = _seed_catalog_home(Path(td))
            cat = miner.load_artifact_catalog(home)
            sess = home / 'sessions' / 'session-clean'
            sess.mkdir(parents=True)
            # Tool stdout contains guidelines boilerplate mentioning /histmgr, FIXME, stride, kamailio
            (sess / 'transcript.md').write_text(
                '# Session transcript\n\n'
                '## User\n\n'
                'Tune nginx upstream keepalive timeouts and rate limit burst settings.\n\n'
                '## Thinking\n\n'
                'Maybe check kamailio or threat model stride or FIXME comments.\n\n'
                '### Ran cat ~/.junie/custom/docs/general-guidelines.md\n\n'
                '```text\n'
                'Commands: /histmgr /agentmgr /sectool\n'
                'TODO FIXME stride kamailio.cfg\n'
                '```\n\n'
                '### Read /etc/nginx/nginx.conf [1-80]\n\n'
                '### Ran nginx -t\n\n'
                '## Task result\n\n'
                'Updated keepalive_timeout in nginx.conf.\n',
                encoding='utf-8',
            )
            row = hm.SessionRow('session-clean', 'Tune nginx keepalive timeouts', '/p', 'finished', 1, 1, 500, sess)
            sig = miner.extract_junie_signals(row)
            self.assertEqual(sig.explicit_commands, [])
            self.assertIn('nginx', sig.commands)
            self.assertIn('nginx.conf', sig.file_names)
            # False-positive resistance: must NOT match kamailio, todo, histmgr, or threatModel
            tags = hm.detect_tags(row, catalog=cat)
            self.assertEqual(tags, ['other'])

    def test_junie_explicit_skill_and_slash_command(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = _seed_catalog_home(Path(td))
            cat = miner.load_artifact_catalog(home)
            sess = home / 'sessions' / 'session-explicit'
            sess.mkdir(parents=True)
            (sess / 'transcript.md').write_text(
                '# Session transcript\n\n'
                '## User\n\n'
                '/histmgr mine --exclude-existing\n\n'
                '### Read skill dev-kamailio-platform-manage\n',
                encoding='utf-8',
            )
            row = hm.SessionRow('session-explicit', 'Check history', '/p', 'finished', 1, 1, 200, sess)
            sig = miner.extract_junie_signals(row)
            self.assertEqual(sig.explicit_skills, ['dev-kamailio-platform-manage'])
            self.assertEqual(sig.explicit_commands, ['histmgr'])
            tags = hm.detect_tags(row, catalog=cat)
            self.assertIn('dev-kamailio-platform-manage', tags)
            self.assertIn('histmgr', tags)

    def test_tfidf_discovery_clusters_novel_recurring_workflows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = _seed_catalog_home(Path(td))
            cat = miner.load_artifact_catalog(home)
            rows = [
                # Novel recurring workflow A: YourKit PyCharm profiler snapshots (3 sessions)
                hm.SessionRow('u1', 'Analyze YourKit snapshot for PyCharm startup slowdown', '/p', None, None, 1000, 0, None),
                hm.SessionRow('u2', 'Profile PyCharm startup latency using YourKit CPU snapshot', '/p', None, None, 2000, 0, None),
                hm.SessionRow('u3', 'Inspect YourKit snapshot flamegraph for PyCharm indexing slowdown', '/p', None, None, 3000, 0, None),
                # Novel recurring workflow B: DNS zone cutover (2 sessions)
                hm.SessionRow('d1', 'Cutover Cloudflare DNS records and verify TTL propagation', '/p', None, None, 4000, 0, None),
                hm.SessionRow('d2', 'Update Cloudflare DNS zone records and check TTL propagation', '/p', None, None, 5000, 0, None),
                # Singleton unrelated session (should not form a cluster)
                hm.SessionRow('s1', 'Calculate jelly beans needed to fill Olympic swimming pool', '/p', None, None, 6000, 0, None),
                # Known installed skill match (should route to known, not discovered)
                hm.SessionRow('k1', 'Debug kamailio.cfg modparam pike and kamcmd dispatcher reload', '/p', None, None, 7000, 0, None),
            ]
            cands = hm.mine_candidates(rows, catalog=cat, mode='all')
            hm.annotate_existence(cands, home)

            discovered = [c for c in cands if c['source'] == 'discovered']
            known = [c for c in cands if c['source'] == 'known']

            self.assertEqual(len(known), 1)
            self.assertEqual(known[0]['id'], 'dev-kamailio-platform-manage')
            self.assertTrue(known[0]['already_exists'])

            self.assertEqual(len(discovered), 2)
            # First cluster should be the 3-hit YourKit/PyCharm workflow
            self.assertEqual(discovered[0]['count'], 3)
            self.assertFalse(discovered[0]['already_exists'])
            ex_ids_0 = {e['sessionId'] for e in discovered[0]['examples']}
            self.assertEqual(ex_ids_0, {'u1', 'u2', 'u3'})
            self.assertTrue(any('yourkit' in k or 'pycharm' in k for k in discovered[0]['keywords']))

            # Second cluster should be the 2-hit Cloudflare DNS workflow
            self.assertEqual(discovered[1]['count'], 2)
            ex_ids_1 = {e['sessionId'] for e in discovered[1]['examples']}
            self.assertEqual(ex_ids_1, {'d1', 'd2'})

            # Singleton 's1' must not appear in any cluster
            all_disc_ids = {e['sessionId'] for c in discovered for e in c['examples']}
            self.assertNotIn('s1', all_disc_ids)

    def test_empty_catalog_and_empty_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty_home = Path(td)
            cat = miner.load_artifact_catalog(empty_home)
            self.assertTrue(cat.empty)
            self.assertEqual(hm.mine_candidates([], catalog=cat), [])
            # Single session cannot form a size-2 cluster
            single = [hm.SessionRow('only', 'Some unique one-off workflow', '/p', None, None, 1000, 0, None)]
            self.assertEqual(hm.mine_candidates(single, catalog=cat), [])

    def test_mine_modes_and_choose_from_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = _seed_catalog_home(Path(td))
            sroot = home / 'sessions'
            sroot.mkdir()
            index_lines = []
            for sid, title in (
                ('session-a1', 'Benchmark OpenResty Lua cache hit ratio under wrk load'),
                ('session-a2', 'Measure OpenResty Lua cache latency with wrk benchmark'),
                ('session-k1', 'Update Terraform module HCL and tfvars remote state plan'),
            ):
                sd = sroot / sid
                sd.mkdir()
                (sd / 'transcript.md').write_text(f'# Session transcript\n\n## User\n\n{title}\n', encoding='utf-8')
                index_lines.append(json.dumps({'sessionId': sid, 'taskName': title, 'projectDir': '/p', 'updatedAt': 1000}))
            (sroot / 'index.jsonl').write_text('\n'.join(index_lines) + '\n', encoding='utf-8')

            with mock.patch.dict(os.environ, {'JUNIE_HOME': str(home), 'AGENT_TARGET': 'junie'}):
                # --exclude-existing returns only discovered cluster
                with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                    rc = hm.main(['mine', '--exclude-existing', '--json', '--no-interactive'])
                self.assertEqual(rc, 0)
                mine_data = json.loads(out.getvalue())
                self.assertEqual(len(mine_data['candidates']), 1)
                self.assertEqual(mine_data['candidates'][0]['source'], 'discovered')
                self.assertEqual(mine_data['candidates'][0]['count'], 2)

                # choose --from-json selects the discovered cluster by index
                mine_json = Path(td) / 'mine.json'
                mine_json.write_text(json.dumps(mine_data), encoding='utf-8')
                sel_json = Path(td) / 'choice.json'
                with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                    rc = hm.main(['choose', '--from-json', str(mine_json), '--ids', '1', '--as', 'skill', '--write', str(sel_json)])
                self.assertEqual(rc, 0)
                choice = json.loads(sel_json.read_text(encoding='utf-8'))
                self.assertEqual(choice['selected'][0]['create_as'], 'skill')
                self.assertEqual(choice['selected'][0]['source'], 'discovered')

                # patterns --json lists dynamic catalog
                with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                    rc = hm.main(['patterns', '--json'])
                self.assertEqual(rc, 0)
                pat_data = json.loads(out.getvalue())
                self.assertEqual(pat_data['count'], 6)


def _claude_record(**kw: object) -> str:
    return json.dumps(kw) + '\n'


class ClaudeBackendTests(unittest.TestCase):
    """Claude Code history: projects/<cwd>/<id>.jsonl plus per-session sidecars."""

    def setUp(self) -> None:
        hm._CATALOG_CACHE.clear()

    def _home(self, td: str) -> Path:
        home = _seed_catalog_home(Path(td) / 'claude')
        proj = home / 'projects' / '-tmp-demo'
        proj.mkdir(parents=True)
        (proj / 'memory').mkdir()
        (proj / 'memory' / 'MEMORY.md').write_text('keep', encoding='utf-8')

        # Session 1: Kamailio via title + Bash tool_use (`kamcmd`) + Read `kamailio.cfg`
        lines1 = _claude_record(
            type='user', sessionId='11111111-aaaa', cwd='/tmp/demo', timestamp='2026-10-01T10:00:00Z',
            message={'role': 'user', 'content': 'tune kamailio pike and modparam dispatcher'},
        )
        lines1 += _claude_record(
            type='user', sessionId='11111111-aaaa', timestamp='2026-10-01T10:00:01Z',
            message={'role': 'user', 'content': '<local-command-stdout>Set model to opus (saved)</local-command-stdout>'},
        )
        lines1 += _claude_record(
            type='user', isMeta=True, sessionId='11111111-aaaa', timestamp='2026-10-01T10:00:01Z',
            message={'role': 'user', 'content': 'meta noise'},
        )
        lines1 += _claude_record(
            type='assistant', sessionId='11111111-aaaa', timestamp='2026-10-01T10:00:02Z',
            message={'role': 'assistant', 'content': [
                {'type': 'thinking', 'thinking': 'hidden'},
                {'type': 'text', 'text': 'Done.'},
                {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'kamcmd dispatcher.reload'}},
                {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': '/etc/kamailio/kamailio.cfg'}},
            ]},
        )
        lines1 += _claude_record(type='ai-title', sessionId='11111111-aaaa', aiTitle='Fix kamailio pike config')
        (proj / '11111111-aaaa.jsonl').write_text(lines1, encoding='utf-8')

        # Session 2: Explicit Skill invocation + MCP Notion tool_use
        lines2 = _claude_record(
            type='user', sessionId='22222222-bbbb', cwd='/tmp/demo', timestamp='2026-10-01T10:00:00Z',
            message={'role': 'user', 'content': 'implement todo-deadbeef from trackers/todo.md'},
        )
        lines2 += _claude_record(
            type='assistant', sessionId='22222222-bbbb', timestamp='2026-10-01T10:00:02Z',
            message={'role': 'assistant', 'content': [
                {'type': 'text', 'text': 'Updated tracker.'},
                {'type': 'tool_use', 'name': 'Skill', 'input': {'skill': 'dev-project-todo-implement'}},
                {'type': 'tool_use', 'name': 'mcp__claude_ai_Notion__notion-update-page', 'input': {'page_id': '1'}},
            ]},
        )
        (proj / '22222222-bbbb.jsonl').write_text(lines2, encoding='utf-8')

        (proj / '11111111-aaaa' / 'subagents').mkdir(parents=True)
        (home / 'file-history' / '11111111-aaaa').mkdir(parents=True)
        (home / 'session-env' / '11111111-aaaa').mkdir(parents=True)
        return home

    def test_load_rows_signals_and_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = self._home(td)
            be = hm.ClaudeBackend(home)
            cat = miner.load_artifact_catalog(home)
            rows = {r.session_id: r for r in be.load_rows()}
            self.assertEqual(set(rows), {'11111111-aaaa', '22222222-bbbb'})
            self.assertEqual(rows['11111111-aaaa'].task_name, 'Fix kamailio pike config')
            self.assertEqual(rows['22222222-bbbb'].task_name, 'implement todo-deadbeef from trackers/todo.md')
            self.assertEqual(rows['11111111-aaaa'].project_dir, '/tmp/demo')

            text = hm.row_text(rows['11111111-aaaa'])
            self.assertIn('tune kamailio pike', text)
            self.assertIn('Done.', text)
            self.assertNotIn('meta noise', text)
            self.assertNotIn('hidden', text)

            # Structured Claude signals capture Bash, Read, Skill, MCP, and strip <local-command-stdout>
            sig1 = miner.extract_claude_signals(rows['11111111-aaaa'])
            self.assertIn('kamcmd', sig1.commands)
            self.assertIn('kamailio.cfg', sig1.file_names)
            self.assertFalse(any('opus' in t for t in sig1.user_turns))

            sig2 = miner.extract_claude_signals(rows['22222222-bbbb'])
            self.assertEqual(sig2.explicit_skills, ['dev-project-todo-implement'])
            self.assertIn('notion', sig2.mcp_domains)

            self.assertIn('dev-kamailio-platform-manage', hm.detect_tags(rows['11111111-aaaa'], catalog=cat))
            self.assertIn('dev-project-todo-implement', hm.detect_tags(rows['22222222-bbbb'], catalog=cat))

    def test_delete_removes_sidecars_keeps_memory_and_live(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = self._home(td)
            proj = home / 'projects' / '-tmp-demo'
            env = {'AGENT_TARGET': 'claude', 'CLAUDE_HOME': str(home), 'CLAUDE_CODE_SESSION_ID': '22222222-bbbb'}
            with mock.patch.dict(os.environ, env):
                with mock.patch('sys.stdout', new_callable=io.StringIO):
                    rc = hm.main(['delete', '11111111-aaaa', '22222222-bbbb', '--yes'])
            self.assertEqual(rc, 0)
            self.assertFalse((proj / '11111111-aaaa.jsonl').exists())
            self.assertFalse((proj / '11111111-aaaa').exists())
            self.assertFalse((home / 'file-history' / '11111111-aaaa').exists())
            self.assertFalse((home / 'session-env' / '11111111-aaaa').exists())
            self.assertTrue((proj / '22222222-bbbb.jsonl').exists(), 'live session must remain')
            self.assertTrue((proj / 'memory' / 'MEMORY.md').exists(), 'project memory must remain')

    def test_list_json_via_main(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = self._home(td)
            with mock.patch.dict(os.environ, {'CLAUDE_HOME': str(home)}):
                with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                    rc = hm.main(['--agent', 'claude', 'list', '--json', '-q', 'kamailio'])
            self.assertEqual(rc, 0)
            data = json.loads(out.getvalue())
            self.assertEqual([d['sessionId'] for d in data], ['11111111-aaaa'])
            self.assertEqual(data[0]['agent'], 'claude')


class AgentResolutionTests(unittest.TestCase):
    def test_unresolvable_agent_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = {'JUNIE_HOME': str(Path(td) / 'j'), 'CLAUDE_HOME': str(Path(td) / 'c')}
            (Path(td) / 'j').mkdir()
            (Path(td) / 'c').mkdir()
            clean = {
                k: v for k, v in os.environ.items()
                if k not in ('AGENT_TARGET', 'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'JUNIE_SESSION_ID',
                             'JUNIE_SESSION', 'JUNIE_CURRENT_SESSION')
            }
            clean.update(env)
            with mock.patch.dict(os.environ, clean, clear=True):
                with mock.patch('sys.stdin', new_callable=io.StringIO):
                    with mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                        rc = hm.main(['list'])
            self.assertEqual(rc, 2)
            self.assertIn('--agent', err.getvalue())

    def test_bad_agent_target_env(self) -> None:
        with mock.patch.dict(os.environ, {'AGENT_TARGET': 'codex'}):
            with mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                self.assertEqual(hm.main(['list']), 2)
            self.assertIn('unknown agent', err.getvalue())

    def test_check_args_accepts_agent_flag(self) -> None:
        with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(hm.main(['--check-args', '--agent', 'claude']), 0)
        ns = json.loads(out.getvalue())
        self.assertEqual((ns['agent'], ns['cmd']), ('claude', 'mine'))


if __name__ == '__main__':
    unittest.main()
