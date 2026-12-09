# Python Coding Characteristics Before and After ChatGPT

Code and aggregate results for the study *Python Coding Characteristics Before and After ChatGPT: An East–West Longitudinal Study of 802 GitHub Developers* (Shkoro, Krstikj, Mistry; Constructor University).

We followed the same 802 Python developers on GitHub (226 Eastern, 576 Western) for 24 months before and 24 months after ChatGPT's public release on 30 November 2022, and measured eight code characteristics each month.

- **RQ1.** How have developers' coding characteristics changed following the introduction of publicly available LLMs?
- **RQ2.** Do these changes differ between Eastern and Western developers?
- **RQ3.** Have Eastern and Western developers' coding characteristics converged or diverged?

The study measures associations with LLM availability, not verified LLM use or causal effects.

## Repository structure

```
config.py                                  shared settings: periods, cutoff-aligned months,
                                           country/region mapping, paths
Discovery of candidates and screening/
  discovery_phase1screening.py             developer discovery + pre-LLM screening (Phase 1)
  phase2screening.py                       post-LLM screening (Phase 2)
  screening_common.py                      shared thresholds, exclusions and GitHub/Git helpers
  test_screening.py                        unit tests
Code metrics/
  metrics_common.py                        shared extraction helpers (commits, exclusions,
                                           generated-code filter, monthly aggregation)
  complexity_pilot.py                      cyclomatic complexity (Radon)
  maintainability_pilot.py                 Maintainability Index (Radon)
  comment_ratio_monthly_final.py           comment ratio (tokenize + git blame)
  snake_case_share_monthly_final.py        snake_case share of function names
  metric_naming.py                         function name length, single-letter shares,
                                           variable name density
  run_extraction.ps1                       runs the full extraction in resumable batches
  prefetch_repos.py                        optional: clones repositories ahead of extraction
  build_panel.py                           merges extraction outputs into one panel + validation
  validate_metrics.py                      checks keys, month alignment and value bounds
  descriptive_statistics.py                sample sizes, coverage, developer pre/post averages
  hypothesis_tests.py                      RQ1 paired t-tests, RQ2 Welch tests, RQ3 bootstrap
  event_study.py                           developer fixed-effects event studies
  visualize_results.py                     figures
  test_metrics.py                          unit tests
results/
  tables/                                  aggregate results behind the paper's tables
  figures/                                 figures
```

## Data and privacy

Developers are identified only by salted, hashed IDs (`uid`).

**Not included:** the screening outputs (`Screening results/`), the extraction outputs (`Code metrics/out/`), the developer-month panel (`data/`) and the repository cache. These contain GitHub usernames and repository names and are kept private to protect the developers studied.

**Included:** aggregate tables and figures, plus `results/tables/developer_prepost.csv`, which holds each developer's anonymised pre- and post-period averages (hashed ID, country, region, metric values).

As a result, the extraction and analysis pipeline cannot be rerun from this repository alone. Running discovery and screening again would select a different sample, because GitHub profiles and repositories have changed since the original run.

## Requirements

- Python 3.10+ and Git
- `pip install requests radon pandas numpy scipy matplotlib`
- A GitHub personal access token in the `GITHUB_TOKEN` environment variable
- For screening, a secret salt in `STUDY_SALT` (used to hash usernames; Phase 1 and Phase 2 must use the same salt)

Commands below are for Windows PowerShell.

## Pipeline

### 1. Discovery and screening

Run from `Discovery of candidates and screening/`:

```powershell
$env:GITHUB_TOKEN = "your_token"
$env:STUDY_SALT   = "your_secret_salt"

# Discovery: candidates by location, she/her or he/him pronouns, account age, recent activity
python discovery_phase1screening.py discover --out pronoun_users.csv
```

Discovery searches all twelve countries (`--only "India"` restricts it to one). The original run kept one candidate list per region (`pronoun_users_eastern_v2.csv`, `pronoun_users_western_v2.csv`). Each region is then screened separately; for Eastern:

```powershell
# Phase 1: pre-LLM screening
python discovery_phase1screening.py screen --candidates pronoun_users_eastern_v2.csv `
  --log prescreen1_eastern_v2_log.csv --manifest prescreen1_eastern_v2_manifest.csv `
  --passed prescreen1_eastern_v2_passed.csv

# Phase 2: post-LLM screening of Phase 1 passers (same STUDY_SALT)
python phase2screening.py --candidates prescreen1_eastern_v2_passed.csv `
  --log prescreen2_eastern_v2_log.csv --manifest prescreen2_eastern_v2_manifest.csv `
  --passed prescreen2_eastern_v2_passed.csv
```

Repeat with `western` for the Western region. Runs are resumable: results are stored in a SQLite file next to the log, and rerunning the same command continues where it stopped.

The screening criteria are described in Section 3.3 of the paper and defined in `screening_common.py`. The extraction reads three of these files per region from `Screening results/<Region>/`:

```
prescreen2_<region>_v2_passed.csv
prescreen1_<region>_v2_manifest.csv
prescreen2_<region>_v2_manifest.csv
```

### 2. Metric extraction

Run from `Code metrics/`:

```powershell
$env:GITHUB_TOKEN = "your_token"
python prefetch_repos.py --region Western --batches 1          # optional
powershell -ExecutionPolicy Bypass -File .\run_extraction.ps1 -Metrics complexity,maintainability,comment,snake,naming
```

Developers are processed in batches of 150; finished batches are skipped, so after an interruption the same command can be run again. Outputs go to `Code metrics/out/`.

### 3. Panel, statistics and figures

Run from `Code metrics/`:

```powershell
python build_panel.py                    # data/developer_month_panel.csv + validation
python descriptive_statistics.py
python hypothesis_tests.py
python event_study.py
python event_study.py --quarterly        # robustness check
python visualize_results.py
python visualize_results.py --quarterly
```

### Tests

```powershell
cd "Code metrics";  python -m unittest -v test_metrics
cd "..\Discovery of candidates and screening";  python -m unittest -v test_screening
```

## Where the paper's results come from

| Paper | File |
|---|---|
| Section 4.1, sample and coverage | `results/tables/sample_sizes.csv`, `monthly_coverage.csv` |
| Table 2 (RQ1, paired t-tests) | `results/tables/rq1_paired_tests.csv` |
| Table 3 (RQ2, Welch tests) | `results/tables/rq2_welch_tests.csv` |
| Table 3 (RQ3, regional gaps and bootstrap) | `results/tables/rq3_convergence.csv` |
| Event-study results (Sections 4.2–4.3) | `results/tables/event_study_summary.csv`, `event_study_summary_quarterly.csv` |
| Figure 1 | `results/figures/event_study_overall.png` |
| Figure 2 | `results/figures/regional_gap.png` |

## Study settings

- Pre-LLM period: 30 Nov 2020 – 29 Nov 2022; post-LLM period: 30 Nov 2022 – 29 Nov 2024 (UTC)
- 48 cutoff-aligned months (relative months −24 to 23), event-study reference month −1
- Western: USA, Canada, UK, Germany, France. Eastern: China, India, Japan, South Korea, Indonesia, Vietnam, Russia
- Significance level 0.05, Holm correction across the eight metrics within each scope
