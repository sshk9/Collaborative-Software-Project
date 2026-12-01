#!/usr/bin/env python3
"""Combine extraction outputs into clean per-metric datasets and one panel.

Reads the batch outputs written by run_extraction.ps1 (Code metrics/out) and writes:

  data/metrics/<metric>_monthly.csv      one file per metric, both regions, no usernames
  data/developer_month_panel.csv         all metrics, outer-merged on (uid, relative_month)
  data/diagnostics/<metric>_coverage.csv combined coverage logs (no usernames; repo names kept)
  data/diagnostics/<metric>_errors.csv   combined error logs   (no usernames; repo names kept)
  data/diagnostics/validation_*.txt      full validate_metrics.py output per metric column
  results/tables/validation_summary.csv  one line per validated metric column

Nothing is recomputed: values are copied exactly as extracted. Missing months stay
missing (no rows are added). Keep data/ out of git (it contains repository names).

Usage (from the "Code metrics" folder):
  python build_panel.py
  python build_panel.py --out-dir out --skip-validation
Requires: pip install pandas
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if not (HERE / 'config.py').is_file() else HERE
sys.path.insert(0, str(ROOT))
from config import COMMON_MONTHLY_COLUMNS, DATA_DIR, TABLES_DIR  # noqa: E402

META = list(COMMON_MONTHLY_COLUMNS)
KEY = ['uid', 'relative_month']
REGIONS = ('eastern', 'western')
PRIVATE_COLUMNS = ('username', 'login')

# name -> output prefix used by run_extraction.ps1, renames, and (value, count, min, max)
METRICS = {
    'complexity': dict(prefix='complexity', batched=True, rename={},
                       values=[('mean_cc', 'n_functions', 1, None)]),
    'maintainability': dict(prefix='maintainability', batched=True, rename={},
                            values=[('mean_mi', 'n_files', 0, 100)]),
    'comment_ratio': dict(prefix='comment', batched=True,
                          rename={'metric_value': 'comment_ratio', 'n_observations': 'comment_n_lines'},
                          values=[('comment_ratio', 'comment_n_lines', 0, 1)]),
    'snake_case_share': dict(prefix='snake', batched=True,
                             rename={'metric_value': 'snake_case_share', 'n_observations': 'snake_n_names'},
                             values=[('snake_case_share', 'snake_n_names', 0, 1)]),
    'naming': dict(prefix='naming', batched=False, rename={},
                   values=[('func_name_len_mean', 'func_n_total', 1, None),
                           ('var_single_share', 'var_n_total', 0, 1),
                           ('var_single_share_noidiom', 'var_n_total', 0, 1),
                           ('var_name_density', 'total_sloc', 0, None)]),
}


def read(path):
    """Read as text so values are copied exactly; blanks stay blank."""
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding='utf-8-sig')


def expected_batches(batch_dir, region):
    return sorted(int(m.group(1)) for p in batch_dir.glob(f'{region}_b*.csv')
                  if (m := re.fullmatch(rf'{region}_b(\d+)\.csv', p.name)))


def find_files(out_dir, spec, region, kind, batches, problems):
    """Return the output files of one metric/region; report missing batches."""
    if not spec['batched']:
        path = out_dir / f"{spec['prefix']}_{region}_{kind}.csv"
        if path.is_file():
            return [path]
        if kind == 'monthly':
            problems.append(f"{spec['prefix']} {region}: missing {path.name}")
        return []
    files = []
    for b in batches:
        path = out_dir / f"{spec['prefix']}_{region}_b{b}_{kind}.csv"
        if path.is_file():
            files.append(path)
        elif kind == 'monthly':
            problems.append(f"{spec['prefix']} {region}: batch b{b} missing ({path.name})")
    return files


def combine(paths):
    frames = [read(p) for p in paths]
    frames = [f for f in frames if len(f.columns)]
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True, sort=False).fillna('')
    return df.drop(columns=[c for c in PRIVATE_COLUMNS if c in df.columns])


def sort_monthly(df):
    df = df.copy()
    df['_m'] = df['relative_month'].astype(int)
    return df.sort_values(['region', 'uid', '_m']).drop(columns='_m').reset_index(drop=True)


def run_validator(validator, monthly_path, value, count, lo, hi, passed, cov, err, log_path):
    cmd = [sys.executable, str(validator), '--monthly', str(monthly_path),
           '--metric', value, '--count', count, '--passed', str(passed)]
    if lo is not None:
        cmd += ['--minimum', str(lo)]
    if hi is not None:
        cmd += ['--maximum', str(hi)]
    if cov:
        cmd += ['--coverage', str(cov)]
    if err:
        cmd += ['--errors', str(err)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    log_path.write_text(proc.stdout + proc.stderr, encoding='utf-8')
    m = re.search(r'(\d+) errors, (\d+) warnings', proc.stdout)
    rows = re.search(r'Monthly rows: (\d+)', proc.stdout)
    status = {0: 'OK', 1: 'ERRORS'}.get(proc.returncode, 'INPUT ERROR')
    return {'n_rows': rows.group(1) if rows else '',
            'n_errors': m.group(1) if m else '', 'n_warnings': m.group(2) if m else '',
            'status': status}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out-dir', default=str(HERE / 'out'), help='Extraction output folder')
    ap.add_argument('--batch-dir', default=str(HERE / 'batches'), help='Batch CSVs from run_extraction.ps1')
    ap.add_argument('--screening-dir', default=str(ROOT / 'Screening results'))
    ap.add_argument('--data-dir', default=str(DATA_DIR))
    ap.add_argument('--tables-dir', default=str(TABLES_DIR))
    ap.add_argument('--skip-validation', action='store_true')
    args = ap.parse_args()

    out_dir, batch_dir = Path(args.out_dir), Path(args.batch_dir)
    metrics_dir = Path(args.data_dir) / 'metrics'
    diag_dir = Path(args.data_dir) / 'diagnostics'
    tables_dir = Path(args.tables_dir)
    for d in (metrics_dir, diag_dir, tables_dir):
        d.mkdir(parents=True, exist_ok=True)
    if not out_dir.is_dir():
        sys.exit(f'Output folder not found: {out_dir}')

    # Final cohort (both regions) for validation; logins removed.
    passed_frames = []
    for region in REGIONS:
        path = Path(args.screening_dir) / region.title() / f'prescreen2_{region}_v2_passed.csv'
        if not path.is_file():
            sys.exit(f'Passed CSV not found: {path}')
        passed_frames.append(read(path)[['uid', 'country', 'gender']])
    passed = pd.concat(passed_frames, ignore_index=True)
    passed_path = diag_dir / 'passed_cohort.csv'
    passed.to_csv(passed_path, index=False)

    batches = {r: expected_batches(batch_dir, r) for r in REGIONS}
    problems, built, summary = [], {}, []

    for name, spec in METRICS.items():
        monthly_files, cov_files, err_files = [], [], []
        for region in REGIONS:
            if spec['batched'] and not batches[region]:
                problems.append(f"{spec['prefix']} {region}: no batch files in {batch_dir}")
                continue
            monthly_files += find_files(out_dir, spec, region, 'monthly', batches[region], problems)
            cov_files += find_files(out_dir, spec, region, 'coverage', batches[region], problems)
            err_files += find_files(out_dir, spec, region, 'errors', batches[region], problems)
        df = combine(monthly_files)
        if df is None:
            print(f'SKIP {name}: no monthly output found')
            continue
        df = df.rename(columns=spec['rename'])
        needed = META + [c for v in spec['values'] for c in v[:2]]
        missing_cols = [c for c in needed if c not in df.columns]
        if missing_cols:
            sys.exit(f'{name}: expected columns missing {missing_cols}')
        dup = df.duplicated(KEY, keep=False)
        if dup.any():
            problems.append(f'{name}: {int(dup.sum())} rows share a (uid, relative_month) key')
        if name == 'naming' and 'collection_complete' in df.columns:
            n_inc = df.loc[df['collection_complete'] == '0', 'uid'].nunique()
            if n_inc:
                problems.append(f'naming: {n_inc} developers not fully collected (collection_complete=0); rerun naming')
        df = sort_monthly(df)
        monthly_path = metrics_dir / f'{name}_monthly.csv'
        df.to_csv(monthly_path, index=False)
        built[name] = df

        cov = combine(cov_files)
        err = combine(err_files)
        cov_path = diag_dir / f'{name}_coverage.csv'
        err_path = diag_dir / f'{name}_errors.csv'
        if cov is not None:
            cov.to_csv(cov_path, index=False)
        if err is not None:
            err.to_csv(err_path, index=False)
        n_err = 0 if err is None else len(err)
        print(f'{name:17} {len(df):6} developer-months, {df["uid"].nunique():4} developers, '
              f'{len(monthly_files)} file(s), {n_err} extraction error rows')

        if not args.skip_validation:
            # Only complexity/maintainability logs use the validator's coverage/error schema.
            same_schema = name in ('complexity', 'maintainability')
            for value, count, lo, hi in spec['values']:
                log = diag_dir / f'validation_{name}_{value}.txt'
                res = run_validator(HERE / 'validate_metrics.py', monthly_path, value, count, lo, hi,
                                    passed_path,
                                    cov_path if same_schema and cov is not None else None,
                                    err_path if same_schema and err is not None else None, log)
                summary.append({'metric': name, 'column': value, 'count_column': count,
                                'minimum': '' if lo is None else lo, 'maximum': '' if hi is None else hi,
                                **res, 'log': log.name})
                if res['status'] != 'OK':
                    problems.append(f"{value}: validation {res['status']} "
                                    f"({res['n_errors'] or '?'} errors) - see data/diagnostics/{log.name}")

    # Integrated panel: outer merge, so a developer-month appears if any metric observed it.
    panel = None
    for name, df in built.items():
        keep = META + list(dict.fromkeys(c for v in METRICS[name]['values'] for c in v[:2]))
        part = df[keep]
        panel = part if panel is None else panel.merge(part, on=META, how='outer')
    if panel is not None:
        panel = sort_monthly(panel.fillna(''))
        dup = panel.duplicated(KEY, keep=False)
        if dup.any():
            problems.append(f'panel: {int(dup.sum())} rows share a key; developer metadata differs between metrics')
        panel.to_csv(Path(args.data_dir) / 'developer_month_panel.csv', index=False)
        print(f'\nPanel: {len(panel)} developer-months, {panel["uid"].nunique()} developers, '
              f'{len(built)} metric(s) -> {Path(args.data_dir) / "developer_month_panel.csv"}')

    if summary:
        pd.DataFrame(summary).to_csv(tables_dir / 'validation_summary.csv', index=False)
        print('\nValidation (details in data/diagnostics/validation_*.txt):')
        for s in summary:
            print(f"  {s['column']:26} {s['status']:11} errors={s['n_errors']:>4} warnings={s['n_warnings']}")

    if problems:
        print('\nPROBLEMS - resolve before final analysis:')
        for p in problems:
            print('  - ' + p)
        return 1
    print('\nAll expected outputs found.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
