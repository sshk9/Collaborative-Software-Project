#!/usr/bin/env python3
"""Pilot developer-month cyclomatic complexity for qualifying GitHub users.

Measures the final version *within each month* of functions added/changed in
GitHub-attributed commits. Uses the GitHub author-login filter, local Git
history, Python AST, and Radon. This is a PILOT, not a validated estimator.

Requirements: pip install requests radon; GITHUB_TOKEN environment variable.
"""
import argparse
import ast
import os
from pathlib import Path
import sys
from collections import defaultdict

import requests
from radon.complexity import cc_visit

from metrics_common import (
    PERIODS, git, read_csv, pick, build_manifest_map, ensure_repo,
    commit_list, tracked_python_files, source_at, changed_new_lines,
    write_rows, monthly_metadata, aggregate_monthly, is_generated,
)
from config import COMMON_MONTHLY_COLUMNS, COUNTRY_TO_REGION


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




def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--passed', default='prescreen2_no_weeks_passed.csv')
    parser.add_argument('--manifest', action='append', help='Qualifying repository manifest CSV; may specify twice for pre and post manifests')
    parser.add_argument('--user', action='append', help='GitHub login (repeat for more users). Otherwise first --limit passed users.')
    parser.add_argument('--limit', type=int, default=0,
                        help='Maximum developers; 0 means all')
    parser.add_argument('--repo', action='append', default=[], help='Explicit owner/repo; for single-user pilots (repeatable).')
    parser.add_argument('--repo-cache', default='repo_cache')
    parser.add_argument('--clone-missing', action='store_true')
    parser.add_argument('--max-repos', type=int, default=0,
                        help='Maximum repositories per developer; 0 means all')
    parser.add_argument('--max-pages', type=int, default=0,
                        help='Maximum commit pages per repo/period; 0 means unlimited')
    parser.add_argument('--pre-start', default=PERIODS[0][1])
    parser.add_argument('--pre-end', default=PERIODS[0][2])
    parser.add_argument('--post-start', default=PERIODS[1][1])
    parser.add_argument('--post-end', default=PERIODS[1][2])
    parser.add_argument('--output', default='pilot_complexity')
    args = parser.parse_args()
    if args.limit < 0 or args.max_repos < 0 or args.max_pages < 0:
        parser.error('limit, max-repos, and max-pages must be nonnegative')
    if not os.environ.get('GITHUB_TOKEN'):
        parser.error('GITHUB_TOKEN environment variable is required')
    if (('pre', args.pre_start, args.pre_end), ('post', args.post_start, args.post_end)) != PERIODS:
        parser.error('Observation windows must match config.py for aligned monthly extraction.')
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
        selected = list(candidate_map)
        if args.limit:
            selected = selected[:args.limit]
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
    records = {}  # key: (uid, relative_month, repo, path, qualified function) => final monthly score
    log = []
    coverage = []
    periods = PERIODS
    for username in selected:
        metadata = candidate_map[username.lower()]
        uid = pick(metadata, 'uid')
        if not uid or pick(metadata, 'country') not in COUNTRY_TO_REGION:
            parser.error(f'Missing uid or unclassified country for {username}')
        repos = sorted(set(args.repo) if args.repo else (manifest_map.get(uid.lower(), set()) if uid else manifest_map.get(username.lower(), set())))
        # Manifest rows without user labels cannot safely associate repos to developers.
        if not repos:
            print(f"WARNING {username} (uid={uid or 'MISSING'}): no repository mapping. Verify the passed CSV contains the matching uid, and the manifest contains uid and repo.", file=sys.stderr)
            log.append({'uid':uid, 'username':username, 'repo':'', 'error':'No qualifying repository mapping'})
            continue
        if args.max_repos and len(repos) > args.max_repos:
            print(f'NOTE {username}: limiting {len(repos)} repos to {args.max_repos} for pilot')
            repos = repos[:args.max_repos]
        for repo in repos:
            print(f'Analyzing {username}: {repo}', flush=True)
            try:
                local = ensure_repo(repo, cache, args.clone_missing)
                for period, start, end in periods:
                    commits, truncated = commit_list(s, repo, username, start, end, args.max_pages)
                    # Oldest first: final edit within a month replaces previous measurements.
                    commits.sort(key=lambda x: (x[1], x[0]))
                    count_files, skipped = 0, 0
                    for sha, stamp in commits:
                        try:
                            info = monthly_metadata(metadata, stamp)
                        except ValueError:
                            skipped += 1
                            continue
                        if info['period'] != period:
                            skipped += 1
                            continue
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
                            if is_generated(after):
                                skipped += 1
                                continue
                            try:
                                funcs = scored_changed_functions(before or '', after)
                            except (SyntaxError, UnicodeError, ValueError) as exc:
                                skipped += 1
                                continue
                            for qname, line, cc in funcs:
                                key = (uid, info['relative_month'], repo, path, qname)
                                records[key] = {'username':username, **info,
                                                'repo':repo, 'file':path, 'function':qname,
                                                'cc':cc, 'sha':sha, 'commit_timestamp':stamp,
                                                'line':line}
                    coverage.append({'uid':uid, 'username':username,'repo':repo,'period':period,'commits_observed':len(commits),
                                     'api_truncated':int(truncated),'files_examined':count_files,
                                     'files_or_commits_skipped':skipped,
                                     'note':'Truncated means newest-first API page sample; do not interpret as a complete event history' if truncated else ''})
                    print(f'  {period}: {len(commits)} commits, {count_files} .py versions, truncated={truncated}')
            except (RuntimeError, requests.RequestException) as exc:
                log.append({'uid':uid, 'username':username,'repo':repo,'error':str(exc)})
                print(f'ERROR {username}/{repo}: {exc}', file=sys.stderr)
    rows = sorted(records.values(), key=lambda r: (r['username'], r['month'], r['repo'],r['file'],r['function']))
    monthly = aggregate_monthly(rows, value_field='cc', count_field='n_functions', mean_field='mean_cc')
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = str(output)
    write_rows(prefix+'_functions.csv', rows,
               ['username', *COMMON_MONTHLY_COLUMNS, 'repo','file','function','line','cc','sha','commit_timestamp'])
    write_rows(prefix+'_monthly.csv', monthly,
               [*COMMON_MONTHLY_COLUMNS, 'n_functions', 'mean_cc'])
    write_rows(prefix+'_coverage.csv', coverage,
               ['uid','username','repo','period','commits_observed','api_truncated','files_examined','files_or_commits_skipped','note'])
    write_rows(prefix+'_errors.csv', log, ['uid','username','repo','error'])
    print(f'\nWrote {len(rows)} function-month measurements and {len(monthly)} developer-months to {prefix}_*.csv')
    print('IMPORTANT: Pilot only; counts only changed/new function versions, not all code. No activity -> missing month, not zero.')
    print('Review coverage and errors before interpreting any trends. Aligned month boundaries use UTC committer timestamps supplied by GitHub.')

if __name__ == '__main__':
    main()
