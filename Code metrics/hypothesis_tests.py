#!/usr/bin/env python3
"""RQ1 / RQ2 hypothesis tests on developer-level pre/post averages.

Input:  results/tables/developer_prepost.csv   (from descriptive_statistics.py)
        Only developers with in_both_periods == True are used, so every developer
        contributes exactly one pre/post pair per metric. Developer-months are never
        treated as independent observations.

Output (results/tables/):
  rq1_paired_tests.csv   per metric x scope (Eastern, Western, All):
                         paired t-test post vs pre, mean change, 95% CI,
                         Cohen's dz, Holm-adjusted p (across metrics, within scope)
  rq2_welch_tests.csv    per metric: Welch t-test of change, Eastern vs Western,
                         difference in mean change (Eastern - Western), 95% CI,
                         Hedges' g, Holm-adjusted p (across metrics)

Usage (from "Code metrics"):  python hypothesis_tests.py
Requires: pip install pandas scipy
"""
import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if not (HERE / 'config.py').is_file() else HERE
sys.path.insert(0, str(ROOT))
from config import TABLES_DIR  # noqa: E402

try:
    from config import ALPHA  # noqa: E402
except ImportError:
    ALPHA = 0.05

REGIONS = ('Eastern', 'Western')


def holm(pvalues):
    """Holm step-down adjustment; NaN p-values are left as NaN and not counted."""
    p = np.asarray(pvalues, dtype=float)
    adj = np.full_like(p, np.nan)
    idx = np.where(~np.isnan(p))[0]
    m = len(idx)
    if m == 0:
        return adj
    order = idx[np.argsort(p[idx])]
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p[i]))
        adj[i] = running
    return adj


def paired_test(sub):
    pre, post = sub['pre_mean'].to_numpy(float), sub['post_mean'].to_numpy(float)
    d = post - pre
    n = len(d)
    row = {'n_developers': n, 'pre_mean': pre.mean() if n else np.nan,
           'post_mean': post.mean() if n else np.nan,
           'mean_change': d.mean() if n else np.nan}
    if n < 2 or np.std(d, ddof=1) == 0:
        return {**row, 'sd_change': np.nan, 't': np.nan, 'df': n - 1, 'p': np.nan,
                'ci_low': np.nan, 'ci_high': np.nan, 'cohens_dz': np.nan}
    sd = d.std(ddof=1)
    se = sd / np.sqrt(n)
    t, p = stats.ttest_rel(post, pre)
    tcrit = stats.t.ppf(1 - ALPHA / 2, n - 1)
    return {**row, 'sd_change': sd, 't': t, 'df': n - 1, 'p': p,
            'ci_low': d.mean() - tcrit * se, 'ci_high': d.mean() + tcrit * se,
            'cohens_dz': d.mean() / sd}


def welch_test(east, west):
    e, w = east.to_numpy(float), west.to_numpy(float)
    ne, nw = len(e), len(w)
    row = {'n_eastern': ne, 'n_western': nw,
           'mean_change_eastern': e.mean() if ne else np.nan,
           'mean_change_western': w.mean() if nw else np.nan,
           'diff_eastern_minus_western': (e.mean() - w.mean()) if ne and nw else np.nan}
    if ne < 2 or nw < 2:
        return {**row, 't': np.nan, 'df': np.nan, 'p': np.nan,
                'ci_low': np.nan, 'ci_high': np.nan, 'hedges_g': np.nan}
    ve, vw = e.var(ddof=1) / ne, w.var(ddof=1) / nw
    se = np.sqrt(ve + vw)
    if se == 0:
        return {**row, 't': np.nan, 'df': np.nan, 'p': np.nan,
                'ci_low': np.nan, 'ci_high': np.nan, 'hedges_g': np.nan}
    df = (ve + vw) ** 2 / (ve ** 2 / (ne - 1) + vw ** 2 / (nw - 1))
    t, p = stats.ttest_ind(e, w, equal_var=False)
    diff = row['diff_eastern_minus_western']
    tcrit = stats.t.ppf(1 - ALPHA / 2, df)
    pooled = np.sqrt(((ne - 1) * e.var(ddof=1) + (nw - 1) * w.var(ddof=1)) / (ne + nw - 2))
    g = diff / pooled * (1 - 3 / (4 * (ne + nw) - 9)) if pooled > 0 else np.nan
    return {**row, 't': t, 'df': df, 'p': p,
            'ci_low': diff - tcrit * se, 'ci_high': diff + tcrit * se, 'hedges_g': g}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--prepost', default=str(Path(TABLES_DIR) / 'developer_prepost.csv'))
    ap.add_argument('--tables-dir', default=str(TABLES_DIR))
    args = ap.parse_args()

    df = pd.read_csv(args.prepost, dtype={'uid': str})
    both = df['in_both_periods'].astype(str).str.lower().isin(['true', '1'])
    df = df[both].dropna(subset=['pre_mean', 'post_mean'])
    if df.empty:
        sys.exit('No developers observed in both periods.')
    metrics = list(dict.fromkeys(df['metric']))
    out = Path(args.tables_dir)
    out.mkdir(parents=True, exist_ok=True)

    # RQ1: paired t-tests per region and overall; Holm across metrics within each scope
    rows = []
    for scope in REGIONS + ('All',):
        scope_rows = []
        for metric in metrics:
            sub = df[df.metric == metric]
            if scope != 'All':
                sub = sub[sub.region == scope]
            scope_rows.append({'metric': metric, 'scope': scope, **paired_test(sub)})
        adj = holm([r['p'] for r in scope_rows])
        for r, a in zip(scope_rows, adj):
            r['p_holm'] = a
            r['significant_holm'] = bool(a < ALPHA) if not np.isnan(a) else False
        rows.extend(scope_rows)
    rq1 = pd.DataFrame(rows)
    rq1.round(6).to_csv(out / 'rq1_paired_tests.csv', index=False)

    # RQ2: Welch t-tests on developer-level change, Eastern vs Western; Holm across metrics
    rows = []
    for metric in metrics:
        sub = df[df.metric == metric]
        rows.append({'metric': metric,
                     **welch_test(sub.loc[sub.region == 'Eastern', 'change'],
                                  sub.loc[sub.region == 'Western', 'change'])})
    rq2 = pd.DataFrame(rows)
    rq2['p_holm'] = holm(rq2['p'])
    rq2['significant_holm'] = rq2['p_holm'] < ALPHA
    rq2.round(6).to_csv(out / 'rq2_welch_tests.csv', index=False)

    # Console summary
    pd.set_option('display.width', 200)
    print(f'Developers in both periods: {df["uid"].nunique()} '
          f'({", ".join(f"{r}: {df[df.region == r].uid.nunique()}" for r in REGIONS)})')
    print('\nRQ1 paired t-tests (post - pre):')
    print(rq1[['metric', 'scope', 'n_developers', 'mean_change', 'ci_low', 'ci_high',
               'cohens_dz', 'p', 'p_holm']].round(4).to_string(index=False))
    print('\nRQ2 Welch t-tests (change, Eastern - Western):')
    print(rq2[['metric', 'n_eastern', 'n_western', 'diff_eastern_minus_western', 'ci_low',
               'ci_high', 'hedges_g', 'p', 'p_holm']].round(4).to_string(index=False))
    print(f'\nWrote rq1_paired_tests.csv and rq2_welch_tests.csv to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
