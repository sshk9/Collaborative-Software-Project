#!/usr/bin/env python3
"""Descriptive statistics, coverage and developer-level pre/post averages.

Input:  data/developer_month_panel.csv          (from build_panel.py)
        data/diagnostics/passed_cohort.csv      (cohort sizes; from build_panel.py)
Output (results/tables/):
  sample_sizes.csv         developers / developer-months per metric x region x period,
                           incl. developers observed in BOTH periods (paired-test sample)
  descriptives.csv         mean, SD, median, quartiles, min, max per metric x region x period,
                           at developer-month level and at developer level
  monthly_coverage.csv     per metric x region x relative_month: developers observed,
                           share of cohort, monthly mean and SD (for trend figures)
  quarterly_coverage.csv   same at 3-month resolution (robustness option if months are sparse)
  developer_prepost.csv    one row per developer x metric: pre mean, post mean, change,
                           months observed in each period (input for paired / Welch tests)

Developer averages weight each observed month equally. Missing months are not zeros
and are never filled in.

Usage (from "Code metrics"):  python descriptive_statistics.py
Requires: pip install pandas
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if not (HERE / 'config.py').is_file() else HERE
sys.path.insert(0, str(ROOT))
from config import DATA_DIR, PANEL_DATA_PATH, TABLES_DIR  # noqa: E402

# value column -> count column (as written by build_panel.py)
METRICS = {
    'mean_cc': 'n_functions',
    'mean_mi': 'n_files',
    'comment_ratio': 'comment_n_lines',
    'snake_case_share': 'snake_n_names',
    'func_name_len_mean': 'func_n_total',
    'var_single_share': 'var_n_total',
    'var_single_share_noidiom': 'var_n_total',
    'var_name_density': 'total_sloc',
}
REGIONS = ('Eastern', 'Western')
PERIODS = ('pre', 'post')
ID_COLS = ['uid', 'country', 'region', 'group']


def describe(values):
    v = values.dropna()
    if v.empty:
        return dict(mean=None, sd=None, median=None, q1=None, q3=None, min=None, max=None)
    return dict(mean=v.mean(), sd=v.std(ddof=1) if len(v) > 1 else None, median=v.median(),
                q1=v.quantile(.25), q3=v.quantile(.75), min=v.min(), max=v.max())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--panel', default=str(PANEL_DATA_PATH))
    ap.add_argument('--cohort', default=str(Path(DATA_DIR) / 'diagnostics' / 'passed_cohort.csv'))
    ap.add_argument('--tables-dir', default=str(TABLES_DIR))
    args = ap.parse_args()

    panel = pd.read_csv(args.panel, dtype={'uid': str})
    out = Path(args.tables_dir)
    out.mkdir(parents=True, exist_ok=True)
    metrics = {m: c for m, c in METRICS.items() if m in panel.columns}
    if not metrics:
        sys.exit('No known metric columns found in the panel.')
    missing = [m for m in METRICS if m not in panel.columns]
    if missing:
        print('NOTE: metrics not in panel (skipped): ' + ', '.join(missing))

    # Cohort size per region (denominator for coverage shares).
    if Path(args.cohort).is_file():
        cohort = pd.read_csv(args.cohort, dtype=str)
        from config import COUNTRY_TO_REGION
        cohort['region'] = cohort['country'].map(COUNTRY_TO_REGION)
        cohort_n = cohort.groupby('region')['uid'].nunique().to_dict()
    else:
        print('NOTE: cohort file not found; coverage shares use developers present in the panel.')
        cohort_n = panel.groupby('region')['uid'].nunique().to_dict()

    long = panel.melt(id_vars=ID_COLS + ['period', 'relative_month'], value_vars=list(metrics),
                      var_name='metric', value_name='value').dropna(subset=['value'])
    long['relative_month'] = long['relative_month'].astype(int)

    # 1. Developer-level pre/post averages
    dev = (long.groupby(ID_COLS + ['metric', 'period'])['value']
           .agg(mean='mean', months='count').reset_index())
    prepost = dev.pivot_table(index=ID_COLS + ['metric'], columns='period',
                              values=['mean', 'months'], aggfunc='first')
    prepost.columns = [f'{period}_{stat}' if stat == 'mean' else f'{period}_months'
                       for stat, period in prepost.columns]
    prepost = prepost.reset_index()
    for col in ('pre_mean', 'post_mean', 'pre_months', 'post_months'):
        if col not in prepost.columns:
            prepost[col] = pd.NA
    prepost[['pre_months', 'post_months']] = prepost[['pre_months', 'post_months']].fillna(0).astype(int)
    prepost['change'] = prepost['post_mean'] - prepost['pre_mean']
    prepost['in_both_periods'] = (prepost['pre_months'] > 0) & (prepost['post_months'] > 0)
    prepost = prepost[ID_COLS + ['metric', 'pre_mean', 'post_mean', 'change',
                                 'pre_months', 'post_months', 'in_both_periods']]
    prepost.sort_values(['metric', 'region', 'uid']).to_csv(out / 'developer_prepost.csv', index=False)

    # 2. Sample sizes
    rows = []
    for metric in metrics:
        sub = long[long.metric == metric]
        pp = prepost[prepost.metric == metric]
        for region in REGIONS:
            for period in PERIODS + ('all',):
                s = sub[sub.region == region]
                if period != 'all':
                    s = s[s.period == period]
                rows.append({'metric': metric, 'region': region, 'period': period,
                             'cohort_developers': cohort_n.get(region, 0),
                             'developers_observed': s['uid'].nunique(),
                             'developer_months': len(s),
                             'developers_in_both_periods': int(pp[(pp.region == region)]['in_both_periods'].sum())
                             if period == 'all' else ''})
    sizes = pd.DataFrame(rows)
    sizes.to_csv(out / 'sample_sizes.csv', index=False)

    # 3. Descriptives at developer-month and developer level
    rows = []
    for metric in metrics:
        for region in REGIONS:
            for period in PERIODS:
                s = long[(long.metric == metric) & (long.region == region) & (long.period == period)]
                d = dev[(dev.metric == metric) & (dev.region == region) & (dev.period == period)]
                rows.append({'metric': metric, 'region': region, 'period': period,
                             'level': 'developer_month', 'n': len(s), **describe(s['value'])})
                rows.append({'metric': metric, 'region': region, 'period': period,
                             'level': 'developer', 'n': len(d), **describe(d['mean'])})
    desc = pd.DataFrame(rows)
    desc.round(4).to_csv(out / 'descriptives.csv', index=False)

    # 4. Coverage and trends by month and by quarter
    def coverage(df, time_col):
        g = (df.groupby(['metric', 'region', time_col])['value']
             .agg(developers='count', mean='mean', sd='std').reset_index())
        g['cohort_developers'] = g['region'].map(cohort_n)
        g['share_of_cohort'] = g['developers'] / g['cohort_developers']
        return g.round(4)

    coverage(long, 'relative_month').to_csv(out / 'monthly_coverage.csv', index=False)
    # Quarters -8..7 (quarter -1 = months -3..-1). One value per developer-quarter
    # (mean of that developer's observed months) before summarising.
    long['relative_quarter'] = long['relative_month'] // 3
    quarterly = long.groupby(ID_COLS + ['metric', 'relative_quarter'])['value'].mean().reset_index()
    coverage(quarterly, 'relative_quarter').to_csv(out / 'quarterly_coverage.csv', index=False)

    # Console summary
    print(f'Panel: {len(panel)} developer-months, {panel["uid"].nunique()} developers')
    print('\nPaired sample (developers observed in both periods):')
    both = sizes[sizes.period == 'all'].pivot(index='metric', columns='region',
                                                 values='developers_in_both_periods')
    print(both.to_string())
    monthly = pd.read_csv(out / 'monthly_coverage.csv')
    print('\nMedian developers per month (by metric and region):')
    print(monthly.groupby(['metric', 'region'])['developers'].median().unstack().to_string())
    print(f'\nWrote tables to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
