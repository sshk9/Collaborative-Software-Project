#!/usr/bin/env python3
"""Phase 2: screen ONLY users that passed discovery_phase1screening.py for post-LLM activity.

Post-LLM observation window: 2022-11-30 through 2024-11-29 (UTC).
Matches the two-year calendar span of the pre-LLM observation window.
Override --post-start and --post-end if needed.

Run:
  pip install requests
  export GITHUB_TOKEN=...     # Windows PowerShell: $env:GITHUB_TOKEN='...'
  export STUDY_SALT=...       # use exactly the same salt as Phase 1
  python phase2screening.py --candidates prescreen1_passed.csv --cache repo_cache
  # The 2-active-weeks eligibility requirement is removed, as in updated Phase 1.

Outputs: prescreen2_no_weeks_log.csv, prescreen2_no_weeks_passed.csv,
         prescreen2_no_weeks_manifest.csv
Everything is PRIVATE; the output includes GitHub logins and repository names.
"""
import argparse
import ast
import csv
import hashlib
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

UTC = timezone.utc
API = 'https://api.github.com'
GRAPHQL = API + '/graphql'

# One source of truth for screening thresholds and exclusions.
from screening_common import (
    MIN_COMMITS_ALL, MIN_PY_COMMITS, MIN_FILES, MIN_REPOS, MIN_PARSE_RATE, MIN_AUTHOR_SHARE, BULK_THRESHOLD,
    MAX_REPOS_CHECKED, MAX_REPOS, MAX_REPO_KB, MAX_FILE_BYTES, MIN_SLOC, MAX_FILES_CHECKED,
    CLONE_TIMEOUT, DELAY, EXCLUDE_PATH, EXCLUDE_REPO, GENERATED_MARK
)

LOG_FIELDS = ['uid', 'login', 'country', 'gender', 'outcome', 'post_commits_all',
              'repos_checked', 'repos_used', 'py_commits', 'py_weeks', 'py_files',
              'post_start', 'post_end', 'error']
PASS_FIELDS = ['uid', 'login', 'country', 'gender', 'pre_commits_all',
               'post_commits_all', 'repos_pre', 'repos_post', 'py_commits',
               'py_weeks', 'py_files', 'post_start', 'post_end']
MANIFEST_FIELDS = ['uid', 'period', 'repo', 'path', 'commit']

from screening_common import (Github, ScreeningError, ResultStore, unique_candidates,
    iso, read_csv, uid_for, commit_total as post_commit_total, eligible_repos,
    repo_commits as repo_post_commits, clone_or_update, snapshot as snapshot_post, usable_files)

def screen_one(api, row, args, start, end):
    login = row['login']
    stats = dict.fromkeys(['post_commits_all', 'repos_checked', 'repos_used',
                           'py_commits', 'py_weeks', 'py_files'], '')
    total = post_commit_total(api, login, start, end)
    if total is None:
        return 'NOT_FOUND', stats, [], []
    stats['post_commits_all'] = total
    if total < args.min_commits:
        return 'POST_FEW_COMMITS', stats, [], []

    profile = api.get(f'/users/{login}')
    if profile is None:
        return 'NOT_FOUND', stats, [], []
    if profile.get('type') != 'User':
        return 'NOT_USER', stats, [], []
    repos = eligible_repos(api, login, start)
    if not repos:
        return 'NO_REPOS', stats, [], []
    emails, counts = repo_post_commits(api, profile, repos, start, end)
    stats['repos_checked'] = len(repos)
    ranked = sorted([r for r in repos if counts[r['full_name']] > 0],
                    key=lambda r: -counts[r['full_name']])[:MAX_REPOS]
    if not ranked:
        return 'NO_POST_REPO_ACTIVITY', stats, [], []

    n, weeks, manifest, used = 0, set(), [], []
    for repo in ranked:
        dest = Path(args.cache) / (repo['full_name'].replace('/', '__') + '.git')
        try:
            branch = clone_or_update(repo, dest)
            snap = snapshot_post(dest, branch, emails, start, end)
            if snap is None:
                continue
            good, parse_rate = usable_files(dest, snap['files'], login)
            if parse_rate < MIN_PARSE_RATE or not good:
                continue
        except (ScreeningError, ValueError) as ex:
            # A data access/clone problem is not evidence that the developer fails.
            raise type(ex)(f'{repo["full_name"]}: {ex}') from ex
        used.append(repo['full_name'])
        n += snap['commits']
        weeks.update(snap['weeks'])
        manifest += [{'uid': row['uid'], 'period': 'post', 'repo': repo['full_name'],
                      'path': path, 'commit': h} for path, h in good.items()]
    stats.update({'repos_used': len(used), 'py_commits': n,
                  'py_weeks': len(weeks), 'py_files': len(manifest)})
    if len(used) < MIN_REPOS:
        return 'POST_NO_QUALIFYING_REPO', stats, [], []
    if n < args.min_py_commits or len(manifest) < args.min_files:
        return 'POST_THIN_PYTHON', stats, [], []
    return 'OK', stats, manifest, used


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--candidates', default='prescreen1_passed.csv')
    parser.add_argument('--cache', default='repo_cache')
    parser.add_argument('--log', default='prescreen2_no_weeks_log.csv')
    parser.add_argument('--passed', default='prescreen2_no_weeks_passed.csv')
    parser.add_argument('--manifest', default='prescreen2_no_weeks_manifest.csv')
    parser.add_argument('--post-start', default='2022-11-30')
    parser.add_argument('--post-end', default='2024-11-29')
    parser.add_argument('--min-commits', type=int,
                    default=MIN_COMMITS_ALL,
                    help='Minimum total commits in the post-LLM period (default: 25)')
    parser.add_argument('--min-py-commits', type=int, default=MIN_PY_COMMITS)
    parser.add_argument('--min-files', type=int, default=MIN_FILES)
    parser.add_argument('--max-users', type=int, default=0, help='0 means all; for pilot use 5')
    parser.add_argument('--retry-errors', action='store_true',
                        help='recheck users whose last log outcome started with ERROR')
    args = parser.parse_args()
    if min(args.min_commits, args.min_py_commits, args.min_files) < 1 or args.max_users < 0:
        parser.error("Commit and file minima must be positive; --max-users must be nonnegative")
    token, salt = os.environ.get('GITHUB_TOKEN'), os.environ.get('STUDY_SALT')
    if not token or not salt:
        parser.error('Set GITHUB_TOKEN and the SAME STUDY_SALT used in Phase 1.')
    start = datetime.strptime(args.post_start, '%Y-%m-%d').replace(tzinfo=UTC)
    end = datetime.strptime(args.post_end, '%Y-%m-%d').replace(tzinfo=UTC,
                                                              hour=23, minute=59, second=59)
    if end < start:
        parser.error('--post-end must be on or after --post-start')
    path = Path(args.candidates)
    if not path.exists():
        parser.error(f'Missing Phase 1 file: {path}')
    candidates = read_csv(path)
    if not candidates:
        parser.error('Phase 1 candidates file is empty')
    required = {'uid', 'login', 'country', 'gender', 'pre_commits_all', 'repos_pre'}
    if not required.issubset(candidates[0]):
        parser.error(f'Phase 1 passed CSV must contain: {", ".join(sorted(required))}')
    for row in candidates:
        if uid_for(row['login'], salt) != row['uid']:
            parser.error(f'STUDY_SALT mismatch for {row["login"]}; use the exact Phase 1 salt')
    candidates = unique_candidates(candidates)
    api = Github(token)
    Path(args.cache).mkdir(parents=True, exist_ok=True)
    store = ResultStore(args, {'phase':'post','start':iso(start),'end':iso(end),
        'min_commits':args.min_commits,'min_py_commits':args.min_py_commits,'min_files':args.min_files},
        [LOG_FIELDS,PASS_FIELDS,MANIFEST_FIELDS])
    seen = store.latest()
    attempted = passed = 0
    try:
        for row in candidates:
            key = row['login'].lower(); old = seen.get(key)
            if old and not (args.retry_errors and old['outcome'].startswith('ERROR')): continue
            if args.max_users and attempted >= args.max_users: break
            attempted += 1
            err = ''
            try: outcome,stats,files,used = screen_one(api,row,args,start,end)
            except Exception as exc:
                outcome,stats,files,used = 'ERROR:'+type(exc).__name__,{},[],[]
                err = str(exc)
            record = {**{k:row[k] for k in ('uid','login','country','gender')},
                      'outcome':outcome,**stats,'post_start':args.post_start,'post_end':args.post_end,'error':err}
            result = None
            if outcome == 'OK':
                result = {k:row[k] for k in ('uid','login','country','gender','pre_commits_all','repos_pre')}
                result.update({k:stats[k] for k in ('post_commits_all','py_commits','py_weeks','py_files')})
                result.update(repos_post=';'.join(used),post_start=args.post_start,post_end=args.post_end)
            store.save(record,result,files)
            seen[key] = record
            if result: passed += 1
            print(f'{row["login"]} -> {outcome} {err}', file=sys.stderr, flush=True)
    finally: store.close()
    print(f'Phase 2 complete: {attempted} checked this run; {passed} passed this run.')

if __name__ == '__main__':
    main()
