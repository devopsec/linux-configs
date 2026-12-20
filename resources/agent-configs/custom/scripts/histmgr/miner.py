#!/usr/bin/env python3
"""
Structured session signal extraction, dynamic artifact matching, and
local TF-IDF / n-gram workflow discovery for histmgr.

Pure Python stdlib (3.11+); zero external dependencies.
"""

from __future__ import annotations

import heapq
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# ── Constants & normalization tables ──────────────────────────────────────────

MAX_JUNIE_SCAN_BYTES = 256 * 1024
MAX_CLAUDE_SCAN_BYTES = 1024 * 1024
MAX_USER_TEXT_CHARS = 8000
MAX_USER_TURN_CHARS = 2000
MAX_ASSISTANT_TEXT_CHARS = 1500

DEFAULT_MATCH_THRESHOLD = 0.18
DEFAULT_CLUSTER_THRESHOLD = 0.22
DEFAULT_MIN_CLUSTER_SIZE = 2

# Generic words filtered from prose/description tokenization
STOPWORDS: frozenset[str] = frozenset({
    # English function words
    'a', 'about', 'above', 'after', 'again', 'against', 'all', 'also', 'am', 'an', 'and',
    'any', 'are', 'as', 'at', 'be', 'because', 'been', 'before', 'being', 'below', 'between',
    'both', 'but', 'by', 'can', 'could', 'did', 'do', 'does', 'doing', 'done', 'down',
    'during', 'each', 'either', 'else', 'even', 'every', 'few', 'for', 'from', 'further',
    'get', 'gets', 'got', 'had', 'has', 'have', 'having', 'he', 'her', 'here', 'hers',
    'him', 'his', 'how', 'however', 'i', 'if', 'in', 'into', 'is', 'it', 'its', 'itself',
    'just', 'keep', 'let', 'lets', 'like', 'likely', 'make', 'makes', 'many', 'may', 'me',
    'might', 'more', 'most', 'much', 'must', 'my', 'need', 'needs', 'neither', 'new', 'next',
    'no', 'nor', 'not', 'now', 'of', 'off', 'often', 'ok', 'okay', 'on', 'once', 'one',
    'only', 'or', 'other', 'others', 'our', 'ours', 'out', 'over', 'own', 'please', 'put',
    'rather', 'really', 'right', 'same', 'see', 'seem', 'seems', 'set', 'she', 'should',
    'show', 'since', 'so', 'some', 'something', 'still', 'such', 'sure', 'take', 'than',
    'thank', 'thanks', 'that', 'the', 'their', 'theirs', 'them', 'then', 'there', 'these',
    'they', 'thing', 'things', 'think', 'this', 'those', 'through', 'to', 'too', 'try',
    'two', 'under', 'until', 'up', 'us', 'use', 'used', 'uses', 'using', 'very', 'want',
    'wants', 'was', 'way', 'we', 'well', 'were', 'what', 'whatever', 'when', 'where',
    'whether', 'which', 'while', 'who', 'why', 'will', 'with', 'within', 'without', 'work',
    'working', 'works', 'would', 'yes', 'yet', 'you', 'your', 'yours',
    # Generic coding-agent & session chatter
    'add', 'added', 'adding', 'agent', 'agents', 'already', 'always', 'another', 'apply',
    'ask', 'asked', 'assistant', 'based', 'best', 'better', 'change', 'changed', 'changes',
    'check', 'checked', 'checking', 'clean', 'claude', 'code', 'codebase', 'command',
    'commands', 'config', 'configuration', 'continue', 'create', 'created', 'creating',
    'current', 'currently', 'data', 'default', 'delete', 'details', 'dir', 'directory',
    'doc', 'docs', 'edit', 'edited', 'end', 'ensure', 'error', 'errors', 'example',
    'examples', 'exist', 'existing', 'exists', 'explain', 'feature', 'file', 'files',
    'find', 'first', 'fix', 'fixed', 'fixing', 'flag', 'flags', 'follow', 'following',
    'found', 'full', 'function', 'general', 'give', 'given', 'good', 'great', 'guide',
    'guideline', 'guidelines', 'handle', 'help', 'helper', 'history', 'home', 'implement',
    'implementation', 'include', 'including', 'info', 'input', 'install', 'instead',
    'instruction', 'instructions', 'issue', 'issues', 'item', 'items', 'junie', 'know',
    'last', 'line', 'lines', 'list', 'load', 'local', 'look', 'looking', 'main', 'manage',
    'match', 'matching', 'mention', 'mentions', 'message', 'mode', 'modify', 'move',
    'name', 'named', 'names', 'never', 'note', 'notes', 'old', 'open', 'option', 'options',
    'order', 'output', 'part', 'pass', 'path', 'paths', 'pattern', 'patterns', 'plan',
    'point', 'possible', 'prefer', 'print', 'problem', 'process', 'project', 'projects',
    'prompt', 'provide', 'question', 'quick', 'read', 'reading', 'related', 'remove',
    'rename', 'replace', 'repo', 'report', 'repository', 'request', 'require', 'required',
    'result', 'results', 'return', 'review', 'root', 'rule', 'rules', 'run', 'running',
    'safe', 'save', 'script', 'scripts', 'search', 'section', 'select', 'send', 'server',
    'session', 'sessions', 'setup', 'simple', 'single', 'skill', 'skills', 'skip', 'small',
    'source', 'specific', 'start', 'state', 'status', 'step', 'steps', 'stop', 'string',
    'structure', 'summary', 'support', 'sync', 'system', 'table', 'target', 'task', 'tasks',
    'temp', 'test', 'testing', 'tests', 'text', 'time', 'tmp', 'today', 'tool', 'tools',
    'top', 'track', 'trigger', 'triggers', 'true', 'false', 'type', 'types', 'update',
    'updated', 'updating', 'user', 'users', 'value', 'values', 'verify', 'version', 'view',
    'workflow', 'workflows', 'write', 'writing', 'wrong',
})

# Generic skill-name namespace prefixes/suffixes not distinctive on their own
SKILL_NAME_NOISE: frozenset[str] = frozenset({
    'dev', 'docs', 'gfx', 'infra', 'sec', 'vcs', 'web', 'ops',
    'any', 'app', 'code', 'config', 'create', 'manage', 'platform',
    'project', 'read', 'review', 'run', 'server', 'administer', 'edit',
    'build', 'scan', 'tune', 'harden', 'assess', 'respond', 'collect',
    'capture', 'update', 'migrate', 'implement', 'check', 'audit',
})

# Ubiquitous shell plumbing commands and shell keywords that carry no workflow identity
SHELL_NOISE_CMDS: frozenset[str] = frozenset({
    '[', '[[', '.', ':', '!', 'alias', 'awk', 'basename', 'bash', 'bat', 'bg', 'break',
    'builtin', 'case', 'cat', 'cd', 'chmod', 'chown', 'clear', 'column', 'command',
    'continue', 'coproc', 'cp', 'cut', 'date', 'declare', 'df', 'diff', 'dirname', 'do',
    'done', 'du', 'echo', 'elif', 'else', 'env', 'esac', 'eval', 'exec', 'exit', 'export',
    'false', 'fd', 'fg', 'fi', 'file', 'find', 'for', 'function', 'getopts', 'grep', 'hash',
    'head', 'id', 'if', 'in', 'jobs', 'jq', 'kill', 'less', 'let', 'ln', 'local', 'ls',
    'mapfile', 'mkdir', 'mktemp', 'more', 'mv', 'nice', 'nl', 'nohup', 'od', 'paste',
    'pgrep', 'pkill', 'popd', 'printenv', 'printf', 'ps', 'pushd', 'pwd', 'python',
    'python3', 'read', 'readarray', 'readlink', 'readonly', 'realpath', 'return', 'rg',
    'rm', 'rmdir', 'sed', 'select', 'seq', 'set', 'sh', 'shift', 'shopt', 'sleep', 'sort',
    'source', 'split', 'stat', 'strings', 'sudo', 'tail', 'tee', 'test', 'then', 'time',
    'timeout', 'touch', 'tr', 'trap', 'tree', 'true', 'type', 'typeset', 'ulimit', 'umask',
    'uname', 'uniq', 'unset', 'until', 'wait', 'wc', 'which', 'while', 'whoami', 'xargs',
    'xxd', 'yes', 'yq', 'zsh',
})

# Shell control keywords that introduce an inline command (strip before checking executable)
SHELL_PREFIX_KEYWORDS: frozenset[str] = frozenset({'do', 'then', 'else', '!'})

# Shell control headers whose entire clause is loop/branch syntax rather than a CLI invocation
SHELL_CLAUSE_HEADERS: frozenset[str] = frozenset({
    'for', 'while', 'until', 'case', 'select', 'function', 'if', 'elif', 'in',
    'done', 'fi', 'esac',
})

# Built-in agent UI slash commands (not custom workflow commands)
BUILTIN_SLASH_CMDS: frozenset[str] = frozenset({
    'add-dir', 'agents', 'bug', 'clear', 'compact', 'config', 'context', 'cost',
    'doctor', 'effort', 'exit', 'export', 'fast', 'help', 'hooks', 'ide', 'init',
    'login', 'logout', 'mcp', 'memory', 'model', 'output-style', 'permissions',
    'plan', 'plugin', 'plugins', 'release-notes', 'resume', 'review', 'rewind',
    'skills', 'status', 'statusline', 'tasks', 'terminal-setup', 'theme', 'todos',
    'upgrade', 'usage', 'vim',
})

# Shell prefixes stripped before identifying the actual command
SHELL_WRAPPER_CMDS: frozenset[str] = frozenset({
    'sudo', 'env', 'time', 'command', 'nohup', 'nice', 'exec', 'timeout', 'stdbuf',
})

# Multi-word CLI tools where the first non-flag subcommand carries strong workflow meaning
SUBCOMMAND_CLIS: frozenset[str] = frozenset({
    'aws', 'az', 'cargo', 'docker', 'forge', 'gcloud', 'gcli', 'gh', 'git', 'helm',
    'just', 'kamcmd', 'kamctl', 'kubectl', 'mise', 'npm', 'packer', 'pnpm', 'podman',
    'pulumi', 'systemctl', 'terraform', 'tofu', 'uv', 'vault', 'zig',
})

# Git subcommands too ubiquitous to indicate a specific reusable workflow
GIT_NOISE_SUBCMDS: frozenset[str] = frozenset({
    'status', 'diff', 'log', 'show', 'branch', 'fetch', 'pull', 'rev-parse',
    'ls-files', 'check-ignore', 'config', 'remote', 'add', 'checkout', 'switch',
})

# Ubiquitous file extensions that add noise rather than domain signal
NOISE_FILE_EXTS: frozenset[str] = frozenset({
    '.txt', '.md', '.json', '.jsonl', '.log', '.tmp', '.bak', '.lock', '.cache',
    '.out', '.err', '.pid', '.swp', '.pyc', '.o', '.a', '.so',
})

# Semantic mapping from file extensions to domain terms
EXT_SEMANTIC_TOKENS: dict[str, tuple[str, ...]] = {
    '.tf': ('terraform', 'hcl'),
    '.tfvars': ('terraform', 'tfvars'),
    '.hcl': ('hcl',),
    '.tofu': ('opentofu', 'hcl'),
    '.docx': ('docx',),
    '.xlsx': ('spreadsheet', 'xlsx'),
    '.csv': ('spreadsheet', 'csv'),
    '.proto': ('protobuf', 'grpc'),
    '.sh': ('bash', 'shell'),
    '.bash': ('bash', 'shell'),
    '.zsh': ('zsh', 'shell'),
    '.rs': ('rust',),
    '.zig': ('zig',),
    '.c3': ('c3',),
    '.lua': ('lua',),
    '.vim': ('vim',),
    '.sql': ('sql',),
    '.nix': ('nix',),
    '.service': ('systemd',),
    '.timer': ('systemd',),
    '.socket': ('systemd',),
    '.spec': ('rpm',),
    '.kube': ('kubernetes',),
    '.rego': ('opa', 'policy'),
    '.sentinel': ('sentinel', 'policy'),
    '.pkr.hcl': ('packer',),
    '.tsx': ('react', 'frontend'),
    '.jsx': ('react', 'frontend'),
    '.css': ('css', 'frontend'),
    '.scss': ('css', 'frontend'),
    '.html': ('html', 'frontend'),
    '.svg': ('svg',),
    '.cfg': ('cfg',),
    '.conf': ('conf',),
    '.nginx': ('nginx',),
}

# Notable filenames (lowercase) mapped to domain terms
NOTABLE_FILENAMES: dict[str, tuple[str, ...]] = {
    'dockerfile': ('docker', 'dockerfile'),
    'containerfile': ('podman', 'container'),
    'docker-compose.yml': ('docker', 'compose'),
    'docker-compose.yaml': ('docker', 'compose'),
    'compose.yml': ('docker', 'compose'),
    'compose.yaml': ('docker', 'compose'),
    'kamailio.cfg': ('kamailio', 'sip'),
    'nginx.conf': ('nginx',),
    'justfile': ('just', 'justfile'),
    'mise.toml': ('mise',),
    'cmakelists.txt': ('cmake',),
    'makefile': ('make', 'makefile'),
    'jenkinsfile': ('jenkins', 'pipeline'),
    'cloudbuild.yaml': ('cloudbuild', 'gcp'),
    'cloudbuild.yml': ('cloudbuild', 'gcp'),
    'chart.yaml': ('helm', 'kubernetes'),
    'kustomization.yaml': ('kustomize', 'kubernetes'),
    'kustomization.yml': ('kustomize', 'kubernetes'),
    'cargo.toml': ('rust', 'cargo'),
    'build.zig': ('zig',),
    'pyproject.toml': ('python',),
    'playwright.config.ts': ('playwright',),
    'playwright.config.js': ('playwright',),
    'todo.md': ('todo', 'tracker'),
    'agents.md': ('agents', 'bootstrap'),
    'skill.md': ('skill',),
    'readme.md': ('readme', 'documentation'),
    'changelog.md': ('changelog', 'release'),
    'init.lua': ('neovim', 'lua'),
    'vimrc': ('vim', 'vimrc'),
    '.vimrc': ('vim', 'vimrc'),
    'openapi.yaml': ('openapi', 'spec'),
    'openapi.yml': ('openapi', 'spec'),
    'openapi.json': ('openapi', 'spec'),
    'asyncapi.yaml': ('asyncapi', 'spec'),
    'asyncapi.yml': ('asyncapi', 'spec'),
}

# Regex helpers
_URL_RE = re.compile(r'https?://\S+', re.I)
_XML_BLOCK_RE = re.compile(
    r'<(system-reminder|local-command-caveat|local-command-stdout|local-command-stderr|'
    r'command-message|command-args|command-name|task-notification|teammate-message|'
    r'guidelines|terminal_status|language_detection|updates_request|attached_files_content)[^>]*>.*?</\1>',
    re.S | re.I,
)
_HEREDOC_RE = re.compile(r'<<-?\s*[\'"]?([A-Za-z_][A-Za-z0-9_]*)[\'"]?.*?\n\1(?:\s|$)', re.S)
_QUOTED_STR_RE = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_XML_TAG_RE = re.compile(r'<[^>]{1,120}>')
_CMD_TAG_RE = re.compile(r'<command-name>\s*/?([A-Za-z0-9][A-Za-z0-9._-]{1,40})\s*</command-name>', re.I)
_SLASH_CMD_RE = re.compile(r'(?:^|\n)\s*/([a-z][a-z0-9_-]{2,32})(?:\s|$)')
_PATH_TOKEN_RE = re.compile(r'(?:~|/)[\w./-]+')
_HEX_OR_UUID_RE = re.compile(r'^(?:[0-9a-f]{7,}|[0-9a-f]{8}-[0-9a-f-]{8,}|\d+)$', re.I)
_TOKEN_RE = re.compile(r'[A-Za-z][A-Za-z0-9_+.-]{1,35}')
_CAMEL_SPLIT_RE = re.compile(r'([a-z0-9])([A-Z])')
_SHELL_SPLIT_RE = re.compile(r'\s*(?:&&|\|\||;|\||\n)\s*')
_ENV_ASSIGN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
_JUNIE_SKILL_RE = re.compile(r'^###\s+Read\s+skill\s+([A-Za-z0-9][A-Za-z0-9._-]*)', re.I)
_JUNIE_RAN_RE = re.compile(r'^###\s+Ran\s+(.+)$')
_JUNIE_FILE_RE = re.compile(r'^###\s+(?:Read|Edited|Created|Wrote|Deleted|Opened)\s+(.+)$')
_JUNIE_SEARCH_RE = re.compile(r'^###\s+Searched\s+(.+)$')
_TRAILING_RANGE_RE = re.compile(r'\s+\[\d+(?:-\d+)?\]\s*$')
_MCP_TOOL_RE = re.compile(r'^mcp__([A-Za-z0-9_-]+?)__([A-Za-z0-9_-]+)$')

# Filesystem top-level dirs that look like `/cmd` at line start
_FS_ROOT_DIRS: frozenset[str] = frozenset({
    'bin', 'boot', 'dev', 'etc', 'home', 'lib', 'lib64', 'media', 'mnt',
    'opt', 'proc', 'root', 'run', 'sbin', 'srv', 'sys', 'tmp', 'usr', 'var',
})


# ── Data models ───────────────────────────────────────────────────────────────


@dataclass
class SessionSignals:
    """Structured workflow signals extracted from a single coding-agent session."""

    session_id: str
    task_name: str = ''
    project_dir: str = ''
    user_turns: list[str] = field(default_factory=list)
    assistant_text: str = ''
    commands: Counter[str] = field(default_factory=Counter)
    file_exts: Counter[str] = field(default_factory=Counter)
    file_names: Counter[str] = field(default_factory=Counter)
    explicit_skills: list[str] = field(default_factory=list)
    explicit_commands: list[str] = field(default_factory=list)
    mcp_domains: Counter[str] = field(default_factory=Counter)


@dataclass
class ArtifactSpec:
    """Dynamic definition of an installed skill or command."""

    id: str
    kind: str  # 'skill' | 'command'
    name: str
    description: str
    triggers_text: str = ''
    path: Path | None = None
    weights: dict[str, float] = field(default_factory=dict)
    aliases: frozenset[str] = field(default_factory=frozenset)


@dataclass
class ArtifactCatalog:
    """Loaded skills & commands with precomputed TF-IDF vectors."""

    home: Path
    artifacts: list[ArtifactSpec] = field(default_factory=list)
    by_id: dict[str, ArtifactSpec] = field(default_factory=dict)
    idf: dict[str, float] = field(default_factory=dict)
    vectors: dict[str, dict[str, float]] = field(default_factory=dict)
    inverted: dict[str, list[str]] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.artifacts


# ── Tokenization & text cleaning ──────────────────────────────────────────────


def _split_camel(text: str) -> str:
    return _CAMEL_SPLIT_RE.sub(r'\1 \2', text)


def _clean_text(text: str) -> str:
    if not text:
        return ''
    text = _XML_BLOCK_RE.sub(' ', text)
    text = _URL_RE.sub(' ', text)
    text = _XML_TAG_RE.sub(' ', text)
    # Replace long filesystem paths with just their basename so /home/anon/Projects/... doesn't spam tokens
    def _keep_basename(m: re.Match[str]) -> str:
        raw = m.group(0).rstrip('.,;:')
        base = Path(raw).name
        return f" {base} " if base and len(base) <= 40 else ' '

    text = _PATH_TOKEN_RE.sub(_keep_basename, text)
    return text


def tokenize(text: str, *, include_bigrams: bool = True, split_camel: bool = False) -> list[str]:
    """Extract normalized domain tokens (unigrams and optionally adjacent bigrams)."""
    cleaned = _clean_text(text)
    if not cleaned:
        return []
    if split_camel:
        cleaned = _split_camel(cleaned)
    raw_words: list[str] = []
    for match in _TOKEN_RE.finditer(cleaned):
        tok = match.group(0).strip('._+-').lower()
        if len(tok) < 2:
            continue
        if _HEX_OR_UUID_RE.match(tok):
            continue
        # Split hyphenated/dotted compounds into parts too (e.g. rate-limiting -> rate, limiting)
        if '-' in tok or '.' in tok or '_' in tok:
            parts = [p for p in re.split(r'[-._]+', tok) if len(p) >= 2 and not _HEX_OR_UUID_RE.match(p)]
            # Keep meaningful dotted extensions/names like kamailio.cfg -> kamailio, cfg
            for p in parts:
                if p not in STOPWORDS:
                    raw_words.append(p)
        else:
            if tok not in STOPWORDS:
                raw_words.append(tok)

    if not include_bigrams or len(raw_words) < 2:
        return raw_words

    out = list(raw_words)
    for i in range(len(raw_words) - 1):
        a, b = raw_words[i], raw_words[i + 1]
        if a != b:
            out.append(f"{a} {b}")
    return out


def _normalize_plurals(term_counts: Counter[str], vocab: set[str]) -> Counter[str]:
    """Fold simple trailing-s plurals only when the singular form already exists in vocab."""
    if not term_counts:
        return term_counts
    out: Counter[str] = Counter()
    for term, val in term_counts.items():
        if ' ' not in term and len(term) > 4 and term.endswith('s') and not term.endswith(('ss', 'us', 'is')):
            sing = term[:-1]
            if sing in vocab:
                out[sing] += val
                continue
        out[term] += val
    return out


# ── Shell command & file path signal extraction ───────────────────────────────


def extract_cli_commands(cmd_str: str) -> list[str]:
    """Extract meaningful CLI tool names (and subcommands) from a shell snippet."""
    if not cmd_str:
        return []
    # Strip heredoc bodies and quoted strings so embedded code/regexes aren't parsed as commands
    sanitized = _HEREDOC_RE.sub(' ', cmd_str)
    # Truncate unclosed heredocs (e.g. truncated single-line Junie headings like `python3 - <<'EOF'`)
    heredoc_pos = sanitized.find('<<')
    if heredoc_pos != -1:
        sanitized = sanitized[:heredoc_pos]
    sanitized = _QUOTED_STR_RE.sub(' ', sanitized)

    found: list[str] = []
    for segment in _SHELL_SPLIT_RE.split(sanitized):
        seg = segment.strip()
        if not seg or seg.startswith('#'):
            continue
        # Strip leading subshell parens / braces
        seg = seg.lstrip('({').strip()
        parts = seg.split()
        idx = 0
        skip_segment = False
        while idx < len(parts):
            tok = parts[idx].strip('\'"')
            low = tok.lower()
            if low in SHELL_CLAUSE_HEADERS:
                skip_segment = True
                break
            if low in SHELL_PREFIX_KEYWORDS:
                idx += 1
                continue
            if _ENV_ASSIGN_RE.match(tok):
                idx += 1
                continue
            base = Path(tok).name.lower() if '/' in tok else low
            if base in SHELL_WRAPPER_CMDS:
                idx += 1
                # Skip short flags belonging to wrapper (e.g. env -C /dir)
                while idx < len(parts) and parts[idx].startswith('-'):
                    flag = parts[idx]
                    idx += 1
                    if flag in ('-C', '-u', '-n', '-s') and idx < len(parts):
                        idx += 1
                continue
            break
        if skip_segment or idx >= len(parts):
            continue
        raw_cmd = parts[idx].strip('\'"`;(){}')
        if not raw_cmd or raw_cmd.startswith(('$', '-', '>', '<', '&', '|')):
            continue
        exe = Path(raw_cmd).name.lower()
        if not re.match(r'^[a-z][a-z0-9.-]{1,30}$', exe):
            continue
        if exe in SHELL_NOISE_CMDS or exe in STOPWORDS:
            continue

        # Look for first non-flag subcommand on known multi-command CLIs
        subcmd: str | None = None
        if exe in SUBCOMMAND_CLIS:
            j = idx + 1
            while j < len(parts) and j < idx + 6:
                arg = parts[j].strip('\'"')
                if arg.startswith('-'):
                    # Skip option argument for common global flags like git -C <dir>
                    if arg in ('-C', '-c', '-f', '-n', '-p', '--namespace', '--context', '--project'):
                        j += 2
                    else:
                        j += 1
                    continue
                if re.match(r'^[a-z][a-z0-9_-]{1,24}$', arg):
                    subcmd = arg
                break

        if exe == 'git':
            if subcmd and subcmd not in GIT_NOISE_SUBCMDS:
                found.append(f"git {subcmd}")
        else:
            found.append(exe)
            if subcmd:
                found.append(f"{exe} {subcmd}")
    return found


def _record_path_signal(raw_path: str, file_exts: Counter[str], file_names: Counter[str]) -> None:
    cleaned = _TRAILING_RANGE_RE.sub('', raw_path.strip()).strip('\'"`(),')
    if not cleaned:
        return
    # Take first whitespace token if description follows
    first = cleaned.split()[0]
    p = Path(first)
    name_low = p.name.lower()
    if not name_low or len(name_low) > 80:
        return
    if name_low in NOTABLE_FILENAMES:
        file_names[name_low] += 1
    # Check double suffix like .pkr.hcl first
    suffixes = [s.lower() for s in p.suffixes[-2:]]
    if len(suffixes) == 2 and ''.join(suffixes) in EXT_SEMANTIC_TOKENS:
        file_exts[''.join(suffixes)] += 1
        return
    ext = p.suffix.lower()
    if ext and len(ext) <= 10 and re.match(r'^\.[a-z0-9]+$', ext) and ext not in NOISE_FILE_EXTS:
        file_exts[ext] += 1


def _detect_slash_commands(text: str, explicit_commands: list[str]) -> None:
    for m in _CMD_TAG_RE.finditer(text):
        cmd = m.group(1).lower()
        if cmd not in BUILTIN_SLASH_CMDS and cmd not in explicit_commands:
            explicit_commands.append(cmd)
    for m in _SLASH_CMD_RE.finditer(text):
        cmd = m.group(1).lower()
        if cmd not in _FS_ROOT_DIRS and cmd not in BUILTIN_SLASH_CMDS and cmd not in explicit_commands:
            explicit_commands.append(cmd)


# ── Backend-specific structured signal extractors ─────────────────────────────


def extract_junie_signals(row: Any, *, max_bytes: int = MAX_JUNIE_SCAN_BYTES) -> SessionSignals:
    """Extract structured signals from a Junie transcript.md, skipping tool stdout & Thinking."""
    sig = SessionSignals(
        session_id=row.session_id,
        task_name=row.task_name or '',
        project_dir=row.project_dir or '',
    )
    if sig.task_name:
        _detect_slash_commands(sig.task_name, sig.explicit_commands)

    tpath = (row.path / 'transcript.md') if row.path else None
    if not tpath or not tpath.is_file():
        return sig

    section = 'none'
    in_fence = False
    user_buf: list[str] = []
    user_turn_len = 0
    total_user_len = 0
    asst_buf: list[str] = []
    asst_len = 0
    bytes_read = 0

    def _flush_user() -> None:
        nonlocal user_buf, user_turn_len
        if user_buf:
            turn = '\n'.join(user_buf).strip()
            if turn:
                sig.user_turns.append(turn)
                _detect_slash_commands(turn, sig.explicit_commands)
            user_buf = []
            user_turn_len = 0

    try:
        with tpath.open('r', encoding='utf-8', errors='replace') as fh:
            for line in fh:
                bytes_read += len(line)
                if bytes_read > max_bytes:
                    break
                stripped = line.strip()

                # Track fenced code blocks so tool stdout (cat guidelines, diffs, logs) is ignored
                if stripped.startswith('```'):
                    in_fence = not in_fence
                    continue
                if in_fence:
                    continue

                if line.startswith('## '):
                    heading = stripped[3:].strip().lower()
                    if section == 'user':
                        _flush_user()
                    if heading in ('user', 'follow-up', 'followup'):
                        section = 'user'
                    elif heading in ('task result', 'junie', 'answer', 'response'):
                        section = 'assistant'
                    elif heading in ('thinking', 'model switch', 'error', 'system'):
                        section = 'ignore'
                    # Other H2 lines inside assistant answers keep section='assistant'
                    continue

                if line.startswith('### '):
                    m_skill = _JUNIE_SKILL_RE.match(stripped)
                    if m_skill:
                        sname = m_skill.group(1)
                        if sname not in sig.explicit_skills:
                            sig.explicit_skills.append(sname)
                        continue
                    m_ran = _JUNIE_RAN_RE.match(stripped)
                    if m_ran:
                        for c in extract_cli_commands(m_ran.group(1)):
                            sig.commands[c] += 1
                        continue
                    m_file = _JUNIE_FILE_RE.match(stripped)
                    if m_file:
                        _record_path_signal(m_file.group(1), sig.file_exts, sig.file_names)
                        continue
                    m_search = _JUNIE_SEARCH_RE.match(stripped)
                    if m_search:
                        _record_path_signal(m_search.group(1), sig.file_exts, sig.file_names)
                        continue

                if section == 'user' and stripped:
                    if total_user_len < MAX_USER_TEXT_CHARS and user_turn_len < MAX_USER_TURN_CHARS:
                        chunk = stripped[: MAX_USER_TURN_CHARS - user_turn_len]
                        user_buf.append(chunk)
                        user_turn_len += len(chunk)
                        total_user_len += len(chunk)
                elif section == 'assistant' and stripped:
                    if asst_len < MAX_ASSISTANT_TEXT_CHARS:
                        chunk = stripped[: MAX_ASSISTANT_TEXT_CHARS - asst_len]
                        asst_buf.append(chunk)
                        asst_len += len(chunk)
    except OSError:
        return sig

    _flush_user()
    sig.assistant_text = '\n'.join(asst_buf)
    return sig


def _claude_plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text']
        return '\n'.join(p for p in parts if p)
    return ''


def _extract_mcp_domain(tool_name: str) -> str | None:
    m = _MCP_TOOL_RE.match(tool_name)
    if not m:
        return None
    server = m.group(1).lower()
    # e.g. claude_ai_Notion -> notion
    parts = [p for p in re.split(r'[_-]+', server) if p not in ('claude', 'ai', 'mcp', 'server')]
    return parts[-1] if parts else server


def extract_claude_signals(row: Any, *, max_bytes: int = MAX_CLAUDE_SCAN_BYTES) -> SessionSignals:
    """Extract structured signals from a Claude Code JSONL session, including tool_use records."""
    sig = SessionSignals(
        session_id=row.session_id,
        task_name=row.task_name or '',
        project_dir=row.project_dir or '',
    )
    if sig.task_name:
        _detect_slash_commands(sig.task_name, sig.explicit_commands)

    path = row.path
    if not path or not path.is_file():
        return sig

    total_user_len = 0
    asst_buf: list[str] = []
    asst_len = 0
    bytes_read = 0

    try:
        with path.open('r', encoding='utf-8', errors='replace') as fh:
            for line in fh:
                bytes_read += len(line)
                if bytes_read > max_bytes:
                    break
                if '"user"' not in line and '"assistant"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rtype = obj.get('type')
                if rtype not in ('user', 'assistant') or obj.get('isMeta') or obj.get('isSidechain'):
                    continue
                content = (obj.get('message') or {}).get('content')
                if rtype == 'user':
                    text = _claude_plain_text(content).strip()
                    if not text:
                        continue
                    _detect_slash_commands(text, sig.explicit_commands)
                    cleaned = _XML_BLOCK_RE.sub('', text).strip()
                    if cleaned and total_user_len < MAX_USER_TEXT_CHARS:
                        chunk = cleaned[: min(MAX_USER_TURN_CHARS, MAX_USER_TEXT_CHARS - total_user_len)]
                        sig.user_turns.append(chunk)
                        total_user_len += len(chunk)
                else:
                    if isinstance(content, str):
                        if asst_len < MAX_ASSISTANT_TEXT_CHARS:
                            chunk = content.strip()[: MAX_ASSISTANT_TEXT_CHARS - asst_len]
                            if chunk:
                                asst_buf.append(chunk)
                                asst_len += len(chunk)
                    elif isinstance(content, list):
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            btype = block.get('type')
                            if btype == 'text' and asst_len < MAX_ASSISTANT_TEXT_CHARS:
                                chunk = str(block.get('text', '')).strip()[: MAX_ASSISTANT_TEXT_CHARS - asst_len]
                                if chunk:
                                    asst_buf.append(chunk)
                                    asst_len += len(chunk)
                            elif btype == 'tool_use':
                                tname = str(block.get('name', ''))
                                inp = block.get('input')
                                if not isinstance(inp, dict):
                                    continue
                                if tname == 'Bash':
                                    for c in extract_cli_commands(str(inp.get('command', ''))):
                                        sig.commands[c] += 1
                                elif tname in ('Read', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
                                    fp = inp.get('file_path') or inp.get('notebook_path')
                                    if isinstance(fp, str):
                                        _record_path_signal(fp, sig.file_exts, sig.file_names)
                                elif tname == 'Skill':
                                    sname = inp.get('skill')
                                    if isinstance(sname, str) and sname and sname not in sig.explicit_skills:
                                        sig.explicit_skills.append(sname)
                                elif tname.startswith('mcp__'):
                                    dom = _extract_mcp_domain(tname)
                                    if dom:
                                        sig.mcp_domains[dom] += 1
    except OSError:
        return sig

    sig.assistant_text = '\n'.join(asst_buf)
    return sig


def extract_signals(row: Any) -> SessionSignals:
    """Dispatch signal extraction based on SessionRow.agent."""
    if getattr(row, 'agent', 'junie') == 'claude':
        return extract_claude_signals(row)
    return extract_junie_signals(row)


# ── Dynamic skill & command catalog loading ───────────────────────────────────


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Minimal pure-stdlib YAML frontmatter parser (handles single-line and block scalars)."""
    if not text.startswith('---\n') and not text.startswith('---\r\n'):
        return {}, text
    lines = text.splitlines()
    end_idx: int | None = None
    for i in range(1, min(len(lines), 120)):
        if lines[i].strip() == '---':
            end_idx = i
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, str] = {}
    i = 1
    while i < end_idx:
        line = lines[i]
        if not line.strip() or line.lstrip().startswith('#'):
            i += 1
            continue
        if ':' in line and not line[0].isspace():
            key, rest = line.split(':', 1)
            key = key.strip().lower()
            val = rest.strip()
            if val in ('|', '>', '|-', '>-', '|+', '>+'):
                block: list[str] = []
                i += 1
                while i < end_idx and (not lines[i].strip() or lines[i][0].isspace()):
                    block.append(lines[i].strip())
                    i += 1
                meta[key] = ' '.join(b for b in block if b)
                continue
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            meta[key] = val
        i += 1
    body = '\n'.join(lines[end_idx + 1 :])
    return meta, body


def _extract_triggers_section(body: str) -> str:
    """Pull compact bullet lines under a '## Triggers' or '## When to Use' heading if present."""
    lines = body.splitlines()[:80]
    capturing = False
    out: list[str] = []
    for line in lines:
        low = line.strip().lower()
        if line.startswith('## '):
            if any(k in low for k in ('trigger', 'when to use', 'activate when')):
                capturing = True
                continue
            if capturing:
                break
        elif capturing:
            if low.startswith('**don\'t use') or low.startswith('don\'t use'):
                break
            if line.strip():
                out.append(line.strip())
    return '\n'.join(out[:25])


def _artifact_term_weights(name: str, description: str, triggers: str) -> tuple[dict[str, float], frozenset[str]]:
    weights: dict[str, float] = defaultdict(float)
    aliases: set[str] = {name.lower()}

    # Name segments (e.g. dev-kamailio-platform-manage -> kamailio; threatModel -> threat, model)
    name_tokens = tokenize(name, include_bigrams=True, split_camel=True)
    for tok in name_tokens:
        parts = tok.split()
        if any(p in SKILL_NAME_NOISE for p in parts):
            continue
        if len(parts) == 1:
            aliases.add(tok)
            weights[tok] += 3.0
        else:
            weights[tok] += 3.5

    for tok in tokenize(description, include_bigrams=True):
        weights[tok] += 1.8 if ' ' in tok else 1.2

    if triggers:
        for tok in tokenize(triggers, include_bigrams=True):
            weights[tok] += 2.2 if ' ' in tok else 1.5

    return dict(weights), frozenset(aliases)


def load_artifact_catalog(home: Path) -> ArtifactCatalog:
    """Dynamically load installed skills and commands from ``<home>/skills`` and ``<home>/commands``."""
    catalog = ArtifactCatalog(home=home)
    artifacts: list[ArtifactSpec] = []

    skills_dir = home / 'skills'
    if skills_dir.is_dir():
        for child in sorted(skills_dir.iterdir()):
            if child.name.startswith('.') or not child.is_dir():
                continue
            skill_md = child / 'SKILL.md'
            if not skill_md.is_file():
                continue
            try:
                raw = skill_md.read_text(encoding='utf-8', errors='replace')[:8192]
            except OSError:
                continue
            meta, body = _parse_frontmatter(raw)
            name = meta.get('name') or child.name
            desc = meta.get('description') or ''
            triggers = _extract_triggers_section(body)
            weights, aliases = _artifact_term_weights(name, desc, triggers)
            artifacts.append(
                ArtifactSpec(
                    id=child.name,
                    kind='skill',
                    name=name,
                    description=desc,
                    triggers_text=triggers,
                    path=skill_md,
                    weights=weights,
                    aliases=aliases | {child.name.lower()},
                )
            )

    commands_dir = home / 'commands'
    if commands_dir.is_dir():
        for cmd_file in sorted(commands_dir.glob('*.md')):
            if cmd_file.name.startswith('.'):
                continue
            try:
                raw = cmd_file.read_text(encoding='utf-8', errors='replace')[:4096]
            except OSError:
                continue
            meta, _body = _parse_frontmatter(raw)
            stem = cmd_file.stem
            desc = meta.get('description') or ''
            weights, aliases = _artifact_term_weights(stem, desc, '')
            # Boost exact command stem
            weights[stem.lower()] = weights.get(stem.lower(), 0.0) + 4.0
            artifacts.append(
                ArtifactSpec(
                    id=stem,
                    kind='command',
                    name=stem,
                    description=desc,
                    path=cmd_file,
                    weights=weights,
                    aliases=aliases | {stem.lower()},
                )
            )

    if not artifacts:
        return catalog

    # Compute catalog IDF & L2-normalized TF-IDF vectors for every artifact
    n_docs = len(artifacts)
    df: Counter[str] = Counter()
    for art in artifacts:
        for term in art.weights:
            df[term] += 1

    idf: dict[str, float] = {
        term: math.log((n_docs + 1.0) / (freq + 1.0)) + 1.0
        for term, freq in df.items()
    }

    inverted: dict[str, list[str]] = defaultdict(list)
    vectors: dict[str, dict[str, float]] = {}
    for art in artifacts:
        vec = {term: math.log1p(w) * idf[term] for term, w in art.weights.items()}
        norm = math.sqrt(sum(v * v for v in vec.values()))
        if norm > 0.0:
            vec = {t: v / norm for t, v in vec.items()}
            for t in vec:
                inverted[t].append(art.id)
        vectors[art.id] = vec
        catalog.by_id[art.id] = art

    catalog.artifacts = artifacts
    catalog.idf = idf
    catalog.vectors = vectors
    catalog.inverted = dict(inverted)
    return catalog


# ── Session feature weighting & known-artifact matching ───────────────────────


def session_term_weights(sig: SessionSignals) -> Counter[str]:
    """Build weighted unigram+bigram+tool+file feature counts for one session."""
    weights: Counter[str] = Counter()

    def _add_text(text: str, base_weight: float, bigram_mult: float = 1.35) -> None:
        if not text:
            return
        for tok in tokenize(text, include_bigrams=True):
            weights[tok] += base_weight * (bigram_mult if ' ' in tok else 1.0)

    _add_text(sig.task_name, 3.0)
    for turn in sig.user_turns:
        _add_text(turn, 2.5)
    _add_text(sig.assistant_text, 0.35)

    for cmd, count in sig.commands.items():
        # Sublinear cap per command so 50 `pytest` calls don't dwarf everything
        boost = 2.5 * math.log1p(count)
        weights[cmd] += boost
        if ' ' in cmd:
            exe = cmd.split()[0]
            if exe != 'git':
                weights[exe] += boost * 0.5

    for fname, count in sig.file_names.items():
        boost = 2.0 * math.log1p(count)
        for tok in NOTABLE_FILENAMES.get(fname, ()):
            weights[tok] += boost

    for ext, count in sig.file_exts.items():
        boost = 1.6 * math.log1p(count)
        mapped = EXT_SEMANTIC_TOKENS.get(ext)
        if mapped:
            for tok in mapped:
                weights[tok] += boost
        else:
            # Keep rare extension token (strip dot) for clustering discovery
            weights[ext.lstrip('.')] += boost * 0.7

    for dom, count in sig.mcp_domains.items():
        weights[dom] += 3.0 * math.log1p(count)

    return weights


def match_session_to_catalog(
    sig: SessionSignals,
    catalog: ArtifactCatalog,
    *,
    threshold: float = DEFAULT_MATCH_THRESHOLD,
    max_matches: int = 2,
) -> list[tuple[str, float, bool, list[str]]]:
    """
    Match one session against the dynamic artifact catalog.

    Returns list of ``(artifact_id, score, is_explicit, matched_terms)`` sorted by score desc.
    """
    if catalog.empty:
        return []

    explicit_hits: dict[str, tuple[float, list[str]]] = {}
    for sname in sig.explicit_skills:
        if sname in catalog.by_id:
            explicit_hits[sname] = (1.0, [f"skill:{sname}"])
    for cname in sig.explicit_commands:
        if cname in catalog.by_id and catalog.by_id[cname].kind == 'command':
            explicit_hits[cname] = (1.0, [f"/{cname}"])

    raw_weights = session_term_weights(sig)
    if not raw_weights:
        return [(aid, sc, True, terms) for aid, (sc, terms) in explicit_hits.items()]

    # Project session weights into the catalog IDF space
    svec: dict[str, float] = {}
    for term, w in raw_weights.items():
        idf = catalog.idf.get(term)
        if idf is not None:
            svec[term] = math.log1p(w) * idf

    snorm = math.sqrt(sum(v * v for v in svec.values()))
    semantic_scores: list[tuple[str, float, list[str]]] = []
    if snorm > 0.0:
        svec = {t: v / snorm for t, v in svec.items()}
        candidate_ids: set[str] = set()
        for t in svec:
            candidate_ids.update(catalog.inverted.get(t, ()))

        for aid in candidate_ids:
            if aid in explicit_hits:
                continue
            avec = catalog.vectors[aid]
            dot = 0.0
            contrib: list[tuple[float, str]] = []
            for t, sv in svec.items():
                av = avec.get(t)
                if av is not None:
                    prod = sv * av
                    dot += prod
                    contrib.append((prod, t))
            if dot >= threshold and contrib:
                contrib.sort(reverse=True)
                # Require either >= 2 overlapping terms or 1 very distinctive high-IDF term (bigram or rare unigram)
                top_term = contrib[0][1]
                distinctive = len(contrib) >= 2 or ' ' in top_term or catalog.idf.get(top_term, 0.0) >= 3.2
                if distinctive:
                    semantic_scores.append((aid, dot, [t for _, t in contrib[:5]]))

    semantic_scores.sort(key=lambda x: (-x[1], x[0]))

    results: list[tuple[str, float, bool, list[str]]] = [
        (aid, sc, True, terms) for aid, (sc, terms) in sorted(explicit_hits.items())
    ]

    if semantic_scores:
        best_sem = semantic_scores[0][1]
        slots = max(0, max_matches - len(results))
        for aid, sc, terms in semantic_scores[: max(slots, 1 if not results else 0)]:
            if results and not explicit_hits and sc < best_sem * 0.72:
                break
            results.append((aid, sc, False, terms))

    results.sort(key=lambda x: (-x[1], x[0]))
    return results


def resolve_tag_filter(tag: str, catalog: ArtifactCatalog) -> set[str]:
    """Resolve a user-provided ``--tag`` string to matching artifact IDs (or ``{'other'}``)."""
    t = tag.strip().lower()
    if t == 'other':
        return {'other'}
    if not t:
        return set()
    if t in catalog.by_id:
        return {t}
    # Match against aliases or hyphen-delimited segments (e.g. 'kamailio' -> 'dev-kamailio-platform-manage')
    matched: set[str] = set()
    for art in catalog.artifacts:
        if t in art.aliases or t in art.id.lower() or t in art.name.lower():
            matched.add(art.id)
    return matched


# ── Local TF-IDF / n-gram agglomerative clustering for novel discovery ────────


def _cosine_sparse(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b[k] for k, v in a.items() if k in b)


def _normalize_vec(vec: dict[str, float]) -> dict[str, float]:
    norm = math.sqrt(sum(v * v for v in vec.values()))
    if norm <= 0.0:
        return {}
    return {k: v / norm for k, v in vec.items()}


def _dedupe_keywords(ranked_terms: list[tuple[float, str]], limit: int = 8) -> list[str]:
    """Pick top distinctive terms, preferring bigrams over already-covered single words."""
    chosen: list[str] = []
    covered_words: set[str] = set()
    # First pass: prefer high-scoring bigrams and unigrams not shadowed by an already chosen bigram
    for _w, term in ranked_terms:
        if len(chosen) >= limit:
            break
        if ' ' in term:
            parts = term.split()
            if all(p in covered_words for p in parts):
                continue
            chosen.append(term)
            covered_words.update(parts)
        else:
            if term in covered_words:
                continue
            chosen.append(term)
            covered_words.add(term)
    return chosen


def _slug_from_keywords(keywords: list[str], fallback_idx: int) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    for kw in keywords:
        for tok in kw.split():
            clean = re.sub(r'[^a-z0-9]+', '', tok.lower())
            if clean and clean not in seen and len(clean) >= 2:
                seen.add(clean)
                parts.append(clean)
                if len(parts) >= 3:
                    break
        if len(parts) >= 3:
            break
    if not parts:
        return f"workflow-{fallback_idx}"
    return '-'.join(parts)


def discover_clusters(
    rows_and_signals: list[tuple[Any, SessionSignals]],
    *,
    threshold: float = DEFAULT_CLUSTER_THRESHOLD,
    min_cluster_size: int = DEFAULT_MIN_CLUSTER_SIZE,
) -> list[dict[str, Any]]:
    """
    Cluster unmatched sessions locally using sparse TF-IDF (unigrams + bigrams +
    CLI/file signals) and deterministic centroid-linkage agglomerative clustering.
    """
    n_docs = len(rows_and_signals)
    if n_docs < max(2, min_cluster_size):
        return []

    raw_docs: list[Counter[str]] = [session_term_weights(sig) for _, sig in rows_and_signals]

    # Fold simple plurals only when the singular already appears across the pool
    vocab_all: set[str] = set()
    for d in raw_docs:
        vocab_all.update(d.keys())
    raw_docs = [_normalize_plurals(d, vocab_all) for d in raw_docs]

    # Document frequency across the unmatched pool
    df: Counter[str] = Counter()
    for d in raw_docs:
        for term in d:
            df[term] += 1

    # Drop single-doc terms (cannot contribute to similarity) and corpus-wide chatter
    max_df = max(2, int(n_docs * 0.65)) if n_docs >= 6 else n_docs
    idf: dict[str, float] = {}
    for term, freq in df.items():
        if freq < 2 or freq > max_df:
            continue
        idf[term] = math.log((n_docs + 1.0) / (freq + 1.0)) + 1.0

    # Build L2-normalized TF-IDF vector per session
    doc_vecs: list[dict[str, float]] = []
    for d in raw_docs:
        vec = {t: math.log1p(w) * idf[t] for t, w in d.items() if t in idf}
        doc_vecs.append(_normalize_vec(vec))

    # Active cluster state: cluster_id -> members, unnormalized sum vector, L2 centroid
    active: set[int] = {i for i, v in enumerate(doc_vecs) if v}
    members: dict[int, list[int]] = {i: [i] for i in active}
    sum_vecs: dict[int, dict[str, float]] = {i: dict(doc_vecs[i]) for i in active}
    centroids: dict[int, dict[str, float]] = {i: dict(doc_vecs[i]) for i in active}

    # Inverted index over active centroids for sparse candidate discovery
    inv: dict[str, set[int]] = defaultdict(set)
    for cid in active:
        for t in centroids[cid]:
            inv[t].add(cid)

    # Initial candidate merge pairs
    heap: list[tuple[float, int, int]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for cids in inv.values():
        c_list = sorted(cids)
        for i in range(len(c_list)):
            a = c_list[i]
            for j in range(i + 1, len(c_list)):
                b = c_list[j]
                pair = (a, b)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                sim = _cosine_sparse(centroids[a], centroids[b])
                if sim >= threshold:
                    heapq.heappush(heap, (-sim, a, b))

    next_cid = n_docs
    while heap:
        neg_sim, a, b = heapq.heappop(heap)
        if a not in active or b not in active:
            continue
        # Verify exact current centroid similarity (lazy invalidation)
        sim = _cosine_sparse(centroids[a], centroids[b])
        if sim < threshold:
            continue
        # Guard against chaining: ensure merged centroid keeps coherence with both sub-centroids
        merged_sum: dict[str, float] = dict(sum_vecs[a])
        for t, v in sum_vecs[b].items():
            merged_sum[t] = merged_sum.get(t, 0.0) + v
        merged_centroid = _normalize_vec(merged_sum)

        # Require both halves to stay reasonably aligned with the merged centroid
        if (
            _cosine_sparse(centroids[a], merged_centroid) < threshold * 0.85
            or _cosine_sparse(centroids[b], merged_centroid) < threshold * 0.85
        ):
            continue

        # Commit merge
        for old in (a, b):
            active.remove(old)
            for t in centroids[old]:
                inv[t].discard(old)

        new_id = next_cid
        next_cid += 1
        active.add(new_id)
        members[new_id] = members[a] + members[b]
        sum_vecs[new_id] = merged_sum
        centroids[new_id] = merged_centroid

        # Find sparse neighbors of the new cluster
        neighbors: set[int] = set()
        for t in merged_centroid:
            neighbors.update(inv.get(t, ()))
            inv[t].add(new_id)

        for nb in sorted(neighbors):
            if nb == new_id or nb not in active:
                continue
            nsim = _cosine_sparse(merged_centroid, centroids[nb])
            if nsim >= threshold:
                lo, hi = (nb, new_id) if nb < new_id else (new_id, nb)
                heapq.heappush(heap, (-nsim, lo, hi))

    # Build candidate dicts for clusters meeting min_cluster_size
    clusters: list[dict[str, Any]] = []
    used_slugs: set[str] = set()
    # Deterministic ordering before slug assignment: largest count, then highest cohesion
    qualified: list[tuple[int, float, int]] = []
    for cid in sorted(active):
        m_idxs = members[cid]
        if len(m_idxs) < min_cluster_size:
            continue
        cent = centroids[cid]
        cohesion = sum(_cosine_sparse(doc_vecs[i], cent) for i in m_idxs) / len(m_idxs)
        qualified.append((len(m_idxs), cohesion, cid))

    qualified.sort(key=lambda x: (-x[0], -x[1], x[2]))

    for rank_idx, (count, cohesion, cid) in enumerate(qualified, 1):
        m_idxs = members[cid]
        cent = centroids[cid]
        ranked_terms = sorted(((w, t) for t, w in cent.items()), reverse=True)
        keywords = _dedupe_keywords(ranked_terms, limit=8)

        base_slug = _slug_from_keywords(keywords, rank_idx)
        slug = base_slug
        suffix = 2
        while slug in used_slugs:
            slug = f"{base_slug}-{suffix}"
            suffix += 1
        used_slugs.add(slug)

        cmd_agg: Counter[str] = Counter()
        file_agg: Counter[str] = Counter()
        scored_examples: list[tuple[float, int, Any]] = []
        for idx in m_idxs:
            row, sig = rows_and_signals[idx]
            cmd_agg.update(sig.commands)
            file_agg.update(sig.file_names)
            file_agg.update(sig.file_exts)
            sim = _cosine_sparse(doc_vecs[idx], cent)
            scored_examples.append((sim, row.sort_ts, row))

        # Order examples by centrality (similarity to centroid), tie-breaking by recency
        scored_examples.sort(key=lambda x: (-x[0], -x[1]))
        examples = [
            {
                'sessionId': r.session_id,
                'taskName': r.task_name,
                'projectDir': r.project_dir,
                'when': r.when(),
                'score': round(sc, 3),
            }
            for sc, _ts, r in scored_examples[:5]
        ]

        clusters.append({
            'id': f"cluster-{slug}",
            'kind': 'either',
            'source': 'discovered',
            'suggested_name': slug,
            'count': count,
            'cohesion': round(cohesion, 3),
            'keywords': keywords,
            'top_commands': [c for c, _ in cmd_agg.most_common(5)],
            'top_files': [f for f, _ in file_agg.most_common(5)],
            'examples': examples,
        })

    return clusters


# ── Unified mining pipeline ───────────────────────────────────────────────────


def mine_sessions(
    rows: Iterable[Any],
    catalog: ArtifactCatalog,
    *,
    mode: str = 'all',
    match_threshold: float = DEFAULT_MATCH_THRESHOLD,
    cluster_threshold: float = DEFAULT_CLUSTER_THRESHOLD,
    min_cluster_size: int = DEFAULT_MIN_CLUSTER_SIZE,
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """
    Two-stage mining pipeline:
      1. Classify sessions against the dynamic installed skill/command catalog.
      2. Cluster unmatched sessions (or all sessions if ``mode == 'discover-all'``)
         with local TF-IDF / n-gram agglomerative clustering.

    Returns ``(candidates, tags_by_session_id)``.
    """
    row_list = list(rows)
    known_buckets: dict[str, dict[str, Any]] = {}
    known_terms: dict[str, Counter[str]] = defaultdict(Counter)
    unmatched: list[tuple[Any, SessionSignals]] = []
    tags_by_sid: dict[str, list[str]] = {}

    for row in row_list:
        sig = extract_signals(row)
        matches = match_session_to_catalog(sig, catalog, threshold=match_threshold)
        if matches:
            tags_by_sid[row.session_id] = [aid for aid, _sc, _exp, _terms in matches]
            for aid, score, is_explicit, matched_terms in matches:
                art = catalog.by_id[aid]
                bucket = known_buckets.get(aid)
                if bucket is None:
                    bucket = {
                        'id': aid,
                        'kind': art.kind,
                        'source': 'known',
                        'suggested_name': art.name,
                        'count': 0,
                        'explicit_count': 0,
                        '_score_sum': 0.0,
                        'keywords': [],
                        'examples': [],
                    }
                    known_buckets[aid] = bucket
                bucket['count'] += 1
                if is_explicit:
                    bucket['explicit_count'] += 1
                bucket['_score_sum'] += score
                for mt in matched_terms:
                    known_terms[aid][mt] += 1
                if len(bucket['examples']) < 5:
                    bucket['examples'].append({
                        'sessionId': row.session_id,
                        'taskName': row.task_name,
                        'projectDir': row.project_dir,
                        'when': row.when(),
                        'score': round(score, 3),
                        'explicit': is_explicit,
                    })
        else:
            tags_by_sid[row.session_id] = ['other']
            unmatched.append((row, sig))

    known_candidates: list[dict[str, Any]] = []
    for aid, b in known_buckets.items():
        b['avg_score'] = round(b.pop('_score_sum') / b['count'], 3)
        b['keywords'] = [t for t, _ in known_terms[aid].most_common(6)]
        known_candidates.append(b)
    known_candidates.sort(key=lambda x: (-x['count'], -x['avg_score'], x['id']))

    discovered_candidates: list[dict[str, Any]] = []
    if mode in ('all', 'discover'):
        discovered_candidates = discover_clusters(
            unmatched,
            threshold=cluster_threshold,
            min_cluster_size=min_cluster_size,
        )

    if mode == 'discover':
        candidates = discovered_candidates
    elif mode == 'known':
        candidates = known_candidates
    else:
        # Surface newly discovered workflows first so they aren't buried behind existing skills
        candidates = discovered_candidates + known_candidates

    return candidates, tags_by_sid
