#!/usr/bin/env python3
"""
snake_case_share_monthly.py

What this script does
---------------------
This script calculates SNAKE_CASE FUNCTION-NAME SHARE for each developer,
for each cutoff-aligned study month, separately for the PRE and POST periods.

PRE and POST periods are defined in config.py.

For each month it:
1. finds commits attributed to the developer in qualifying repositories,
2. skips merge commits,
3. identifies Python functions/methods touched by added or modified lines,
4. keeps the latest observed version of the same function within that month,
5. checks whether each measured function/method name follows snake_case.

Monthly metric:

    metric_value =
    snake_case_names / measured_function_or_method_names

The monthly CSV uses the common event-study columns:
    uid, username, country, region, group, period, month, relative_month,
    n_observations, metric_value

For this metric:
    n_observations = measured function/method identifiers
    numerator      = snake_case function/method names
    denominator    = measured function/method identifiers

Python special dunder names such as __init__ are recorded but excluded from
the denominator because they are defined by Python rather than normal naming choices.

Months with no measurable function/method identifiers are MISSING, not 0.

Paper basis
-----------
The metric is motivated by:
Xu et al. (2026), "code-transformed: The Influence of Large Language Models on Code"

Important
---------
- Normal functions, async functions, methods, and nested functions are considered.
- Only functions touched by developer-attributed added/modified lines are measured.
- If the same file + qualified function name is touched multiple times in a month,
  its latest observed version replaces the earlier one.
- Deleted-only functions are not measured because there is no current name to score.
- Repository code is NEVER executed.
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
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

import requests

from metrics_common import (
    PERIODS, git, read_csv, pick, build_manifest_map, ensure_repo,
    commit_list, tracked_python_files, source_at, write_rows,
    aligned_month, monthly_metadata, changed_new_lines,
)
from config import COUNTRY_TO_REGION, get_relative_month
from datetime import date


SNAKE_CORE = re.compile(
    r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$"
)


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


def function_spans(source):
    """
    Return function/method spans using Python AST.

    Each tuple:
        (start_line, end_line, qualified_name, simple_name)

    Includes normal functions, async functions, methods, and nested functions.
    """
    tree = ast.parse(source)
    output = []

    def visit(node, scope=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(
                child,
                (
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                ),
            ):
                qname = scope + child.name

                output.append(
                    (
                        child.lineno,
                        child.end_lineno,
                        qname,
                        child.name,
                    )
                )

                visit(child, qname + ".")

            elif isinstance(child, ast.ClassDef):
                visit(
                    child,
                    scope + child.name + ".",
                )

            else:
                visit(child, scope)

    visit(tree)
    return output


def changed_functions(before, after):
    changed = changed_new_lines(before, after)

    if not changed:
        return []

    result = []

    for start, end, qname, name in function_spans(after):
        if any(start <= line <= end for line in changed):
            result.append(
                (
                    start,
                    end,
                    qname,
                    name,
                )
            )

    return result


def is_dunder(name):
    return (
        len(name) > 4
        and name.startswith("__")
        and name.endswith("__")
    )


def is_snake_case(name):
    # Ignore privacy/name-mangling underscores.
    core = name.lstrip("_")

    # Single trailing underscore is valid when avoiding a keyword.
    if core.endswith("_") and not core.endswith("__"):
        core = core[:-1]

    return bool(
        core
        and SNAKE_CORE.fullmatch(core)
    )


def self_test():
    before = """def oldName():
    return 1
"""

    after = """def good_name():
    return 1

def badName():
    return 2

def __init__():
    return None
"""

    functions = changed_functions(before, after)

    measured = [
        name
        for _start, _end, _qname, name in functions
        if not is_dunder(name)
    ]

    excluded = [
        name
        for _start, _end, _qname, name in functions
        if is_dunder(name)
    ]

    assert sorted(measured) == ["badName", "good_name"], measured
    assert excluded == ["__init__"], excluded
    assert sum(is_snake_case(name) for name in measured) == 1

    print("SELF-TEST PASSED")
    print("Expected measured identifiers: 2")
    print("Expected snake_case identifiers: 1")
    print("Expected dunder excluded: 1")
    print("Expected metric value: 0.500000")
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
        default="snake_case_share",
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

    # Latest observed version of each touched function in each month.
    # Key:
    #   username, period, month, repo, file, qualified_name
    function_records = {}

    coverage = defaultdict(
        lambda: {
            "repositories": set(),
            "commits_observed": 0,
            "merge_commits_skipped": 0,
            "commits_missing_locally": 0,
            "python_files_examined": 0,
            "files_missing": 0,
            "files_parse_failed": 0,
            "function_touches_seen": 0,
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

                    # Oldest first, so later touches overwrite earlier
                    # versions of the same function within the month.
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

                        parent = (
                            parents[1]
                            if len(parents) > 1
                            else None
                        )

                        for path in tracked_python_files(
                            local,
                            sha,
                        ):
                            coverage[coverage_key][
                                "python_files_examined"
                            ] += 1

                            before = (
                                source_at(local, parent, path)
                                if parent
                                else ""
                            )
                            after = source_at(local, sha, path)

                            if after is None:
                                coverage[coverage_key][
                                    "files_missing"
                                ] += 1
                                continue

                            try:
                                functions = changed_functions(
                                    before or "",
                                    after,
                                )
                            except (
                                SyntaxError,
                                UnicodeError,
                                ValueError,
                                IndentationError,
                            ) as exc:
                                coverage[coverage_key][
                                    "files_parse_failed"
                                ] += 1

                                error_rows.append(
                                    {
                                        "uid": uid,
                                        "username": username,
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

                            for (
                                start_line,
                                end_line,
                                qname,
                                name,
                            ) in functions:
                                coverage[coverage_key][
                                    "function_touches_seen"
                                ] += 1

                                key = (
                                    username,
                                    period,
                                    month,
                                    repo,
                                    path,
                                    qname,
                                )

                                # Latest touch in the month wins.
                                function_records[key] = {
                                    "uid": uid,
                                    "country": pick(
                                        metadata,
                                        "country",
                                    ),
                                    "group": pick(
                                        metadata,
                                        "gender",
                                        "group",
                                    ),
                                    "sha": sha,
                                    "timestamp": timestamp,
                                    "name": name,
                                    "start_line": start_line,
                                    "end_line": end_line,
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
                        "uid": uid,
                        "username": username,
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

    detail_rows = []
    monthly_counts = defaultdict(
        lambda: {
            "measured": 0,
            "snake_case": 0,
            "dunder_excluded": 0,
        }
    )

    for key, info in sorted(function_records.items()):
        username, period, month, repo, path, qname = key

        name = info["name"]
        dunder = is_dunder(name)

        monthly_key = (
            username,
            period,
            month,
        )

        if dunder:
            monthly_counts[monthly_key][
                "dunder_excluded"
            ] += 1
            status = "dunder_excluded"
            snake = ""
        else:
            snake_bool = is_snake_case(name)

            monthly_counts[monthly_key][
                "measured"
            ] += 1

            monthly_counts[monthly_key][
                "snake_case"
            ] += int(snake_bool)

            status = "measured"
            snake = int(snake_bool)

        detail_rows.append(
            {
                **monthly_metadata(candidate_map[username.lower()], info["timestamp"]),
                "username": username,
                "repo": repo,
                "file": path,
                "function": qname,
                "name": name,
                "start_line": info["start_line"],
                "end_line": info["end_line"],
                "status": status,
                "is_snake_case": snake,
                "latest_monthly_sha": info["sha"],
                "latest_monthly_timestamp": info["timestamp"],
            }
        )

    monthly_rows = []

    for monthly_key in sorted(monthly_counts):
        username, period, month = monthly_key
        values = monthly_counts[monthly_key]

        measured = values["measured"]
        snake = values["snake_case"]

        # Missing observation, not zero, when denominator is zero.
        if measured <= 0:
            continue

        metadata = candidate_map[username.lower()]
        uid = pick(metadata, "uid")

        cov = coverage[monthly_key]

        monthly_rows.append(
            {
                **monthly_metadata(metadata, month + "T00:00:00Z"),
                "username": username,
                "n_observations": measured,
                "metric_value": round(
                    snake / measured,
                    6,
                ),
                "numerator_snake_case_names": snake,
                "denominator_function_names": measured,
                "dunder_excluded": values[
                    "dunder_excluded"
                ],
                "repositories_analyzed": len(
                    cov["repositories"]
                ),
                "commits_observed": cov[
                    "commits_observed"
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

        measured = monthly_counts[
            monthly_key
        ]["measured"]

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
                "python_files_examined": values[
                    "python_files_examined"
                ],
                "files_missing": values[
                    "files_missing"
                ],
                "files_parse_failed": values[
                    "files_parse_failed"
                ],
                "function_touches_seen": values[
                    "function_touches_seen"
                ],
                "final_functions_measured": measured,
                "dunder_excluded": monthly_counts[
                    monthly_key
                ]["dunder_excluded"],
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
            "numerator_snake_case_names",
            "denominator_function_names",
            "dunder_excluded",
            "repositories_analyzed",
            "commits_observed",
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
            "function",
            "name",
            "start_line",
            "end_line",
            "status",
            "is_snake_case",
            "latest_monthly_sha",
            "latest_monthly_timestamp",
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
            "python_files_examined",
            "files_missing",
            "files_parse_failed",
            "function_touches_seen",
            "final_functions_measured",
            "dunder_excluded",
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
    print(f"Function details:{prefix}_details.csv")
    print(f"Coverage:       {prefix}_coverage.csv")
    print(f"Errors:         {prefix}_errors.csv")
    print()
    print(
        "IMPORTANT: months with no measurable changed function/method "
        "identifiers are omitted, not written as zero."
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
