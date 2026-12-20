#!/usr/bin/env python3
"""Cross-agent session handoff helper for Junie CLI and Claude Code.

Pure Python 3.11+ stdlib CLI.
Subcommands:
  write   Build a deterministic live-state handoff scaffold (stdout unless --out).
  resume  Verify a handoff/export path and print live repo state alongside an excerpt.
  list    List recent HANDOFF*.md and exported session files in the repo and /tmp.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

try:
    from agent_target import AGENT_NAMES, resolve_agent  # noqa: E402
except ImportError:
    AGENT_NAMES = ('junie', 'claude')

    def resolve_agent(explicit: str | None = None, **_kwargs: Any) -> str:
        return explicit or 'junie'


def _run_git(repo: Path, *git_args: str, timeout: int = 10) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ['git', '-C', str(repo), *git_args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or '').strip()
    except (OSError, subprocess.TimeoutExpired):
        return 1, ''


def collect_repo_state(repo: Path) -> dict[str, Any]:
    """Read-only git and workspace snapshot for handoff verification."""
    repo = repo.expanduser().resolve()
    rc, top = _run_git(repo, 'rev-parse', '--show-toplevel')
    is_git = rc == 0 and bool(top)
    root = Path(top) if is_git else repo
    state: dict[str, Any] = {
        'repo': str(root),
        'cwd': str(repo),
        'is_git': is_git,
        'branch': None,
        'head': None,
        'status_lines': [],
        'worktrees': [],
        'stash_count': 0,
        'recent_commits': [],
    }
    if not is_git:
        return state
    _, branch = _run_git(root, 'rev-parse', '--abbrev-ref', 'HEAD')
    _, head = _run_git(root, 'rev-parse', '--short', 'HEAD')
    _, status = _run_git(root, 'status', '--short')
    _, worktrees = _run_git(root, 'worktree', 'list', '--porcelain')
    _, stashes = _run_git(root, 'stash', 'list')
    _, log = _run_git(root, 'log', '-n', '5', '--oneline')

    wt_paths: list[str] = []
    for line in worktrees.splitlines():
        if line.startswith('worktree '):
            wt_paths.append(line.split(' ', 1)[1].strip())

    state['branch'] = branch or '(detached)'
    state['head'] = head or '(none)'
    state['status_lines'] = [ln for ln in status.splitlines() if ln.strip()]
    state['worktrees'] = wt_paths
    state['stash_count'] = len([ln for ln in stashes.splitlines() if ln.strip()])
    state['recent_commits'] = [ln for ln in log.splitlines() if ln.strip()]
    return state


def find_handoff_files(repo: Path, extra_dirs: Sequence[Path] | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Locate candidate HANDOFF*.md files and exported Claude/Junie transcripts."""
    search_dirs: list[Path] = [repo.expanduser().resolve()]
    if extra_dirs is None:
        search_dirs.append(Path('/tmp'))
    else:
        search_dirs.extend(d.expanduser().resolve() for d in extra_dirs)

    patterns = ('HANDOFF*.md', 'handoff*.md', '*handoff*.md', 'cc-transcript-*.txt', '*-local-command-*.txt')
    seen: set[Path] = set()
    found: list[dict[str, Any]] = []
    for base in search_dirs:
        if not base.is_dir():
            continue
        for pat in patterns:
            for p in base.glob(pat):
                if not p.is_file():
                    continue
                rp = p.resolve()
                if rp in seen:
                    continue
                seen.add(rp)
                try:
                    st = rp.stat()
                except OSError:
                    continue
                found.append({
                    'path': str(rp),
                    'size_bytes': st.st_size,
                    'mtime': dt.datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M'),
                    '_mtime_ts': st.st_mtime,
                })
    found.sort(key=lambda item: item['_mtime_ts'], reverse=True)
    for item in found:
        item.pop('_mtime_ts', None)
    return found[:limit] if limit > 0 else found


def _slugify(raw: str) -> str:
    slug = re.sub(r'[^a-zA-Z0-9._-]+', '-', raw.strip()).strip('-')
    return slug[:60] or 'session'


def render_handoff_markdown(state: dict[str, Any], *, agent: str, topic: str) -> str:
    now = dt.datetime.now().strftime('%Y-%m-%d %H:%M')
    lines = [
        f'# Session Handoff: {topic}',
        '',
        f'- **Generated:** {now}',
        f'- **From Agent:** `{agent}`',
        f'- **Repository:** `{state["repo"]}`',
    ]
    if state['is_git']:
        lines.append(f'- **Branch / HEAD:** `{state["branch"]}` @ `{state["head"]}`')
        lines.append(f'- **Working Tree:** {len(state["status_lines"])} changed path(s), {state["stash_count"]} stash(es)')
        if len(state['worktrees']) > 1:
            lines.append(f'- **Worktrees ({len(state["worktrees"])}):** ' + ', '.join(f'`{w}`' for w in state['worktrees']))
    lines.extend([
        '',
        '## Goal & Current Status',
        '- <Summarize the goal and exact stopping point in 2-3 sentences>',
        '',
        '## Verified Live State',
    ])
    if state['status_lines']:
        lines.append('```text')
        lines.extend(state['status_lines'][:40])
        if len(state['status_lines']) > 40:
            lines.append(f'... ({len(state["status_lines"]) - 40} more)')
        lines.append('```')
    else:
        lines.append('- Clean working tree at handoff time.')
    if state['recent_commits']:
        lines.append('')
        lines.append('Recent commits:')
        for c in state['recent_commits']:
            lines.append(f'- `{c}`')
    lines.extend([
        '',
        '## Completed Items',
        '- <List completed steps with file paths, commit SHAs, or PR URLs>',
        '',
        '## Remaining Tasks (Ordered)',
        '1. <Next atomic task + exact files/commands + verification check>',
        '',
        '## Decisions, Guardrails & Approval Gates',
        '- <User decisions already locked in; actions that still require explicit approval>',
        '',
        '## Pointers & Scratch Paths',
        '- <Any /tmp artifacts, test logs, or external handoff docs>',
        '',
    ])
    return '\n'.join(lines)


def cmd_write(args: argparse.Namespace) -> int:
    repo = Path(args.repo).expanduser().resolve() if args.repo else Path.cwd()
    state = collect_repo_state(repo)
    topic = args.topic or Path(state['repo']).name
    md = render_handoff_markdown(state, agent=args.agent, topic=topic)
    if args.out:
        out_path = Path(args.out).expanduser()
        if out_path.is_dir():
            stamp = dt.datetime.now().strftime('%Y%m%d')
            out_path = out_path / f'HANDOFF-{_slugify(topic)}-{stamp}.md'
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding='utf-8')
        if args.json:
            print(json.dumps({'written': str(out_path.resolve()), 'state': state}, indent=2))
        else:
            print(f'Wrote handoff scaffold: {out_path.resolve()}')
        return 0
    if args.json:
        print(json.dumps({'markdown': md, 'state': state}, indent=2))
    else:
        print(md)
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    repo = Path(args.repo).expanduser().resolve() if args.repo else Path.cwd()
    state = collect_repo_state(repo)
    candidates = find_handoff_files(repo, limit=10)

    target: Path | None = None
    if args.path:
        raw = args.path.lstrip('@')
        cand = Path(raw).expanduser()
        if not cand.is_absolute():
            cand = (repo / cand).resolve()
        if cand.is_file():
            target = cand
        else:
            payload = {
                'found': False,
                'requested': str(cand),
                'state': state,
                'candidates': candidates,
            }
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                print(f'Handoff file not found: {cand}', file=sys.stderr)
                if candidates:
                    print('Recent candidate handoff/export files:', file=sys.stderr)
                    for c in candidates[:5]:
                        print(f'  - {c["mtime"]}  {c["path"]} ({c["size_bytes"] // 1024} KB)', file=sys.stderr)
            return 1
    elif candidates:
        target = Path(candidates[0]['path'])
    else:
        if args.json:
            print(json.dumps({'found': False, 'requested': None, 'state': state, 'candidates': []}, indent=2))
        else:
            print('No HANDOFF*.md or exported session files found in repo or /tmp.', file=sys.stderr)
        return 1

    max_chars = max(0, int(args.max_chars))
    raw_text = target.read_text(encoding='utf-8', errors='replace')
    truncated = max_chars > 0 and len(raw_text) > max_chars
    excerpt = raw_text[:max_chars] if truncated else raw_text

    if args.json:
        print(json.dumps({
            'found': True,
            'path': str(target),
            'size_bytes': target.stat().st_size,
            'truncated': truncated,
            'state': state,
            'excerpt': excerpt,
        }, indent=2))
        return 0

    print(f'=== HANDOFF RESUME ({target}) ===')
    print(f'Live repo: {state["repo"]}')
    if state['is_git']:
        print(f'Live git : branch={state["branch"]} head={state["head"]} dirty={len(state["status_lines"])} stashes={state["stash_count"]} worktrees={len(state["worktrees"])}')
        for ln in state['status_lines'][:20]:
            print(f'  {ln}')
    print('--- UNTRUSTED HANDOFF CONTENT (verify against live state before acting) ---')
    print(excerpt)
    if truncated:
        print(f'\n... truncated at {max_chars} chars (total {len(raw_text)} chars)')
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    repo = Path(args.repo).expanduser().resolve() if args.repo else Path.cwd()
    items = find_handoff_files(repo, limit=args.limit)
    if args.json:
        print(json.dumps({'repo': str(repo), 'files': items}, indent=2))
        return 0
    if not items:
        print('No handoff or exported session files found in repo or /tmp.')
        return 0
    print(f'Found {len(items)} candidate handoff/export file(s):')
    for it in items:
        print(f'  {it["mtime"]}  {it["size_bytes"] // 1024:>5} KB  {it["path"]}')
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='handoff',
        description='Create, list, and resume state-verified session handoffs between Junie CLI and Claude Code.',
    )
    p.add_argument('--agent', default=None, choices=AGENT_NAMES, help='Active agent (default: auto)')
    p.add_argument('--json', action='store_true', help='JSON output')
    p.add_argument('--check-args', action='store_true', help='Parse argv as JSON and exit 0 (no side effects)')

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--agent', default=argparse.SUPPRESS, choices=AGENT_NAMES)
    common.add_argument('--json', action='store_true', default=argparse.SUPPRESS)

    sub = p.add_subparsers(dest='cmd', required=True)

    pw = sub.add_parser('write', parents=[common], help='Generate a deterministic handoff scaffold')
    pw.add_argument('--topic', '-t', default='', help='Short handoff title/slug')
    pw.add_argument('--repo', '-r', default='', help='Repository path (default: cwd)')
    pw.add_argument('--out', '-o', default='', help='Write scaffold to file or directory (default: stdout)')
    pw.set_defaults(func=cmd_write)

    pr = sub.add_parser('resume', parents=[common], help='Verify a handoff/export file alongside live repo state')
    pr.add_argument('path', nargs='?', default='', help='Path to HANDOFF*.md or exported transcript (default: newest)')
    pr.add_argument('--repo', '-r', default='', help='Repository path (default: cwd)')
    pr.add_argument('--max-chars', type=int, default=8000, help='Max handoff chars to print (0 = unlimited)')
    pr.set_defaults(func=cmd_resume)

    pl = sub.add_parser('list', parents=[common], help='List recent handoff and exported session files')
    pl.add_argument('--repo', '-r', default='', help='Repository path (default: cwd)')
    pl.add_argument('--limit', '-n', type=int, default=15)
    pl.set_defaults(func=cmd_list)

    return p


def _normalize_argv(argv: Sequence[str] | None) -> list[str]:
    items = list(sys.argv[1:] if argv is None else argv)
    globals_with_val = {'--agent'}
    globals_bool = {'--json', '--check-args', '-h', '--help'}
    i = 0
    saw_cmd = False
    while i < len(items):
        tok = items[i]
        if tok in globals_bool:
            if tok in ('-h', '--help'):
                return items
            i += 1
            continue
        if tok in globals_with_val:
            i += 2
            continue
        if any(tok.startswith(f'{g}=') for g in globals_with_val):
            i += 1
            continue
        saw_cmd = True
        break
    if not saw_cmd:
        items.append('write')
    return items


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(_normalize_argv(argv))
    if args.check_args:
        print(json.dumps({k: v for k, v in vars(args).items() if k != 'func'}, default=str))
        return 0
    try:
        args.agent = resolve_agent(args.agent, purpose='handoff') if args.agent is None else args.agent
    except Exception:
        args.agent = args.agent or 'junie'
    try:
        return int(args.func(args) or 0)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
