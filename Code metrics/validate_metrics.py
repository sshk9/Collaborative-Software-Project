#!/usr/bin/env python3
"""Validate one monthly metric CSV without modifying research data.

Exit codes: 0 = no errors (warnings possible), 1 = validation errors,
2 = invalid input. Use --strict to fail on warnings as well.
"""
import argparse
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

# Support running from the repository root or a direct subdirectory.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import (COMMON_MONTHLY_COLUMNS, COUNTRY_TO_REGION, PRONOUN_GROUPS,
                    RELATIVE_MONTHS, month_label, month_period)


def read_table(path, required):
    with Path(path).open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)):
            raise ValueError(f'{path}: duplicate column names')
        missing = set(required) - set(fields)
        if missing:
            raise ValueError(f'{path}: missing columns {sorted(missing)}')
        rows = []
        for line, row in enumerate(reader, 2):
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f'{path}:{line}: malformed CSV row')
            rows.append({k: v.strip() for k, v in row.items()})
        return rows


def metadata(row, screening=False):
    country = row['country']
    region = COUNTRY_TO_REGION.get(country)
    group = (row.get('gender') or row.get('group') or '').lower() if screening else row['group']
    if not row['uid'] or region is None or group not in PRONOUN_GROUPS:
        raise ValueError('missing UID, unknown country or invalid pronoun group')
    if not screening and row['region'] != region:
        raise ValueError('region does not match country')
    return country, region, group


def validate(args):
    errors, warnings = [], []
    expected = {}
    if args.passed:
        for i, row in enumerate(read_table(args.passed, ('uid', 'country')), 2):
            try:
                uid = row['uid']
                info = metadata(row, screening=True)
                if uid in expected:
                    raise ValueError('duplicate screening UID')
                expected[uid] = info
            except ValueError as exc:
                errors.append(f'passed row {i}: {exc}')
        if not expected:
            errors.append('Passed CSV contains no valid developers')
    else:
        warnings.append('No passed CSV supplied; completely absent developers cannot be detected.')

    rows = read_table(args.monthly, (*COMMON_MONTHLY_COLUMNS, args.metric, args.count))
    seen, observed, valid = set(), {}, defaultdict(set)
    missing_values = 0
    if not rows:
        warnings.append('Monthly CSV has no data rows.')
    for i, row in enumerate(rows, 2):
        try:
            uid = row['uid']
            info = metadata(row)
            if args.passed and uid not in expected:
                raise ValueError('UID not in passed CSV')
            if uid in expected and expected[uid] != info:
                raise ValueError('metadata differs from screening')
            if uid in observed and observed[uid] != info:
                raise ValueError('inconsistent developer metadata')
            observed[uid] = info
            month = int(row['relative_month'])
            if month not in RELATIVE_MONTHS:
                raise ValueError('relative_month outside study window')
            if row['month'] != month_label(month) or row['period'] != month_period(month):
                raise ValueError('month label or period inconsistent with relative_month')
            key = uid, month
            if key in seen:
                raise ValueError('duplicate developer-month key')
            seen.add(key)
            raw = row[args.metric]
            count_raw = row[args.count]
            count = int(count_raw) if count_raw else None
            if count is not None and count < 0:
                raise ValueError('negative measurement count')
            if raw.lower() in ('', 'nan'):
                if count not in (None, 0):
                    raise ValueError('missing metric with positive measurement count')
                missing_values += 1
                continue
            value = float(raw)
            if not math.isfinite(value):
                raise ValueError('non-finite metric value')
            if count is None or count <= 0:
                raise ValueError('observed metric requires positive measurement count')
            if args.minimum is not None and value < args.minimum:
                raise ValueError(f'metric below {args.minimum}')
            if args.maximum is not None and value > args.maximum:
                raise ValueError(f'metric above {args.maximum}')
            valid[uid].add(month)
        except (ValueError, OverflowError) as exc:
            errors.append(f'monthly row {i}: {exc}')

    # Current extraction logs are repository-period, not developer-month.
    prefix = str(args.monthly)
    prefix = prefix[:-len('_monthly.csv')] if prefix.endswith('_monthly.csv') else None
    coverage_path = args.coverage or (Path(prefix + '_coverage.csv') if prefix else None)
    error_path = args.errors or (Path(prefix + '_errors.csv') if prefix else None)
    flagged = set()
    covered = set()
    if coverage_path and coverage_path.is_file():
        cov = read_table(coverage_path, ('uid','repo','period','api_truncated','files_or_commits_skipped'))
        keys = set()
        for i, row in enumerate(cov, 2):
            try:
                uid, period = row['uid'], row['period']
                key = uid, row['repo'], period
                if not uid or not row['repo'] or period not in ('pre','post') or key in keys:
                    raise ValueError('invalid or duplicate coverage key')
                if args.passed and uid not in expected:
                    raise ValueError('unknown coverage UID')
                keys.add(key)
                truncated = int(row['api_truncated'])
                skipped = int(row['files_or_commits_skipped'])
                if truncated not in (0,1) or skipped < 0:
                    raise ValueError('invalid coverage counts')
                covered.add((uid, period))
                if truncated or skipped:
                    flagged.add((uid, period))
                    warnings.append(f'{uid}/{row["repo"]}/{period}: truncated={truncated}, skipped={skipped}')
            except ValueError as exc:
                errors.append(f'coverage row {i}: {exc}')
        if not cov:
            warnings.append('Coverage CSV has no data rows.')
    else:
        warnings.append('Coverage CSV unavailable; retrieval completeness cannot be assessed.')
    if error_path and error_path.is_file():
        for row in read_table(error_path, ('uid','repo','error')):
            if args.passed and row['uid'] not in expected:
                errors.append('Error log contains unknown UID')
            for period in ('pre','post'):
                flagged.add((row['uid'], period))
            warnings.append(f'Extraction error: {row["uid"]}/{row["repo"]}: {row["error"]}')
    else:
        warnings.append('Extraction error CSV unavailable.')

    cohort = expected if args.passed else observed
    absent = {uid for uid in cohort if not valid.get(uid)}
    if absent:
        warnings.append(f'{len(absent)} developers have no valid monthly measurements.')
    uncovered = {(uid,p) for uid in cohort for p in ('pre','post')} - covered
    if uncovered:
        warnings.append(f'{len(uncovered)} developer-periods have no coverage record; activity unknown.')
    print(f'Metric: {args.metric}\nMonthly rows: {len(rows)}\nExplicit missing values: {missing_values}')
    print(f'Flagged developer-periods: {len(flagged)} (not necessarily entirely invalid)')
    print('\nRegion / period coverage (valid / possible developer-months):')
    for region in ('Western','Eastern'):
        users = [uid for uid, info in cohort.items() if info[1] == region]
        for period in ('pre','post'):
            months = [m for m in RELATIVE_MONTHS if month_period(m) == period]
            possible = len(users)*len(months)
            n = sum(m in valid.get(uid, set()) for uid in users for m in months)
            pct = f'{100*n/possible:.1f}%' if possible else 'n/a'
            print(f'  {region:7} {period:4}: {n}/{possible} ({pct}), {len(users)} developers')
    for label, items in [('ERROR',errors),('WARNING',warnings)]:
        for msg in items:
            print(f'{label}: {msg}')
    print(f'\n{len(errors)} errors, {len(warnings)} warnings')
    print('Missing rows are not zeros. Coverage flags are period-level; a clean log does not prove complete extraction.')
    return int(bool(errors or (args.strict and warnings)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--monthly', type=Path, required=True)
    p.add_argument('--metric', required=True)
    p.add_argument('--count', required=True)
    p.add_argument('--passed', type=Path, help='Final selected Phase 2 cohort (or pilot subset)')
    p.add_argument('--coverage', type=Path)
    p.add_argument('--errors', type=Path)
    p.add_argument('--minimum', type=float)
    p.add_argument('--maximum', type=float)
    p.add_argument('--strict', action='store_true')
    args = p.parse_args()
    defaults = {'mean_cc': (1,None), 'mean_mi': (0,100)}
    lo, hi = defaults.get(args.metric, (None,None))
    if args.minimum is None: args.minimum = lo
    if args.maximum is None: args.maximum = hi
    if args.metric == args.count or {args.metric,args.count} & set(COMMON_MONTHLY_COLUMNS):
        p.error('Metric and count must be distinct non-metadata columns')
    if any(v is not None and not math.isfinite(v) for v in (args.minimum,args.maximum)):
        p.error('Bounds must be finite')
    if args.minimum is not None and args.maximum is not None and args.minimum > args.maximum:
        p.error('Minimum exceeds maximum')
    try:
        return validate(args)
    except (OSError, ValueError, csv.Error) as exc:
        print(f'INPUT ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
