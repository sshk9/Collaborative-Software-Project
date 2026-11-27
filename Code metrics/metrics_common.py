"""Shared metric utilities extracted from complexity_pilot.py.

Preserves pilot repository union, committer timestamps, path exclusions,
API author filter and added/modified line semantics. Screening is unchanged.
Use aligned_month instead of calendar-month slicing in new metric scripts.
"""
import csv
import datetime as dt
import difflib
from pathlib import Path
import re
import subprocess
import sys
import time
from collections import defaultdict
from urllib.parse import quote

import requests

# Support execution from the Code metrics subdirectory.
ROOT = Path(__file__).resolve().parent
if not (ROOT / 'config.py').is_file():
    ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from config import (PRE_START, PRE_END, POST_START, POST_END,
                    COUNTRY_TO_REGION, get_relative_month_from_timestamp,
                    month_label, month_period)

PERIODS = (('pre', PRE_START.isoformat(), PRE_END.isoformat()),
           ('post', POST_START.isoformat(), POST_END.isoformat()))

API = 'https://api.github.com'
EXCLUDED = {'vendor', 'vendors', 'node_modules', '.venv', 'venv', 'dist', 'build',
            'site-packages', 'third_party', 'third-party', '__pycache__',
            'generated', 'gen', 'docs', 'examples'}


def git(*args, cwd=None, text=True, check=True):
    p = subprocess.run(['git', *map(str,args)], cwd=cwd, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=text, check=False)
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(map(str,args))}: {p.stderr.strip()[:250]}")
    return p.stdout if p.returncode == 0 else None


def api_get(session, url, params=None):
    for attempt in range(4):
        r = session.get(url, params=params, timeout=35)
        if r.status_code in (429, 502, 503, 504) and attempt < 3:
            time.sleep(2 ** attempt)
            continue
        if r.status_code == 403 and r.headers.get('X-RateLimit-Remaining') == '0':
            raise RuntimeError('GitHub API rate limit reached; rerun after reset.')
        if r.status_code == 404:
            raise RuntimeError(f'Not found or no access: {url}')
        r.raise_for_status()
        return r.json()
    raise RuntimeError('API unavailable')


def read_csv(path):
    with open(path, newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def pick(row, *names):
    lower = {k.lower().strip(): (v or '').strip() for k, v in row.items() if k}
    for name in names:
        if lower.get(name):
            return lower[name]
    return ''


def repo_matches(row):
    """Recognize full owner/repo references in manifest fields; no guessing owner."""
    for key, value in row.items():
        if not value:
            continue
        k = (key or '').lower()
        if not any(w in k for w in ('repo', 'full_name', 'remote', 'url')):
            continue
        value = str(value).strip()
        m = re.search(r'github\.com[:/]([\w.-]+/[\w.-]+)', value)
        if m:
            yield m.group(1).removesuffix('.git')
        else:
            m = re.fullmatch(r'([\w.-]+/[\w.-]+)(?:\.git)?', value)
            if m:
                yield m.group(1).removesuffix('.git')


def build_manifest_map(path):
    result = defaultdict(set)
    if not path:
        return result
    rows = read_csv(path)
    for row in rows:
        user = pick(row, 'uid', 'login', 'username', 'user', 'github_login', 'developer')
        outcome = pick(row, 'outcome', 'status', 'result').upper()
        # Only treat explicitly qualifying/used records as eligible.
        if outcome and outcome not in ('OK', 'PASS', 'PASSED', 'ELIGIBLE', 'USED', 'QUALIFIED'):
            continue
        for repo in repo_matches(row):
            if user:
                result[user.lower()].add(repo)
            else:
                # The repo owner is not necessarily the author; no implicit attribution.
                result['*'].add(repo)
    return result


def find_cached(root, name):
    root = Path(root)
    owner, repo = name.split('/', 1)
    choices = [root / f'{owner}__{repo}.git', root / owner / repo, root / f'{owner}__{repo}', root / f'{owner}_{repo}',
               root / name.replace('/', '--')]
    for p in choices:
        if p.exists() and git('rev-parse', '--git-dir', cwd=p, check=False):
            return p
    return None


def ensure_repo(name, cache, clone_if_missing):
    path = find_cached(cache, name)
    if path:
        return path
    if not clone_if_missing:
        raise RuntimeError(f'Cached clone not found for {name}. Use --clone-missing or --repos-cache mapping.')
    dest = cache / name.split('/')[0] / name.split('/')[1]
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f'  cloning {name} (can take time)...', flush=True)
    git('clone', '--quiet', '--no-checkout', f'https://github.com/{name}.git', dest)
    return dest


def commit_list(session, repo, username, start, end, max_pages):
    found = []
    truncated = False
    for page in range(1, max_pages + 1):
        items = api_get(session, f'{API}/repos/{quote(repo, safe="/")}/commits',
                        {'author': username, 'since': start + 'T00:00:00Z',
                         'until': end + 'T23:59:59Z', 'per_page': 100, 'page': page})
        if not isinstance(items, list):
            raise RuntimeError(f'Unexpected commits response for {repo}')
        found.extend(items)
        if len(items) < 100:
            break
        if page == max_pages:
            truncated = True
    # API author login matches GitHub-linked author, not guaranteed line-level authorship.
    return [(it['sha'], it['commit']['committer']['date']) for it in found], truncated


def tracked_python_files(repo_path, sha):
    names = git('diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '--diff-filter=AM', sha,
                cwd=repo_path).splitlines()
    return [p for p in names if p.endswith('.py') and not (set(Path(p).parts) & EXCLUDED)]


def source_at(repo_path, sha, path):
    # Binary bytes decoded safely; invalid encodings will generally fail AST parse.
    data = git('show', f'{sha}:{path}', cwd=repo_path, text=False, check=False)
    return data.decode('utf-8-sig', 'replace') if data is not None else None


def changed_new_lines(before, after):
    a = before.splitlines()
    b = after.splitlines()
    lines = set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag in ('insert', 'replace'):
            lines.update(range(j1+1, j2+1))
        # Pure deletions are excluded from this pilot (no current code to score).
    return lines


def write_rows(path, rows, fields):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def aligned_month(stamp):
    """Return the shared period, month label and relative month for an ISO timestamp."""
    timestamp = dt.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    n = get_relative_month_from_timestamp(timestamp)
    return {'period': month_period(n), 'month': month_label(n), 'relative_month': n}


def monthly_metadata(row, stamp):
    """Common CSV metadata; reject missing identifiers and unclassified countries."""
    uid = pick(row, 'uid')
    country = pick(row, 'country')
    if not uid or country not in COUNTRY_TO_REGION:
        raise ValueError('Missing uid or country outside study configuration')
    return {'uid': uid, 'country': country, 'region': COUNTRY_TO_REGION[country],
            'group': pick(row, 'gender', 'group'), **aligned_month(stamp)}


def aggregate_monthly(records, value_field, count_field, mean_field):
    """Average already deduplicated observations; no activity produces no row."""
    groups = defaultdict(list)
    metadata = {}
    fields = ('uid', 'country', 'region', 'group', 'period', 'month', 'relative_month')
    for row in records:
        key = (row['uid'], row['relative_month'])
        info = {f: row[f] for f in fields}
        if key in metadata and metadata[key] != info:
            raise ValueError(f'Inconsistent metadata for {key}')
        metadata[key] = info
        groups[key].append(row[value_field])
    return [{**metadata[k], count_field: len(v), mean_field: round(sum(v)/len(v), 4)}
            for k, v in sorted(groups.items())]
