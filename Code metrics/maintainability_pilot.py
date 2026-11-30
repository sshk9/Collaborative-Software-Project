#!/usr/bin/env python3
"""Pilot developer-month maintainability index for qualifying GitHub users.

Measures the final version *within each month* of Python files added/changed in
GitHub-attributed commits. Uses the GitHub author-login filter, local Git
history, Python AST, and Radon. Scores whole files, including deletion-only
edits to surviving files; deleted files are not scored. Each file has equal weight. This is a PILOT, not a validated estimator.

Requirements: pip install requests radon; GITHUB_TOKEN environment variable.
"""
import argparse
import ast
import os
from pathlib import Path
import sys
from collections import defaultdict

import requests
from radon.metrics import mi_visit
from radon.raw import analyze

from metrics_common import (
    PERIODS, git, read_csv, pick, build_manifest_map, ensure_repo,
    commit_list, tracked_python_files, source_at,
    write_rows, monthly_metadata, aggregate_monthly, is_generated,
)
from config import COMMON_MONTHLY_COLUMNS, COUNTRY_TO_REGION


# Radon's MI computation grows quadratically on very long files (e.g. generated
# data modules: 4,000 lines ~20 s, 164,000 lines ~9 h). Such files are skipped.
MAX_MI_LINES = 10_000


def scored_changed_file(source):
    """Score a complete Python module; empty/comment-only files are excluded."""
    ast.parse(source)
    if analyze(source).sloc == 0:
        return None
    return mi_visit(source, multi=True)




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
    parser.add_argument('--output', default='pilot_maintainability')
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
    records = {}  # key: (uid, relative_month, repo, path) => final monthly score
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
                        # Merge commits skipped to avoid attributing imported changes.
                        if len(parents) > 2:
                            continue
                        for path in tracked_python_files(local, sha):
                            after = source_at(local, sha, path)
                            if after is None:
                                skipped += 1
                                continue
                            count_files += 1
                            key = (uid, info['relative_month'], repo, path)
                            # A later unscorable edit must not leave an older score behind.
                            records.pop(key, None)
                            if is_generated(after):
                                skipped += 1
                                continue
                            if after.count('\n') > MAX_MI_LINES:
                                skipped += 1
                                continue
                            try:
                                mi = scored_changed_file(after)
                            except Exception:
                                skipped += 1
                                continue
                            if mi is None:
                                skipped += 1
                                continue
                            records[key] = {'username':username, **info,
                                            'repo':repo, 'file':path, 'mi':mi,
                                            'sha':sha, 'commit_timestamp':stamp}
                    coverage.append({'uid':uid, 'username':username,'repo':repo,'period':period,'commits_observed':len(commits),
                                     'api_truncated':int(truncated),'files_examined':count_files,
                                     'files_or_commits_skipped':skipped,
                                     'note':'Truncated means newest-first API page sample; do not interpret as a complete event history' if truncated else ''})
                    print(f'  {period}: {len(commits)} commits, {count_files} .py versions, truncated={truncated}')
            except (RuntimeError, requests.RequestException) as exc:
                log.append({'uid':uid, 'username':username,'repo':repo,'error':str(exc)})
                print(f'ERROR {username}/{repo}: {exc}', file=sys.stderr)
    rows = sorted(records.values(), key=lambda r: (r['username'], r['month'], r['repo'],r['file']))
    monthly = aggregate_monthly(rows, value_field='mi', count_field='n_files', mean_field='mean_mi')
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = str(output)
    write_rows(prefix+'_files.csv', rows,
               ['username', *COMMON_MONTHLY_COLUMNS, 'repo','file','mi','sha','commit_timestamp'])
    write_rows(prefix+'_monthly.csv', monthly,
               [*COMMON_MONTHLY_COLUMNS, 'n_files', 'mean_mi'])
    write_rows(prefix+'_coverage.csv', coverage,
               ['uid','username','repo','period','commits_observed','api_truncated','files_examined','files_or_commits_skipped','note'])
    write_rows(prefix+'_errors.csv', log, ['uid','username','repo','error'])
    print(f'\nWrote {len(rows)} file-month measurements and {len(monthly)} developer-months to {prefix}_*.csv')
    print('IMPORTANT: Pilot only; counts only changed/new file versions, not all code. No activity -> missing month, not zero.')
    print('Review coverage and errors before interpreting any trends. Aligned month boundaries use UTC committer timestamps supplied by GitHub.')

if __name__ == '__main__':
    main()