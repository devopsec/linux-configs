#!/usr/bin/env python3
"""Unit tests for handoff.py."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / 'handoff.py'


def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestHandoffCLI(unittest.TestCase):
    def test_check_args_default_and_subcommands(self) -> None:
        for argv, expected_cmd in [
            (['--check-args'], 'write'),
            (['--check-args', 'write', '--topic', 'abc'], 'write'),
            (['--check-args', 'resume', '/tmp/x.md'], 'resume'),
            (['--check-args', 'list', '-n', '5'], 'list'),
        ]:
            proc = run_cli(*argv)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            ns = json.loads(proc.stdout)
            self.assertEqual(ns['cmd'], expected_cmd)

    def test_write_to_file_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            out_file = root / 'HANDOFF-demo.md'
            w = run_cli('--agent', 'junie', 'write', '--repo', str(root), '--topic', 'demo', '--out', str(out_file), '--json')
            self.assertEqual(w.returncode, 0, w.stderr)
            self.assertTrue(out_file.is_file())
            content = out_file.read_text(encoding='utf-8')
            self.assertIn('# Session Handoff: demo', content)
            self.assertIn('`junie`', content)

            r = run_cli('--agent', 'claude', 'resume', str(out_file), '--repo', str(root), '--json')
            self.assertEqual(r.returncode, 0, r.stderr)
            payload = json.loads(r.stdout)
            self.assertTrue(payload['found'])
            self.assertIn('Session Handoff: demo', payload['excerpt'])

    def test_resume_missing_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            r = run_cli('--agent', 'junie', 'resume', '/nonexistent/HANDOFF-nope.md', '--repo', td)
            self.assertEqual(r.returncode, 1)
            self.assertIn('not found', r.stderr.lower())

    def test_list_finds_repo_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hf = root / 'HANDOFF-test.md'
            hf.write_text('# test\n', encoding='utf-8')
            proc = run_cli('--agent', 'junie', 'list', '--repo', str(root), '--json')
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            paths = [f['path'] for f in data['files']]
            self.assertIn(str(hf.resolve()), paths)


if __name__ == '__main__':
    unittest.main()
