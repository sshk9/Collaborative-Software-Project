#!/usr/bin/env python3
"""RQ1 / RQ2 / RQ3 hypothesis tests on developer-level pre/post averages.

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
  rq3_convergence.csv    per metric: Eastern - Western gap in the pre and post
                         period (Welch t-test on developer means, 95% CI), and the
                         convergence statistic |post gap| - |pre gap| (negative =
                         regions moved closer, positive = moved apart) with a
                         stratified developer bootstrap 95% CI and p-value,
                         Holm-adjusted across metrics, and a verdict:
                         converged / diverged / no significant change.
                         The bootstrap resamples developers within each region and
                         keeps each developer's pre/post pair together.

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
    try:
        from config import SIGNIFICANCE_LEVEL as ALPHA  # noqa: E402
    except ImportError:
        ALPHA = 0.05

try:
    from config import RANDOM_SEED  # noqa: E402
except ImportError:
    RANDOM_SEED = 42

REGIONS = ('Eastern', 'Western')
N_BOOTSTRAP = 10000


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


def convergence_test(east, west, n_boot=N_BOOTSTRAP, seed=RANDOM_SEED):
    """RQ3: did the Eastern - Western gap shrink (convergence) or grow (divergence)?

    east / west: DataFrames with pre_mean and post_mean, one row per developer.
    Gap = mean(Eastern) - mean(Western) of developer-level means, per period.
    Convergence statistic = |post gap| - |pre gap|: negative means the regions
    moved closer together, positive means they moved apart. Its CI and p-value come
    from a bootstrap that resamples developers within each region (stratified), keeping
    each developer's pre/post pair together. The p-value is the two-sided bootstrap
    p, 2 * min(P(stat* <= 0), P(stat* >= 0)), floored at 1 / n_boot.
    """
    pre_t = welch_test(east['pre_mean'], west['pre_mean'])
    post_t = welch_test(east['post_mean'], west['post_mean'])
    row = {'n_eastern': pre_t['n_eastern'], 'n_western': pre_t['n_western'],
           'pre_eastern': pre_t['mean_change_eastern'],
           'pre_western': pre_t['mean_change_western'],
           'pre_gap': pre_t['diff_eastern_minus_western'],
           'pre_gap_ci_low': pre_t['ci_low'], 'pre_gap_ci_high': pre_t['ci_high'],
           'pre_gap_p': pre_t['p'],
           'post_eastern': post_t['mean_change_eastern'],
           'post_western': post_t['mean_change_western'],
           'post_gap': post_t['diff_eastern_minus_western'],
           'post_gap_ci_low': post_t['ci_low'], 'post_gap_ci_high': post_t['ci_high'],
           'post_gap_p': post_t['p']}
    row['gap_change'] = row['post_gap'] - row['pre_gap']
    row['abs_gap_change'] = abs(row['post_gap']) - abs(row['pre_gap'])

    ne, nw = row['n_eastern'], row['n_western']
    if ne < 2 or nw < 2:
        return {**row, 'abs_gap_change_ci_low': np.nan, 'abs_gap_change_ci_high': np.nan,
                'bootstrap_p': np.nan}
    rng = np.random.default_rng(seed)
    e_pre, e_post = east['pre_mean'].to_numpy(float), east['post_mean'].to_numpy(float)
    w_pre, w_post = west['pre_mean'].to_numpy(float), west['post_mean'].to_numpy(float)
    ie = rng.integers(0, ne, size=(n_boot, ne))
    iw = rng.integers(0, nw, size=(n_boot, nw))
    pre_gap = e_pre[ie].mean(axis=1) - w_pre[iw].mean(axis=1)
    post_gap = e_post[ie].mean(axis=1) - w_post[iw].mean(axis=1)
    stat = np.abs(post_gap) - np.abs(pre_gap)
    lo, hi = np.percentile(stat, [100 * ALPHA / 2, 100 * (1 - ALPHA / 2)])
    p = 2 * min((stat <= 0).mean(), (stat >= 0).mean())
    p = min(1.0, max(p, 1.0 / n_boot))
    return {**row, 'abs_gap_change_ci_low': lo, 'abs_gap_change_ci_high': hi,
            'bootstrap_p': p}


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

    # RQ3: convergence / divergence of the Eastern - Western gap; Holm across metrics
    rows = []
    for metric in metrics:
        sub = df[df.metric == metric]
        rows.append({'metric': metric,
                     **convergence_test(sub[sub.region == 'Eastern'],
                                        sub[sub.region == 'Western'])})
    rq3 = pd.DataFrame(rows)
    rq3['bootstrap_p_holm'] = holm(rq3['bootstrap_p'])
    sig = rq3['bootstrap_p_holm'] < ALPHA
    rq3['verdict'] = np.where(sig & (rq3['abs_gap_change'] < 0), 'converged',
                              np.where(sig & (rq3['abs_gap_change'] > 0), 'diverged',
                                       'no significant change'))
    rq3['direction'] = np.where(rq3['abs_gap_change'] < 0, 'closer', 'apart')
    rq3['n_bootstrap'] = N_BOOTSTRAP
    rq3.round(6).to_csv(out / 'rq3_convergence.csv', index=False)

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
    print('\nRQ3 convergence (gap = Eastern - Western; |post gap| - |pre gap| < 0 = closer):')
    print(rq3[['metric', 'pre_gap', 'pre_gap_p', 'post_gap', 'post_gap_p', 'abs_gap_change',
               'abs_gap_change_ci_low', 'abs_gap_change_ci_high', 'bootstrap_p',
               'bootstrap_p_holm', 'verdict']].round(4).to_string(index=False))
    print(f'\nWrote rq1_paired_tests.csv, rq2_welch_tests.csv and rq3_convergence.csv to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
