"""Shared research settings for metric extraction and analysis.

Screening defaults and exclusions remain in screening_common.py.
This module has no side effects and does not change existing screening runs.
"""

from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# 1. Research observation periods (inclusive, UTC)
PRE_START = date(2020, 11, 30)
PRE_END = date(2022, 11, 29)
POST_START = date(2022, 11, 30)
POST_END = date(2024, 11, 29)
LLM_CUTOFF = POST_START
TIMEZONE = "UTC"
MONTHS_PER_PERIOD = 24
TOTAL_MONTHS = 48
MONTH_ANCHOR_DAY = 30


def month_boundary(relative_month: int) -> date:
    """Return the start of a cutoff-aligned month, clamped for short months."""
    year, month = divmod(LLM_CUTOFF.year * 12 + LLM_CUTOFF.month - 1 + relative_month, 12)
    month += 1
    return date(year, month, min(MONTH_ANCHOR_DAY, monthrange(year, month)[1]))


def month_bounds(relative_month: int) -> tuple[date, date]:
    """Return inclusive start and end dates of a study month (-24 to 23)."""
    if not -MONTHS_PER_PERIOD <= relative_month < MONTHS_PER_PERIOD:
        raise ValueError("Month outside study window")
    return month_boundary(relative_month), month_boundary(relative_month + 1) - timedelta(days=1)


def get_relative_month(day: date) -> int:
    """Map a UTC calendar date to its study month; reject out-of-window dates."""
    if not PRE_START <= day <= POST_END:
        raise ValueError("Date outside study window")
    offset = (day.year - LLM_CUTOFF.year) * 12 + day.month - LLM_CUTOFF.month
    return offset - int(day < month_boundary(offset))


# 2. Shared interval helpers
UTC = timezone.utc


def get_relative_month_from_timestamp(timestamp: datetime) -> int:
    """Assign a timezone-aware commit timestamp to a UTC study month."""
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Commit timestamp must be timezone-aware")
    return get_relative_month(timestamp.astimezone(UTC).date())


def month_label(relative_month: int) -> str:
    """ISO start date of the aligned interval; not a calendar-month label."""
    return month_bounds(relative_month)[0].isoformat()


def month_period(relative_month: int) -> str:
    """Return the screening-compatible period label."""
    month_bounds(relative_month)  # validate range
    return "pre" if relative_month < 0 else "post"


RELATIVE_MONTHS = tuple(range(-MONTHS_PER_PERIOD, MONTHS_PER_PERIOD))

# 3. Geographical classification (study-specific grouping)
WESTERN_COUNTRIES = ("USA", "Canada", "UK", "Germany", "France")
EASTERN_COUNTRIES = ("China", "India", "Japan", "South Korea", "Indonesia", "Vietnam", "Russia")
EXCLUDED_COUNTRIES = ("Brazil",)
COUNTRIES = WESTERN_COUNTRIES + EASTERN_COUNTRIES
COUNTRY_TO_REGION = {
    **{country: "Western" for country in WESTERN_COUNTRIES},
    **{country: "Eastern" for country in EASTERN_COUNTRIES},
}

# 4. Sampling and reproducibility - including all developers who passed both screenings
PRONOUN_GROUPS = ("masculine", "feminine")
RANDOM_SEED = 42

# 5. Metric extraction and data format
OBSERVATION_FREQUENCY = "monthly"
MONTH_ALIGNMENT = "cutoff"
MISSING_METRIC_VALUE = float("nan")
DEVELOPER_ID_COLUMN = "uid"
USERNAME_COLUMN = "username"
GROUP_COLUMN = "group"
COUNTRY_COLUMN = "country"
REGION_COLUMN = "region"
MONTH_COLUMN = "month"
PERIOD_COLUMN = "period"
RELATIVE_MONTH_COLUMN = "relative_month"
PANEL_KEY_COLUMNS = (DEVELOPER_ID_COLUMN, RELATIVE_MONTH_COLUMN)
METRIC_COLUMNS = (
    "mean_cc", "mean_mi", "comment_ratio", "snake_case_share",
    "func_name_len_mean", "var_single_share", "var_single_share_noidiom", "var_name_density",
)
COMMON_MONTHLY_COLUMNS = (
    DEVELOPER_ID_COLUMN, COUNTRY_COLUMN, REGION_COLUMN, GROUP_COLUMN,
    PERIOD_COLUMN, MONTH_COLUMN, RELATIVE_MONTH_COLUMN,
)

# 6. Statistical analysis
SIGNIFICANCE_LEVEL = 0.05
CONFIDENCE_LEVEL = 1 - SIGNIFICANCE_LEVEL
EVENT_STUDY_REFERENCE_MONTH = -1

# 7. Project paths
PROJECT_ROOT = Path(__file__).resolve().parent
SCREENING_DIR = PROJECT_ROOT / "Discovery of candidates and screening"
METRICS_DIR = PROJECT_ROOT / "Code metrics"
DATA_DIR = PROJECT_ROOT / "data"
# Proposed output directories; existing screening CSVs are not moved.
SCREENING_OUTPUT_DIR = DATA_DIR / "screening"
METRICS_OUTPUT_DIR = DATA_DIR / "metrics"
REPO_CACHE_DIR = PROJECT_ROOT / "repo_cache"
RESULTS_DIR = PROJECT_ROOT / "results"
FIGURES_DIR = RESULTS_DIR / "figures"
TABLES_DIR = RESULTS_DIR / "tables"
PANEL_DATA_PATH = DATA_DIR / "developer_month_panel.csv"
