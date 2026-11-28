#!/usr/bin/env python3
"""
comment_ratio_monthly.py

What this script does
---------------------
This script calculates COMMENT RATIO for each developer, for each cutoff-aligned study month,
separately for the PRE and POST periods.

PRE and POST periods are defined in config.py.

For each month it:
1. finds commits attributed to the developer in qualifying repositories,
2. skips merge commits,
3. finds Python files added or modified by those commits,
4. keeps the latest observed version of each touched file in that month,
5. uses Git blame on that final monthly file version to keep only physical lines
   attributable to the developer's qualifying commits from that month,
6. counts how many of those lines contain Python comments.

Monthly metric:

    metric_value = comment_lines / physical_lines

The monthly CSV uses the common event-study columns:
    uid, username, country, region, group, period, month, relative_month,
    n_observations, metric_value

For this metric:
    n_observations = physical_lines
    numerator      = comment_lines
    denominator    = physical_lines

Months with no observable developer-attributed Python lines are MISSING, not 0.

Paper basis
-----------
Comment ratio is motivated by:
Xu et al. (2026), "code-transformed: The Influence of Large Language Models on Code"

Important
---------
- Inline comments count.
- Docstrings do not count as comments because Python treats them as strings.
- Repository code is NEVER executed.
- Only lines still present in the latest monthly version of a touched file are measured.
- GitHub commit retrieval uses the GitHub author-login filter.
- Month assignment uses the commit timestamp returned by GitHub, matching the
  team's pilot workflow.
- Review the coverage and errors CSVs before interpreting trends.

Requirements:
    pip install requests

Environment:
    GITHUB_TOKEN must be set for real GitHub runs.
"""

from __future__ import annotations

import argparse
import ast
import io
import os
import re
import sys
import tokenize
from collections import defaultdict
from pathlib import Path

import requests

from metrics_common import (
    PERIODS, git, read_csv, pick, build_manifest_map, ensure_repo,
    commit_list, tracked_python_files, source_at, write_rows,
    aligned_month, monthly_metadata,
)
from config import COUNTRY_TO_REGION, get_relative_month
from datetime import date


def ensure_commit(repo_path, sha):
    exists = (
        git(
            "cat-file",
            "-e",
            sha + "^{commit}",
            cwd=repo_path,
            check=False,
        )
        == ""
    )
    if exists:
        return True

    git(
        "fetch",
        "--quiet",
        "origin",
        sha,
        cwd=repo_path,
        check=False,
    )

    return (
        git(
            "cat-file",
            "-e",
            sha + "^{commit}",
            cwd=repo_path,
            check=False,
        )
        == ""
    )


def comment_line_numbers(source):
    """
    Return physical line numbers that contain Python COMMENT tokens.
    """
    ast.parse(source)

    comments = set()

    for token in tokenize.generate_tokens(
        io.StringIO(source).readline
    ):
        if token.type == tokenize.COMMENT:
            comments.add(token.start[0])

    return comments


def blame_line_shas(repo_path, sha, path):
    """
    Return a list where index i corresponds to final file line i+1 and
    the value is the commit SHA blamed for that line.
    """
    output = git(
        "blame",
        "--root",
        "--line-porcelain",
        sha,
        "--",
        path,
        cwd=repo_path,
    )

    blamed = []
    current_sha = None
    remaining = 0

    header_re = re.compile(
        r"^([0-9a-fA-F]{7,40})\s+\d+\s+\d+(?:\s+(\d+))?$"
    )

    for raw in output.splitlines():
        match = header_re.match(raw)
        if match:
            current_sha = match.group(1).lower()
            remaining = int(match.group(2) or 1)
            continue

        if raw.startswith("\t") and current_sha:
            blamed.append(current_sha)
            remaining -= 1
            if remaining <= 0:
                current_sha = None

    return blamed


def self_test():
    source = """# first comment
x = 1  # inline
""" + '"""docstring"""' + """
y = 2
"""

    comments = comment_line_numbers(source)

    assert comments == {1, 2}, comments

    print("SELF-TEST PASSED")
    print("Expected comment-token lines: [1, 2]")
    print("Docstring line is correctly NOT counted as a comment.")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--passed",
        default="prescreen2_no_weeks_passed.csv",
        help="CSV containing developers who passed screening.",
    )

    parser.add_argument(
        "--manifest",
        action="append",
        help=(
            "Qualifying repository manifest CSV. "
            "Repeat this option for multiple manifests."
        ),
    )

    parser.add_argument(
        "--user",
        action="append",
        help=(
            "GitHub username to analyze. Repeat for multiple users. "
            "Otherwise the first --limit passed developers are used."
        ),
    )

    parser.add_argument("--limit", type=int, default=None, help="Optional pilot limit on developers.")

    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        help=(
            "Explicit owner/repo for a single-user test. "
            "Repeatable."
        ),
    )

    parser.add_argument(
        "--repo-cache",
        default="repo_cache",
    )

    parser.add_argument(
        "--clone-missing",
        action="store_true",
    )

    parser.add_argument(
        "--max-repos",
        type=int,
        default=None,
        help="Optional pilot limit on repositories per developer.",
    )

    parser.add_argument(
        "--max-pages",
        type=int,
        default=10,
        help="Maximum 100-commit API pages per repo/period.",
    )


    parser.add_argument(
        "--output",
        default="comment_ratio",
    )

    parser.add_argument(
        "--self-test",
        action="store_true",
    )

    args = parser.parse_args()

    if args.self_test:
        return self_test()

    if (
        (args.limit is not None and args.limit < 1)
        or (args.max_repos is not None and args.max_repos < 1)
        or args.max_pages < 1
    ):
        parser.error(
            "limit, max-repos, and max-pages must be positive"
        )


    if not os.environ.get("GITHUB_TOKEN"):
        parser.error(
            "GITHUB_TOKEN environment variable is required."
        )

    candidates = read_csv(args.passed)

    candidate_map = {}

    for row in candidates:
        login = pick(
            row,
            "login",
            "username",
            "github_login",
            "user",
            "developer",
        )

        if login:
            candidate_map[login.lower()] = row

    if args.user:
        selected = [
            user
            for user in args.user
            if user.lower() in candidate_map
        ]

        missing = [
            user
            for user in args.user
            if user.lower() not in candidate_map
        ]

        if missing:
            parser.error(
                "Not found in passed CSV: "
                + ", ".join(missing)
            )
    else:
        selected = list(candidate_map)[: args.limit]

    if not selected:
        parser.error(
            "No usernames found. Check the passed CSV login column."
        )

    if args.repo and len(selected) != 1:
        parser.error(
            "--repo may only be used with one selected --user."
        )

    manifest_map = defaultdict(set)
    for manifest in args.manifest or []:
        for key, repos in build_manifest_map(manifest).items():
            manifest_map[key].update(repos)

    session = requests.Session()
    session.headers.update(
        {
            "Authorization": (
                "Bearer " + os.environ["GITHUB_TOKEN"]
            ),
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
    )

    cache_root = Path(args.repo_cache)

    # Latest touched file version for each developer/month/repo/path.
    # Value stores the latest commit SHA and timestamp.
    latest_files = {}

    # All qualifying developer commit SHAs by developer/month/repo.
    month_commit_shas = defaultdict(set)

    coverage = defaultdict(
        lambda: {
            "repositories": set(),
            "commits_observed": 0,
            "merge_commits_skipped": 0,
            "commits_missing_locally": 0,
            "python_file_changes_seen": 0,
            "files_missing_at_latest_version": 0,
            "files_parse_failed": 0,
            "files_blame_failed": 0,
            "files_analyzed": 0,
            "api_truncated": 0,
        }
    )

    error_rows = []

    periods = PERIODS

    for username in selected:
        metadata = candidate_map[username.lower()]
        uid = pick(metadata, "uid")

        if not uid or pick(metadata, "country") not in COUNTRY_TO_REGION:
            parser.error(f"Missing uid or invalid country for {username}")

        repos = sorted(
            set(args.repo)
            if args.repo
            else (
                manifest_map.get(uid.lower(), set())
                | manifest_map.get(username.lower(), set())
            )
        )

        if not repos:
            print(
                f"WARNING {username}: no qualifying repository mapping found.",
                file=sys.stderr,
            )
            continue

        if args.max_repos is not None and len(repos) > args.max_repos:
            print(
                f"NOTE {username}: limiting {len(repos)} repos "
                f"to {args.max_repos}"
            )

        for repo in repos[: args.max_repos]:
            print(f"Analyzing {username}: {repo}", flush=True)

            try:
                local = ensure_repo(
                    repo,
                    cache_root,
                    args.clone_missing,
                )

                for period, start, end in periods:
                    commits, truncated = commit_list(
                        session,
                        repo,
                        username,
                        start,
                        end,
                        args.max_pages,
                    )

                    # Oldest first, so the last touch in a month wins.
                    commits.sort(key=lambda item: (item[1], item[0]))

                    for sha, timestamp in commits:
                        try:
                            alignment = aligned_month(timestamp)
                            if alignment["period"] != period:
                                raise ValueError("Timestamp outside requested period")
                        except ValueError as exc:
                            error_rows.append({"uid": uid, "username": username,
                                               "repo": repo, "period": period, "month": "",
                                               "stage": "timestamp", "error": f"{sha}: {exc}"})
                            continue
                        month = alignment["month"]

                        coverage_key = (
                            username,
                            period,
                            month,
                        )
                        repo_month_key = (
                            username,
                            period,
                            month,
                            repo,
                        )

                        coverage[coverage_key]["repositories"].add(repo)
                        coverage[coverage_key]["commits_observed"] += 1
                        coverage[coverage_key]["api_truncated"] = max(
                            coverage[coverage_key]["api_truncated"],
                            int(truncated),
                        )

                        if not ensure_commit(local, sha):
                            coverage[coverage_key][
                                "commits_missing_locally"
                            ] += 1
                            continue

                        parents = git(
                            "rev-list",
                            "--parents",
                            "-n",
                            "1",
                            sha,
                            cwd=local,
                        ).strip().split()

                        if len(parents) > 2:
                            coverage[coverage_key][
                                "merge_commits_skipped"
                            ] += 1
                            continue

                        month_commit_shas[repo_month_key].add(
                            sha.lower()
                        )

                        for path in tracked_python_files(
                            local,
                            sha,
                        ):
                            coverage[coverage_key][
                                "python_file_changes_seen"
                            ] += 1

                            latest_files[
                                (
                                    username,
                                    period,
                                    month,
                                    repo,
                                    path,
                                )
                            ] = {
                                "uid": uid,
                                "country": pick(metadata, "country"),
                                "group": pick(
                                    metadata,
                                    "gender",
                                    "group",
                                ),
                                "sha": sha,
                                "timestamp": timestamp,
                            }

                    print(
                        f"  {period}: {len(commits)} commits, "
                        f"truncated={truncated}"
                    )

            except (
                RuntimeError,
                requests.RequestException,
            ) as exc:
                error_rows.append(
                    {
                        "username": username,
                        "uid": uid,
                        "repo": repo,
                        "period": "",
                        "month": "",
                        "stage": "retrieval",
                        "error": str(exc),
                    }
                )

                print(
                    f"ERROR {username}/{repo}: {exc}",
                    file=sys.stderr,
                )

    # Aggregate file-level observations into developer-month values.
    monthly_counts = defaultdict(
        lambda: {
            "physical_lines": 0,
            "comment_lines": 0,
            "files_analyzed": 0,
        }
    )

    detail_rows = []

    # Re-open repositories on demand from cache.
    repo_paths = {}

    for key, info in sorted(latest_files.items()):
        username, period, month, repo, path = key

        coverage_key = (
            username,
            period,
            month,
        )
        repo_month_key = (
            username,
            period,
            month,
            repo,
        )

        try:
            local = repo_paths.get(repo)
            if local is None:
                local = ensure_repo(
                    repo,
                    cache_root,
                    args.clone_missing,
                )
                repo_paths[repo] = local

            sha = info["sha"]
            source = source_at(local, sha, path)

            if source is None:
                coverage[coverage_key][
                    "files_missing_at_latest_version"
                ] += 1
                continue

            try:
                comments = comment_line_numbers(source)
            except (
                SyntaxError,
                tokenize.TokenError,
                IndentationError,
                ValueError,
            ) as exc:
                coverage[coverage_key][
                    "files_parse_failed"
                ] += 1

                error_rows.append(
                    {
                        "username": username,
                        "uid": info["uid"],
                        "repo": repo,
                        "period": period,
                        "month": month,
                        "relative_month": get_relative_month(date.fromisoformat(month)),
                        "region": COUNTRY_TO_REGION[pick(candidate_map[username.lower()], "country")],
                        "stage": "parse",
                        "error": f"{path}: {exc}",
                    }
                )
                continue

            try:
                blamed = blame_line_shas(
                    local,
                    sha,
                    path,
                )
            except RuntimeError as exc:
                coverage[coverage_key][
                    "files_blame_failed"
                ] += 1

                error_rows.append(
                    {
                        "username": username,
                        "uid": info["uid"],
                        "repo": repo,
                        "period": period,
                        "month": month,
                        "relative_month": get_relative_month(date.fromisoformat(month)),
                        "region": COUNTRY_TO_REGION[pick(candidate_map[username.lower()], "country")],
                        "stage": "blame",
                        "error": f"{path}: {exc}",
                    }
                )
                continue

            qualifying_shas = month_commit_shas[
                repo_month_key
            ]

            # Compare full SHAs where possible. Git blame returns full SHA.
            developer_line_numbers = {
                index + 1
                for index, blamed_sha in enumerate(blamed)
                if blamed_sha.lower() in qualifying_shas
            }

            physical_lines = len(developer_line_numbers)
            comment_lines = len(
                developer_line_numbers & comments
            )

            if physical_lines == 0:
                # Touched file but no surviving lines blamed to those commits.
                continue

            coverage[coverage_key]["files_analyzed"] += 1

            monthly_key = (
                username,
                period,
                month,
            )

            monthly_counts[monthly_key][
                "physical_lines"
            ] += physical_lines
            monthly_counts[monthly_key][
                "comment_lines"
            ] += comment_lines
            monthly_counts[monthly_key][
                "files_analyzed"
            ] += 1

            detail_rows.append(
                {
                    **monthly_metadata(candidate_map[username.lower()], info["timestamp"]),
                    "username": username,
                    "repo": repo,
                    "file": path,
                    "latest_monthly_sha": sha,
                    "latest_monthly_timestamp": info["timestamp"],
                    "physical_lines": physical_lines,
                    "comment_lines": comment_lines,
                    "comment_ratio": round(
                        comment_lines / physical_lines,
                        6,
                    ),
                }
            )

        except RuntimeError as exc:
            coverage[coverage_key]["files_blame_failed"] += 1

            error_rows.append(
                {
                    "username": username,
                    "uid": info["uid"],
                    "repo": repo,
                    "period": period,
                    "month": month,
                    "relative_month": get_relative_month(date.fromisoformat(month)),
                    "region": COUNTRY_TO_REGION[pick(candidate_map[username.lower()], "country")],
                    "stage": "analysis",
                    "error": f"{path}: {exc}",
                }
            )

    monthly_rows = []

    for monthly_key in sorted(monthly_counts):
        username, period, month = monthly_key
        values = monthly_counts[monthly_key]

        physical_lines = values["physical_lines"]
        comment_lines = values["comment_lines"]

        # Missing observation, not zero, if no denominator.
        if physical_lines <= 0:
            continue

        metadata = candidate_map[username.lower()]
        uid = pick(metadata, "uid")

        cov = coverage[monthly_key]

        monthly_rows.append(
            {
                **monthly_metadata(metadata, month + "T00:00:00Z"),
                "username": username,
                "n_observations": physical_lines,
                "metric_value": round(
                    comment_lines / physical_lines,
                    6,
                ),
                "numerator_comment_lines": comment_lines,
                "denominator_physical_lines": physical_lines,
                "repositories_analyzed": len(
                    cov["repositories"]
                ),
                "commits_observed": cov[
                    "commits_observed"
                ],
                "files_analyzed": values[
                    "files_analyzed"
                ],
                "retrieval_truncated": cov[
                    "api_truncated"
                ],
            }
        )

    coverage_rows = []

    for monthly_key in sorted(coverage):
        username, period, month = monthly_key
        metadata = candidate_map[username.lower()]
        uid = pick(metadata, "uid")
        values = coverage[monthly_key]

        coverage_rows.append(
            {
                **monthly_metadata(metadata, month + "T00:00:00Z"),
                "username": username,
                "repositories_analyzed": len(
                    values["repositories"]
                ),
                "commits_observed": values[
                    "commits_observed"
                ],
                "merge_commits_skipped": values[
                    "merge_commits_skipped"
                ],
                "commits_missing_locally": values[
                    "commits_missing_locally"
                ],
                "python_file_changes_seen": values[
                    "python_file_changes_seen"
                ],
                "files_analyzed": values[
                    "files_analyzed"
                ],
                "files_missing_at_latest_version": values[
                    "files_missing_at_latest_version"
                ],
                "files_parse_failed": values[
                    "files_parse_failed"
                ],
                "files_blame_failed": values[
                    "files_blame_failed"
                ],
                "retrieval_truncated": values[
                    "api_truncated"
                ],
            }
        )

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = str(output)

    write_rows(
        prefix + "_monthly.csv",
        monthly_rows,
        [
            "uid",
            "country",
            "region",
            "group",
            "period",
            "month",
            "relative_month",
            "username",
            "n_observations",
            "metric_value",
            "numerator_comment_lines",
            "denominator_physical_lines",
            "repositories_analyzed",
            "commits_observed",
            "files_analyzed",
            "retrieval_truncated",
        ],
    )

    write_rows(
        prefix + "_details.csv",
        detail_rows,
        [
            "uid",
            "country",
            "region",
            "group",
            "period",
            "month",
            "relative_month",
            "username",
            "repo",
            "file",
            "latest_monthly_sha",
            "latest_monthly_timestamp",
            "physical_lines",
            "comment_lines",
            "comment_ratio",
        ],
    )

    write_rows(
        prefix + "_coverage.csv",
        coverage_rows,
        [
            "uid",
            "country",
            "region",
            "group",
            "period",
            "month",
            "relative_month",
            "username",
            "repositories_analyzed",
            "commits_observed",
            "merge_commits_skipped",
            "commits_missing_locally",
            "python_file_changes_seen",
            "files_analyzed",
            "files_missing_at_latest_version",
            "files_parse_failed",
            "files_blame_failed",
            "retrieval_truncated",
        ],
    )

    write_rows(
        prefix + "_errors.csv",
        error_rows,
        [
            "uid",
            "username",
            "repo",
            "period",
            "month",
            "relative_month",
            "region",
            "stage",
            "error",
        ],
    )

    print()
    print("=== DONE ===")
    print(f"Monthly metric: {prefix}_monthly.csv")
    print(f"File details:   {prefix}_details.csv")
    print(f"Coverage:       {prefix}_coverage.csv")
    print(f"Errors:         {prefix}_errors.csv")
    print()
    print(
        "IMPORTANT: months with no observable developer-attributed "
        "Python lines are omitted, not written as zero."
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
