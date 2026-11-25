#!/usr/bin/env python3
"""Pilot developer-month cyclomatic complexity for qualifying GitHub users.

Measures the final version *within each month* of functions added/changed in
GitHub-attributed commits. Uses the GitHub author-login filter, local Git
history, Python AST, and Radon. This is a PILOT, not a validated estimator.

Requirements: pip install requests radon; GITHUB_TOKEN environment variable.
"""
import argparse
import ast
import csv
import datetime as dt
import difflib
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from collections import defaultdict
from urllib.parse import quote

import requests
from radon.complexity import cc_visit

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
    owner, repo = name.split('/', 1)
    choices = [root / owner / repo, root / f'{owner}__{repo}', root / f'{owner}_{repo}',
               root / repo, root / name.replace('/', '--')]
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


def function_spans(source):
    """AST span keyed by function start and name; includes nested defs and methods."""
    tree = ast.parse(source)
    output = []
    def visit(node, scope=''):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = scope + child.name
                output.append((child.lineno, child.end_lineno, qname, child.name))
                visit(child, qname + '.')
            elif isinstance(child, ast.ClassDef):
                visit(child, scope + child.name + '.')
            else:
                visit(child, scope)
    visit(tree)
    return output


def radon_blocks(source):
    """Collect Radon Function objects (including methods and closures) without class totals."""
    out = []
    def walk(b):
        if getattr(b, 'letter', '') == 'F':
            out.append(b)
            for closure in getattr(b, 'closures', []):
                walk(closure)
        elif getattr(b, 'letter', '') == 'C':
            for method in b.methods:
                walk(method)
    for block in cc_visit(source):
        walk(block)
    return out


def scored_changed_functions(before, after):
    changed = changed_new_lines(before, after)
    if not changed:
        return []
    spans = function_spans(after)
    blocks = radon_blocks(after)
    # Match Radon function blocks to AST functions by (name, declaration line).
    by_key = {(b.name, b.lineno): b for b in blocks}
    out = []
    for start, end, qname, name in spans:
        if not any(start <= line <= end for line in changed):
            continue
        block = by_key.get((name, start))
        if block is None:
            continue
        out.append((qname, start, block.complexity))
    return out


def write_rows(path, rows, fields):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--passed', default='prescreen2_no_weeks_passed.csv')
    parser.add_argument('--manifest', action='append', help='Qualifying repository manifest CSV; may specify twice for pre and post manifests')
    parser.add_argument('--user', action='append', help='GitHub login (repeat for more users). Otherwise first --limit passed users.')
    parser.add_argument('--limit', type=int, default=3)
    parser.add_argument('--repo', action='append', default=[], help='Explicit owner/repo; for single-user pilots (repeatable).')
    parser.add_argument('--repo-cache', default='repo_cache')
    parser.add_argument('--clone-missing', action='store_true')
    parser.add_argument('--max-repos', type=int, default=2)
    parser.add_argument('--max-pages', type=int, default=2, help='Max 100-commit pages per repo/period; truncated results flagged')
    parser.add_argument('--pre-start', default='2020-11-30')
    parser.add_argument('--pre-end', default='2022-11-29')
    parser.add_argument('--post-start', default='2022-11-30')
    parser.add_argument('--post-end', default='2024-11-29')
    parser.add_argument('--output', default='pilot_complexity')
    args = parser.parse_args()
    if args.limit < 1 or args.max_repos < 1 or args.max_pages < 1:
        parser.error('limit, max-repos, and max-pages must be positive')
    if not os.environ.get('GITHUB_TOKEN'):
        parser.error('GITHUB_TOKEN environment variable is required')
    for d in (args.pre_start, args.pre_end, args.post_start, args.post_end):
        dt.date.fromisoformat(d)
    if args.pre_end >= args.post_start:
        parser.error('Pre and post windows must not overlap')
    candidates = read_csv(args.passed)
    candidate_map = {}
    for row in candidates:
        login = pick(row, 'login', 'username', 'github_login', 'user', 'developer')
        if login:
            candidate_map[login.lower()] = row
    if args.user:
        selected = [u for u in args.user if u.lower() in candidate_map]
        missing = [u for u in args.user if u.lower() not in candidate_map]
        if missing:
            parser.error('Not found in passed CSV: ' + ', '.join(missing))
    else:
        selected = list(candidate_map)[:args.limit]
    if not selected:
        parser.error('No usernames found. Check CSV login column.')
    if args.repo and len(selected) != 1:
        parser.error('--repo may only be used with one selected --user')
    manifest_map = defaultdict(set)
    for manifest_path in (args.manifest or []):
        for identifier, repo_names in build_manifest_map(manifest_path).items():
            manifest_map[identifier].update(repo_names)
    if args.manifest and not manifest_map:
        print('WARNING: No qualifying repositories extracted from manifest(s). Check columns uid and repo.', file=sys.stderr)
    s = requests.Session()
    s.headers.update({'Authorization': 'Bearer ' + os.environ['GITHUB_TOKEN'],
                      'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'})
    cache = Path(args.repo_cache)
    records = {}  # key: (username, period, month, repo, path, qualified function) => final monthly score
    log = []
    coverage = []
    periods = [('pre', args.pre_start, args.pre_end), ('post', args.post_start, args.post_end)]
    for username in selected:
        metadata = candidate_map[username.lower()]
        uid = pick(metadata, 'uid')
        repos = sorted(set(args.repo) if args.repo else (manifest_map.get(uid.lower(), set()) if uid else manifest_map.get(username.lower(), set())))
        # Manifest rows without user labels cannot safely associate repos to developers.
        if not repos:
            print(f"WARNING {username} (uid={uid or 'MISSING'}): no repository mapping. Verify the passed CSV contains the matching uid, and the manifest contains uid and repo.", file=sys.stderr)
            continue
        if len(repos) > args.max_repos:
            print(f'NOTE {username}: limiting {len(repos)} repos to {args.max_repos} for pilot')
        for repo in repos[:args.max_repos]:
            print(f'Analyzing {username}: {repo}', flush=True)
            try:
                local = ensure_repo(repo, cache, args.clone_missing)
                for period, start, end in periods:
                    commits, truncated = commit_list(s, repo, username, start, end, args.max_pages)
                    # Oldest first: final edit within a month replaces previous measurements.
                    commits.sort(key=lambda x: (x[1], x[0]))
                    count_files, skipped = 0, 0
                    for sha, stamp in commits:
                        month = stamp[:7]
                        if not git('cat-file', '-e', sha + '^{commit}', cwd=local, check=False) == '':
                            skipped += 1
                            continue
                        parents = git('rev-list', '--parents', '-n', '1', sha, cwd=local).strip().split()
                        parent = parents[1] if len(parents) > 1 else None
                        # Merge commits skipped to avoid attributing imported changes.
                        if len(parents) > 2:
                            continue
                        for path in tracked_python_files(local, sha):
                            before = source_at(local, parent, path) if parent else ''
                            after = source_at(local, sha, path)
                            if after is None:
                                skipped += 1
                                continue
                            count_files += 1
                            try:
                                funcs = scored_changed_functions(before or '', after)
                            except (SyntaxError, UnicodeError, ValueError) as exc:
                                skipped += 1
                                continue
                            for qname, line, cc in funcs:
                                key = (username, period, month, repo, path, qname)
                                records[key] = {'username':username, 'period':period, 'month':month,
                                                'repo':repo, 'file':path, 'function':qname,
                                                'cc':cc, 'sha':sha, 'commit_timestamp':stamp,
                                                'line':line,
                                                'country':pick(metadata, 'country'),
                                                'group':pick(metadata, 'gender','group')}
                    coverage.append({'username':username,'repo':repo,'period':period,'commits_observed':len(commits),
                                     'api_truncated':int(truncated),'files_examined':count_files,
                                     'files_or_commits_skipped':skipped,
                                     'note':'Truncated means newest-first API page sample; do not interpret as a complete event history' if truncated else ''})
                    print(f'  {period}: {len(commits)} commits, {count_files} .py versions, truncated={truncated}')
            except (RuntimeError, requests.RequestException) as exc:
                log.append({'username':username,'repo':repo,'error':str(exc)})
                print(f'ERROR {username}/{repo}: {exc}', file=sys.stderr)
    rows = sorted(records.values(), key=lambda r: (r['username'], r['month'], r['repo'],r['file'],r['function']))
    aggregated = defaultdict(list)
    details = {}
    for row in rows:
        key = (row['username'],row['period'],row['month'])
        aggregated[key].append(row['cc'])
        details[key] = (row['country'], row['group'])
    monthly = []
    for (username, period, month), values in sorted(aggregated.items()):
        country, group = details[(username, period, month)]
        monthly.append({'username':username,'country':country,'group':group,
                        'period':period,'month':month,'n_functions':len(values),
                        'mean_cc':round(sum(values)/len(values),4)})
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = str(output)
    write_rows(prefix+'_functions.csv', rows,
               ['username','country','group','period','month','repo','file','function','line','cc','sha','commit_timestamp'])
    write_rows(prefix+'_monthly.csv', monthly,
               ['username','country','group','period','month','n_functions','mean_cc'])
    write_rows(prefix+'_coverage.csv', coverage,
               ['username','repo','period','commits_observed','api_truncated','files_examined','files_or_commits_skipped','note'])
    write_rows(prefix+'_errors.csv', log, ['username','repo','error'])
    print(f'\nWrote {len(rows)} function-month measurements and {len(monthly)} developer-months to {prefix}_*.csv')
    print('IMPORTANT: Pilot only; counts only changed/new function versions, not all code. No activity -> missing month, not zero.')
    print('Review coverage and errors before interpreting any trends. Month boundaries use committer timestamps supplied by GitHub.')

if __name__ == '__main__':
    main()
