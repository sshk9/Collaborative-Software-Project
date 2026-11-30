#!/usr/bin/env python3
"""Download (clone) the repositories needed for specific extraction batches.

Run this on a teammate's PC BEFORE run_extraction.ps1, so several extraction windows
can then run in parallel without downloading the same repository at the same time.
Batches are built exactly like run_extraction.ps1 does (same passed CSV, same order,
150 developers per batch), so the batch numbers match.

Usage (from the "Code metrics" folder):
  python prefetch_repos.py --region Western --batches 1 --cache C:\\repo_cache
  python prefetch_repos.py --region Eastern --batches 2 --cache C:\\repo_cache
Already-downloaded repositories are skipped, so it is safe to run again.
"""
import argparse
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from metrics_common import build_manifest_map, ensure_repo, read_csv  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--region', required=True, choices=['Eastern', 'Western'])
    ap.add_argument('--batches', required=True, help='Comma-separated batch numbers, e.g. 1 or 2,4')
    ap.add_argument('--cache', default=r'C:\repo_cache')
    ap.add_argument('--batch-size', type=int, default=150)
    ap.add_argument('--workers', type=int, default=6, help='Parallel downloads')
    ap.add_argument('--limit', type=int, default=0, help='Testing only: clone at most N repos')
    args = ap.parse_args()

    reg = args.region.lower()
    screening = HERE.parent / 'Screening results' / args.region
    passed = read_csv(screening / f'prescreen2_{reg}_v2_passed.csv')
    wanted = {int(b) for b in args.batches.split(',') if b.strip()}
    uids = set()
    for b in sorted(wanted):
        rows = passed[(b - 1) * args.batch_size: b * args.batch_size]
        if not rows:
            sys.exit(f'Batch {b} does not exist for {args.region}.')
        uids |= {r['uid'].lower() for r in rows}

    repos = set()
    for m in (1, 2):
        mm = build_manifest_map(screening / f'prescreen{m}_{reg}_v2_manifest.csv')
        for uid in uids:
            repos |= set(mm.get(uid, ()))
    repos = sorted(repos)
    if args.limit:
        repos = repos[:args.limit]
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    print(f'{args.region} batch(es) {sorted(wanted)}: {len(uids)} developers, {len(repos)} repositories -> {cache}')

    failed, done = [], 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(ensure_repo, r, cache, True): r for r in repos}
        for fut in as_completed(futures):
            done += 1
            try:
                fut.result()
            except Exception as exc:
                failed.append((futures[fut], str(exc)[:150]))
            if done % 50 == 0 or done == len(repos):
                print(f'  {done}/{len(repos)} done, {len(failed)} failed', flush=True)
    for repo, err in failed:
        print(f'  FAILED {repo}: {err}')
    print('Finished. Failed repositories (deleted/private on GitHub) will simply be logged as errors during extraction.')


if __name__ == '__main__':
    main()
