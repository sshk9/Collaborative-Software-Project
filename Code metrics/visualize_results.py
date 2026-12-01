#!/usr/bin/env python3
"""Research figures from the descriptive and event-study tables.

Input (results/tables/; from descriptive_statistics.py and event_study.py):
  monthly_coverage.csv (or quarterly_coverage.csv), developer_prepost.csv,
  event_study_overall*.csv, event_study_regional*.csv

Output (results/figures/; suffix _quarterly with --quarterly), one panel per metric:
  trends_by_region.png       mean per month by region with 95% CI band (RQ1/RQ2)
  regional_gap.png           Eastern - Western mean per month with 95% CI (RQ3)
  event_study_overall.png    event-time coefficients with 95% CI, ref = -1 (RQ1)
  event_study_regional.png   Eastern x event-time coefficients with 95% CI (RQ3)
  prepost_distributions.png  developer-level pre and post means by region
                             (developers observed in both periods; RQ1/RQ2)

Monthly CIs are mean +/- 1.96 * SD / sqrt(developers) and are descriptive only;
inference comes from hypothesis_tests.py and event_study.py. Any input file that is
missing is skipped with a note.

Usage (from "Code metrics"):  python visualize_results.py   [--quarterly]
Requires: pip install pandas matplotlib
"""
import argparse
import math
import sys
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if not (HERE / 'config.py').is_file() else HERE
sys.path.insert(0, str(ROOT))
from config import TABLES_DIR  # noqa: E402

LABELS = {
    'mean_cc': 'Cyclomatic complexity (mean)',
    'mean_mi': 'Maintainability Index (mean)',
    'comment_ratio': 'Comment ratio',
    'snake_case_share': 'snake_case share',
    'func_name_len_mean': 'Function name length (mean)',
    'var_single_share': 'Single-letter variable share',
    'var_single_share_noidiom': 'Single-letter variable share (excl. idioms)',
    'var_name_density': 'Variable name density',
}
ORDER = list(LABELS)
# Region identity: colour + line style + marker, so it never relies on colour alone.
STYLE = {'Eastern': dict(color='#257de0', ls='-', marker='o'),
         'Western': dict(color='#f47230', ls='--', marker='s')}
INK, MUTED, GRID = '#1f1f1f', '#6b6b6b', '#e6e6e6'
NEUTRAL = '#1b64be'

plt.rcParams.update({
    'font.size': 9, 'axes.titlesize': 10, 'axes.titleweight': 'bold',
    'axes.edgecolor': MUTED, 'axes.labelcolor': INK, 'xtick.color': MUTED,
    'ytick.color': MUTED, 'axes.spines.top': False, 'axes.spines.right': False,
    'axes.grid': True, 'axes.grid.axis': 'y', 'grid.color': GRID, 'grid.linewidth': 0.8,
    'axes.axisbelow': True, 'figure.facecolor': 'white', 'savefig.dpi': 200,
})


def metric_order(names):
    return [m for m in ORDER if m in set(names)] + sorted(set(names) - set(ORDER))


def grid(n, title):
    ncols = 2 if n > 1 else 1
    nrows = math.ceil(n / ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(5.5 * ncols, 3.0 * nrows + 0.6), squeeze=False)
    for ax in axes.flat[n:]:
        ax.set_visible(False)
    fig.suptitle(title, fontsize=12, fontweight='bold', color=INK, y=0.995)
    return fig, axes.flat


def cutoff(ax, time_label):
    ax.axvline(-0.5, color=MUTED, lw=1, ls=':')
    ax.set_xlabel(f'{time_label} relative to cutoff (30 Nov 2022)')


def save(fig, path, legend_handles=None):
    if legend_handles:
        fig.legend(handles=legend_handles, loc='upper center', ncol=len(legend_handles),
                   frameon=False, bbox_to_anchor=(0.5, 0.965))
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(path)
    plt.close(fig)
    print(f'  wrote {path}')


def region_handles():
    return [plt.Line2D([], [], lw=1.8, markersize=4, label=r, **s) for r, s in STYLE.items()]


def plot_trends(cov, tcol, tlabel, path):
    metrics = metric_order(cov['metric'].unique())
    fig, axes = grid(len(metrics), 'Monthly mean by region (95% CI)'
                     if tcol == 'relative_month' else 'Quarterly mean by region (95% CI)')
    for ax, m in zip(axes, metrics):
        for region, s in STYLE.items():
            d = cov[(cov.metric == m) & (cov.region == region)].sort_values(tcol)
            if d.empty:
                continue
            half = 1.96 * d['sd'] / np.sqrt(d['developers'])
            ax.fill_between(d[tcol], d['mean'] - half, d['mean'] + half,
                            color=s['color'], alpha=0.15, lw=0)
            ax.plot(d[tcol], d['mean'], lw=1.5, markersize=3, **s)
        cutoff(ax, tlabel)
        ax.set_title(LABELS.get(m, m))
    save(fig, path, region_handles())


def plot_gap(cov, tcol, tlabel, path):
    metrics = metric_order(cov['metric'].unique())
    fig, axes = grid(len(metrics), 'Eastern minus Western mean (95% CI)')
    for ax, m in zip(axes, metrics):
        d = cov[cov.metric == m]
        e = d[d.region == 'Eastern'].set_index(tcol)
        w = d[d.region == 'Western'].set_index(tcol)
        idx = e.index.intersection(w.index).sort_values()
        if len(idx) == 0:
            continue
        gap = e.loc[idx, 'mean'] - w.loc[idx, 'mean']
        se = np.sqrt(e.loc[idx, 'sd'] ** 2 / e.loc[idx, 'developers']
                     + w.loc[idx, 'sd'] ** 2 / w.loc[idx, 'developers'])
        ax.fill_between(idx, gap - 1.96 * se, gap + 1.96 * se, color=NEUTRAL, alpha=0.15, lw=0)
        ax.plot(idx, gap, color=NEUTRAL, lw=1.5, marker='o', markersize=3)
        ax.axhline(0, color=INK, lw=0.8)
        cutoff(ax, tlabel)
        ax.set_title(LABELS.get(m, m))
    save(fig, path)


def plot_event(es, title, tlabel, path):
    metrics = metric_order(es['metric'].unique())
    fig, axes = grid(len(metrics), title)
    for ax, m in zip(axes, metrics):
        d = es[es.metric == m].sort_values('event_time')
        est = d[d.event_time != -1]
        ax.errorbar(est['event_time'], est['coef'],
                    yerr=[est['coef'] - est['ci_low'], est['ci_high'] - est['coef']],
                    fmt='o', color=NEUTRAL, ecolor=NEUTRAL, elinewidth=1, capsize=0, markersize=3.5)
        ax.plot([-1], [0], marker='o', mfc='white', mec=INK, markersize=5, ls='none',
                label='Reference (−1)')
        ax.axhline(0, color=INK, lw=0.8)
        cutoff(ax, tlabel)
        ax.set_title(LABELS.get(m, m))
    handles = [plt.Line2D([], [], color=NEUTRAL, marker='o', markersize=4, label='Coefficient, 95% CI'),
               plt.Line2D([], [], color=INK, marker='o', mfc='white', ls='none', markersize=5,
                          label='Reference period (−1)')]
    save(fig, path, handles)


def plot_prepost(pp, path):
    pp = pp[pp['in_both_periods'].astype(str).str.lower().isin(['true', '1'])]
    metrics = metric_order(pp['metric'].unique())
    fig, axes = grid(len(metrics), 'Developer-level means before and after the cutoff')
    for ax, m in zip(axes, metrics):
        d = pp[pp.metric == m]
        data, colors, labels, hatch = [], [], [], []
        for region in STYLE:
            r = d[d.region == region]
            for period in ('pre', 'post'):
                data.append(r[f'{period}_mean'].dropna().to_numpy())
                colors.append(STYLE[region]['color'])
                labels.append(f'{region[0]} {period}\n(n={len(r)})')
                hatch.append(period == 'post')
        if not any(len(x) for x in data):
            continue
        bp = ax.boxplot(data, patch_artist=True, widths=0.6, showfliers=False,
                        medianprops=dict(color=INK, lw=1.5))
        for box, c, post in zip(bp['boxes'], colors, hatch):
            box.set(facecolor=c if post else 'white', edgecolor=c, lw=1.5,
                    alpha=0.85 if post else 1)
        ax.set_xticks(range(1, len(labels) + 1))
        ax.set_xticklabels(labels)
        ax.set_title(LABELS.get(m, m))
    handles = [plt.Rectangle((0, 0), 1, 1, facecolor='white', edgecolor=MUTED, label='Pre (outline)'),
               plt.Rectangle((0, 0), 1, 1, facecolor=MUTED, edgecolor=MUTED, label='Post (filled)'),
               *[plt.Rectangle((0, 0), 1, 1, facecolor=s['color'], label=r) for r, s in STYLE.items()]]
    save(fig, path, handles)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--tables-dir', default=str(TABLES_DIR))
    ap.add_argument('--figures-dir', default=str(Path(TABLES_DIR).parent / 'figures'))
    ap.add_argument('--quarterly', action='store_true')
    args = ap.parse_args()

    tables, figs = Path(args.tables_dir), Path(args.figures_dir)
    figs.mkdir(parents=True, exist_ok=True)
    q = args.quarterly
    sfx = '_quarterly' if q else ''
    tcol, tlabel = ('relative_quarter', 'Quarter') if q else ('relative_month', 'Month')

    def load(name):
        p = tables / name
        if not p.is_file():
            print(f'  NOTE: {p} not found; skipped')
            return None
        return pd.read_csv(p, dtype={'uid': str})

    cov = load('quarterly_coverage.csv' if q else 'monthly_coverage.csv')
    if cov is not None:
        plot_trends(cov, tcol, tlabel, figs / f'trends_by_region{sfx}.png')
        plot_gap(cov, tcol, tlabel, figs / f'regional_gap{sfx}.png')
    es = load(f'event_study_overall{sfx}.csv')
    if es is not None and not es.empty:
        plot_event(es, 'Event study: change relative to period −1 (developer FE)', tlabel,
                   figs / f'event_study_overall{sfx}.png')
    es = load(f'event_study_regional{sfx}.csv')
    if es is not None and not es.empty:
        plot_event(es, 'Event study: Eastern − Western change relative to period −1', tlabel,
                   figs / f'event_study_regional{sfx}.png')
    if not q:
        pp = load('developer_prepost.csv')
        if pp is not None:
            plot_prepost(pp, figs / 'prepost_distributions.png')
    return 0


if __name__ == '__main__':
    sys.exit(main())
