#!/usr/bin/env python3
"""Event-study models around the ChatGPT cutoff (RQ1 over time, RQ3).

Input:  data/developer_month_panel.csv   (from build_panel.py)

Models, estimated separately for each metric (one observation per developer-month,
missing months stay missing; unweighted):
  overall   y_it = a_i + sum_{k != -1} b_k * 1[event_time = k] + e_it
            Developer FE + event-time dummies. b_k = change relative to month -1.
  regional  y_it = a_i + g_t + sum_{k != -1} d_k * Eastern_i * 1[event_time = k] + e_it
            Developer FE + month FE + Eastern x event-time interactions.
            d_k = Eastern-Western gap at k minus the gap at month -1 (RQ3:
            d_k > 0 after the cutoff means the Eastern value rose relative to Western).
            Because every developer shares the same cutoff, month FE and common
            event-time dummies are the same thing, so only the interactions are reported.

Standard errors are clustered by developer (Stata xtreg-fe small-sample factor
G/(G-1) * (N-1)/(N-K)); p-values and CIs use t with G-1 df. Developers with only one
observation in a model carry no within-developer information and are dropped.

Output (results/tables/; suffix _quarterly with --quarterly):
  event_study_overall.csv    metric, event_time, coef, se, ci_low, ci_high, p, n_obs
  event_study_regional.csv   same for the Eastern x event-time interactions
                             (n_obs_eastern / n_obs_western per event time)
  event_study_summary.csv    per metric x model: N, developers, pre-trend joint test
                             (all pre-cutoff coefficients = 0, Hotelling-corrected F test),
                             prepost_diff (mean post-cutoff minus mean pre-cutoff period,
                             the main summary) and post_avg (mean post-cutoff coefficient
                             relative to the reference period alone), each with SE, CI and p

--quarterly aggregates to developer-quarter means first (quarter -1 = months -3..-1,
reference quarter -1); use it as a robustness check if months are sparse.

Usage (from "Code metrics"):  python event_study.py   [--quarterly]
Requires: pip install pandas numpy scipy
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
from config import DATA_DIR, TABLES_DIR  # noqa: E402

try:
    from config import PANEL_DATA_PATH  # noqa: E402
except ImportError:
    PANEL_DATA_PATH = Path(DATA_DIR) / 'developer_month_panel.csv'
try:
    from config import ALPHA  # noqa: E402
except ImportError:
    ALPHA = 0.05

REF = -1
METRICS = ['mean_cc', 'mean_mi', 'comment_ratio', 'snake_case_share', 'func_name_len_mean',
           'var_single_share', 'var_single_share_noidiom', 'var_name_density']


def fe_cluster_ols(df, cols, y='value', uid='uid'):
    """OLS of y on cols with developer FE (within transform), developer-clustered V."""
    n_per = df.groupby(uid)[y].transform('size')
    df = df[n_per > 1]
    Xraw = df[cols].astype(float)
    X = (Xraw - Xraw.groupby(df[uid]).transform('mean')).to_numpy()
    yv = df[y].to_numpy(float)
    yv = yv - pd.Series(yv, index=df.index).groupby(df[uid]).transform('mean').to_numpy()
    keep = np.abs(X).sum(axis=0) > 1e-12          # event times with no usable variation
    X, cols = X[:, keep], [c for c, k in zip(cols, keep) if k]
    N, K = X.shape
    G = df[uid].nunique()
    if K == 0 or G < 2 or N - K <= 0:
        return None
    XtX_inv = np.linalg.pinv(X.T @ X)
    b = XtX_inv @ X.T @ yv
    e = yv - X @ b
    S = pd.DataFrame(X * e[:, None]).groupby(df[uid].to_numpy()).sum().to_numpy()
    V = (G / (G - 1)) * ((N - 1) / (N - K)) * XtX_inv @ (S.T @ S) @ XtX_inv
    return {'cols': cols, 'b': b, 'V': V, 'N': N, 'G': G, 'df': df}


def coef_table(fit, prefix, metric, count_fn):
    tcrit = stats.t.ppf(1 - ALPHA / 2, fit['G'] - 1)
    rows = []
    for j, c in enumerate(fit['cols']):
        if not c.startswith(prefix):
            continue
        k = int(c[len(prefix):])
        b, se = fit['b'][j], np.sqrt(max(fit['V'][j, j], 0))
        p = 2 * stats.t.sf(abs(b / se), fit['G'] - 1) if se > 0 else np.nan
        rows.append({'metric': metric, 'event_time': k, 'coef': b, 'se': se,
                     'ci_low': b - tcrit * se, 'ci_high': b + tcrit * se, 'p': p,
                     **count_fn(k)})
    rows.append({'metric': metric, 'event_time': REF, 'coef': 0.0, 'se': 0.0, 'ci_low': 0.0,
                 'ci_high': 0.0, 'p': np.nan, **count_fn(REF)})
    return sorted(rows, key=lambda r: r['event_time'])


def summary_row(fit, prefix, metric, model):
    idx = {int(c[len(prefix):]): j for j, c in enumerate(fit['cols']) if c.startswith(prefix)}
    pre = [j for k, j in idx.items() if k < 0]
    post = [j for k, j in idx.items() if k >= 0]
    b, V, G = fit['b'], fit['V'], fit['G']
    row = {'metric': metric, 'model': model, 'n_obs': fit['N'], 'n_developers': G}
    if pre:
        # Cluster-robust Wald test with the Hotelling T^2 small-sample correction:
        # F = W (G - q) / (q (G - 1)) ~ F(q, G - q). The uncorrected W/q ~ F(q, G - 1)
        # over-rejects when q (number of pre-cutoff periods) is large relative to G.
        q = len(pre)
        bp, Vp = b[pre], V[np.ix_(pre, pre)]
        W = float(bp @ np.linalg.pinv(Vp) @ bp)
        if G - q > 0:
            F = W * (G - q) / (q * (G - 1))
            row.update(pretrend_F=F, pretrend_df1=q, pretrend_df2=G - q,
                       pretrend_p=stats.f.sf(F, q, G - q))
        else:
            row.update(pretrend_F=np.nan, pretrend_df1=q, pretrend_df2=np.nan, pretrend_p=np.nan)
    if post:
        L = np.zeros(len(b))
        L[post] = 1 / len(post)
        est, se = float(L @ b), float(np.sqrt(max(L @ V @ L, 0)))
        tcrit = stats.t.ppf(1 - ALPHA / 2, G - 1)
        row.update(post_avg=est, post_avg_se=se, post_avg_ci_low=est - tcrit * se,
                   post_avg_ci_high=est + tcrit * se,
                   post_avg_p=2 * stats.t.sf(abs(est / se), G - 1) if se > 0 else np.nan)
    if pre and post:
        # Main summary: mean of all post-cutoff coefficients minus mean of all pre-cutoff
        # periods (the reference period counts as a pre period with coefficient 0).
        # Unlike post_avg, it does not hinge on the single, noisy reference period.
        L = np.zeros(len(b))
        L[post] = 1 / len(post)
        L[pre] = -1 / (len(pre) + 1)
        est, se = float(L @ b), float(np.sqrt(max(L @ V @ L, 0)))
        tcrit = stats.t.ppf(1 - ALPHA / 2, G - 1)
        row.update(prepost_diff=est, prepost_diff_se=se, prepost_diff_ci_low=est - tcrit * se,
                   prepost_diff_ci_high=est + tcrit * se,
                   prepost_diff_p=2 * stats.t.sf(abs(est / se), G - 1) if se > 0 else np.nan)
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--panel', default=str(PANEL_DATA_PATH))
    ap.add_argument('--tables-dir', default=str(TABLES_DIR))
    ap.add_argument('--quarterly', action='store_true', help='aggregate to developer-quarters')
    args = ap.parse_args()

    panel = pd.read_csv(args.panel, dtype={'uid': str})
    metrics = [m for m in METRICS if m in panel.columns]
    if not metrics:
        sys.exit('No known metric columns found in the panel.')
    out = Path(args.tables_dir)
    out.mkdir(parents=True, exist_ok=True)
    suffix = '_quarterly' if args.quarterly else ''

    overall, regional, summary = [], [], []
    for metric in metrics:
        d = panel[['uid', 'region', 'relative_month', metric]].dropna(subset=[metric])
        d = d.rename(columns={metric: 'value'})
        d['event_time'] = d['relative_month'].astype(int)
        if args.quarterly:
            d['event_time'] = d['event_time'] // 3
            d = d.groupby(['uid', 'region', 'event_time'], as_index=False)['value'].mean()
        d = d.reset_index(drop=True)
        times = sorted(t for t in d['event_time'].unique() if t != REF)
        if REF not in set(d['event_time']):
            print(f'WARNING {metric}: no observations at reference period {REF}; skipped')
            continue
        east = (d['region'] == 'Eastern').astype(float)
        for t in times:
            d[f'et_{t}'] = (d['event_time'] == t).astype(float)
            d[f'ex_{t}'] = east * d[f'et_{t}']
        et_cols = [f'et_{t}' for t in times]
        ex_cols = [f'ex_{t}' for t in times]

        fit = fe_cluster_ols(d, et_cols)
        if fit:
            used = fit['df']
            cnt = used.groupby('event_time').size()
            overall += coef_table(fit, 'et_', metric, lambda k: {'n_obs': int(cnt.get(k, 0))})
            summary.append(summary_row(fit, 'et_', metric, 'overall'))
        else:
            print(f'WARNING {metric}: overall model could not be estimated')

        fit = fe_cluster_ols(d, et_cols + ex_cols)
        if fit:
            used = fit['df']
            ce = used[used.region == 'Eastern'].groupby('event_time').size()
            cw = used[used.region == 'Western'].groupby('event_time').size()
            regional += coef_table(fit, 'ex_', metric,
                                   lambda k: {'n_obs_eastern': int(ce.get(k, 0)),
                                              'n_obs_western': int(cw.get(k, 0))})
            summary.append(summary_row(fit, 'ex_', metric, 'regional_eastern_x_event'))
        else:
            print(f'WARNING {metric}: regional model could not be estimated')

    pd.DataFrame(overall).round(6).to_csv(out / f'event_study_overall{suffix}.csv', index=False)
    pd.DataFrame(regional).round(6).to_csv(out / f'event_study_regional{suffix}.csv', index=False)
    summ = pd.DataFrame(summary)
    summ.round(6).to_csv(out / f'event_study_summary{suffix}.csv', index=False)

    pd.set_option('display.width', 200)
    cols = [c for c in ['metric', 'model', 'n_obs', 'n_developers', 'pretrend_p', 'prepost_diff',
                        'prepost_diff_ci_low', 'prepost_diff_ci_high', 'prepost_diff_p', 'post_avg',
                        'post_avg_p'] if c in summ.columns]
    print(summ[cols].round(4).to_string(index=False))
    print(f'\nWrote event_study_overall{suffix}.csv, event_study_regional{suffix}.csv, '
          f'event_study_summary{suffix}.csv to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
