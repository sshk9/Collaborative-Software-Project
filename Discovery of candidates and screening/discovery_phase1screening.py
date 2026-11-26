#!/usr/bin/env python3
"""discovery_phase1screening.py - PRE-LLM part of the study: find users, then screen the pre window.
Usage:
  python discovery_phase1screening.py discover --test        # quick check that the pronouns field works
  python discovery_phase1screening.py discover               # find users in configured countries
  python discovery_phase1screening.py screen                 # pre-window screening
Env: GITHUB_TOKEN, STUDY_SALT (same salt as your teammate, never changed)
Outputs (PRIVATE): pronoun_users.csv, prescreen1_log.csv, prescreen1_manifest.csv,
                   prescreen1_passed.csv, repo_cache/
"""
import argparse, ast, csv, hashlib, os, random, re, subprocess, sys, time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import requests

UTC = timezone.utc
PRE_START = datetime(2020, 11, 30, tzinfo=UTC)
PRE_END = datetime(2022, 11, 29, 23, 59, 59, tzinfo=UTC)

# One source of truth for screening thresholds and exclusions.
from screening_common import (
    MIN_COMMITS_ALL, MIN_PY_COMMITS, MIN_FILES, MIN_REPOS, MIN_PARSE_RATE, MIN_AUTHOR_SHARE, BULK_THRESHOLD,
    MAX_REPOS_CHECKED, MAX_REPOS, MAX_REPO_KB, MAX_FILE_BYTES, MIN_SLOC, MAX_FILES_CHECKED,
    CLONE_TIMEOUT, DELAY, EXCLUDE_PATH, EXCLUDE_REPO, GENERATED_MARK
)

# ---- discovery settings. "terms" are searched in the free-text profile location AND used to
# confirm the country. "reject" words disqualify a location (other countries sharing a name).

COUNTRIES = {
    "India": {
        "min_repos": 3,
        "terms": [
            "India", "Bengaluru", "Bangalore", "Mumbai",
            "Delhi", "New Delhi", "Hyderabad", "Pune",
            "Chennai", "Kolkata", "Ahmedabad", "Jaipur",
            "Noida", "Gurgaon", "Gurugram", "Chandigarh",
            "Kochi", "Indore", "Bhubaneswar"
        ],
        "reject": [
            "indiana", "indianapolis", "indonesia"
        ],
    },

    "China": {
        "min_repos": 3,
        "terms": [
            "China", "中国", "北京", "上海", "深圳",
            "Beijing", "Shanghai", "Shenzhen",
            "Guangzhou", "广州", "Hangzhou", "杭州",
            "Chengdu", "成都", "Wuhan", "武汉",
            "Nanjing", "南京", "Suzhou", "苏州",
            "Xi'an", "西安", "Chongqing", "重庆",
            "Tianjin", "天津", "Hefei", "合肥",
            "Xiamen", "厦门", "Changsha", "长沙"
        ],
        "reject": [
            "chinatown", "china town"
        ],
    },

    "Japan": {
        "min_repos": 3,
        "terms": [
            "Japan", "日本", "Tokyo", "東京",
            "Osaka", "大阪", "Kyoto", "京都",
            "Yokohama", "横浜", "Nagoya", "名古屋",
            "Fukuoka", "福岡", "Sapporo", "札幌",
            "Kobe", "神戸", "Sendai", "仙台",
            "Hiroshima", "広島", "Kawasaki", "川崎",
            "Chiba", "千葉", "Saitama", "埼玉",
            "Tsukuba", "つくば", "Nara", "奈良"
        ],
        "reject": [
            "little tokyo", "japantown"
        ],
    },


    "Indonesia": {
        "min_repos": 3,
        "terms": [
            "Indonesia", "Jakarta", "Bandung", "Surabaya",
            "Yogyakarta", "Jogja", "Denpasar", "Bali",
            "Semarang", "Medan", "Malang", "Makassar",
            "Depok", "Tangerang", "Bogor", "Bekasi",
            "Batam", "Palembang"
        ],
        "reject": [
            "india", "indiana", "indianapolis"
        ],
    },

    "Vietnam": {
        "min_repos": 3,
        "terms": [
            "Vietnam", "Viet Nam", "Việt Nam",
            "Hanoi", "Ha Noi", "Hà Nội",
            "Ho Chi Minh", "Ho Chi Minh City",
            "HCMC", "Saigon", "Sài Gòn",
            "Da Nang", "Đà Nẵng", "Hai Phong",
            "Hải Phòng", "Can Tho", "Cần Thơ",
            "Hue", "Huế", "Nha Trang"
        ],
        "reject": [
            "vietnam, usa", "vietnam, us"
        ],
    },

    "Russia": {
        "min_repos": 3,
        "terms": [
            "Russia", "Russian Federation", "Россия",
            "Moscow", "Москва",
            "Saint Petersburg", "St Petersburg",
            "St. Petersburg", "Санкт-Петербург", "СПб",
            "Novosibirsk", "Новосибирск",
            "Yekaterinburg", "Ekaterinburg", "Екатеринбург",
            "Kazan", "Казань",
            "Nizhny Novgorod", "Нижний Новгород",
            "Samara", "Самара",
            "Rostov-on-Don", "Ростов-на-Дону",
            "Krasnodar", "Краснодар",
            "Perm", "Пермь",
            "Ufa", "Уфа",
            "Voronezh", "Воронеж",
            "Tomsk", "Томск",
            "Omsk", "Омск",
            "Chelyabinsk", "Челябинск",
            "Krasnoyarsk", "Красноярск",
            "Vladivostok", "Владивосток"
        ],
        "reject": [
            "usa", "united states", "canada",
            "moscow, idaho", "moscow, id"
        ],
    },

        "USA": {
        "min_repos": 3,
        "terms": [
            "USA", "United States", "United States of America",
            "New York", "NYC", "San Francisco", "Bay Area",
            "Los Angeles", "San Diego", "San Jose",
            "Seattle", "Boston", "Chicago", "Austin",
            "Houston", "Dallas", "Denver", "Atlanta",
            "Miami", "Philadelphia", "Washington DC",
            "Portland", "California", "Texas",
            "Massachusetts", "Florida", "Silicon Valley"
        ],
        "reject": [
            "canada", "united kingdom", "uk",
            "new york, uk", "portland, uk",
            "washington, uk", "boston, uk"
        ],
    },

    "Germany": {
        "min_repos": 3,
        "terms": [
            "Germany", "Deutschland", "Berlin",
            "Munich", "München", "Hamburg",
            "Frankfurt", "Stuttgart", "Cologne",
            "Köln", "Düsseldorf", "Dusseldorf",
            "Leipzig", "Dresden", "Bremen",
            "Hannover", "Hanover", "Nuremberg",
            "Nürnberg", "Dortmund", "Essen",
            "Bonn", "Karlsruhe", "Aachen",
            "Heidelberg", "Freiburg", "Potsdam",
            "Bavaria", "Bayern"
        ],
        "reject": [
            "usa", "united states", "canada",
            "berlin, nh", "berlin, ct",
            "hanover, pa"
        ],
    },

    "UK": {
        "min_repos": 3,
        "terms": [
            "UK", "United Kingdom", "Great Britain",
            "England", "Scotland", "Wales",
            "Northern Ireland", "London",
            "Manchester", "Birmingham", "Edinburgh",
            "Glasgow", "Liverpool", "Bristol",
            "Leeds", "Oxford", "Cambridge",
            "Nottingham", "Sheffield", "Cardiff",
            "Belfast", "Southampton", "Brighton",
            "Newcastle upon Tyne", "Leicester",
            "Reading", "Bath"
        ],
        "reject": [
            "usa", "united states", "canada",
            "australia", "new zealand",
            "london, ontario", "cambridge, ma",
            "birmingham, al", "manchester, nh"
        ],
    },

    "Canada": {
        "min_repos": 3,
        "terms": [
            "Canada", "Toronto", "Vancouver",
            "Montreal", "Montréal", "Ottawa",
            "Calgary", "Edmonton", "Waterloo",
            "Quebec", "Québec", "Winnipeg",
            "Halifax", "Saskatoon", "Mississauga",
            "Brampton", "Ontario", "British Columbia",
            "Alberta", "Nova Scotia", "Manitoba",
            "Saskatchewan", "New Brunswick",
            "London, Ontario", "Victoria, BC"
        ],
        "reject": [
            "usa", "united states", "united kingdom",
            "vancouver, wa", "vancouver, washington",
            "waterloo, iowa", "waterloo, belgium",
            "halifax, uk"
        ],
    },

    "France": {
        "min_repos": 3,
        "terms": [
            "France", "Paris", "Lyon", "Marseille",
            "Toulouse", "Bordeaux", "Lille",
            "Nantes", "Nice", "Strasbourg",
            "Montpellier", "Rennes", "Grenoble",
            "Dijon", "Rouen", "Nancy", "Metz",
            "Clermont-Ferrand", "Aix-en-Provence",
            "Île-de-France", "Ile-de-France",
            "Sophia Antipolis", "Versailles"
        ],
        "reject": [
            "usa", "united states", "canada",
            "paris, texas", "paris, tx",
            "paris, ontario", "paris, tn",
            "lyon, nevada"
        ],
    },

    "South Korea": {
        "min_repos": 3,
        "terms": [
            "South Korea", "Republic of Korea", "Korea",
            "대한민국", "한국",
            "Seoul", "서울",
            "Busan", "부산",
            "Incheon", "인천",
            "Daejeon", "대전",
            "Daegu", "대구",
            "Gwangju", "광주",
            "Suwon", "수원",
            "Seongnam", "성남",
            "Pangyo", "판교",
            "Ulsan", "울산",
            "Jeju", "제주",
            "Pohang", "포항",
            "Gyeonggi", "경기도"
        ],
        "reject": [
            "north korea", "dprk",
            "조선민주주의인민공화국"
        ],
    },

}

LANGUAGE = "python3"
REPO_LANGUAGE = "Python"
MAX_PAGES = 20
CAND_FIELDS = ["login", "profile_url", "group", "pronouns", "country",
               "location", "account_created", "last_push"]

GQL_URL = "https://api.github.com/graphql"

from screening_common import (Github, ScreeningError, APIError, InsufficientObservation,
    HistoryError, ResultStore, unique_candidates, commit_total, repo_commits,
    clone_or_update, snapshot, usable_files as shared_usable_files, eligible_repos as shared_eligible_repos)
GitError = ScreeningError

def log(msg):
    print(msg, file=sys.stderr, flush=True)

def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))

def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

def uid_for(login):
    salt = os.environ.get("STUDY_SALT")
    if not salt:
        raise SystemExit("Set STUDY_SALT (same value as your teammate) before running.")
    return hashlib.sha256((salt + login.lower()).encode()).hexdigest()[:10]

def api_get(path, params=None, retries=7):
    return get_api().get(path, params)

def graphql(query, variables, retries=7):
    return get_api().gql(query, variables)

_api = None
def get_api():
    global _api
    if _api is None:
        token = os.environ.get('GITHUB_TOKEN')
        if not token: raise SystemExit('Set GITHUB_TOKEN first.')
        _api = Github(token)
    return _api

# =====================================================================================
# DISCOVERY: users with explicit she/her or he/him pronouns in selected countries
# =====================================================================================
SEARCH_QUERY = """
query($q: String!, $after: String) {
  search(type: USER, query: $q, first: 50, after: $after) {
    userCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on User {
      login url pronouns location createdAt
      repositories(first: 1, ownerAffiliations: OWNER,
                   orderBy: {field: PUSHED_AT, direction: DESC}) {
        nodes { pushedAt }
      }
    } }
  }
}
"""

def classify(pronouns):
    """Classify explicit pronouns into feminine or masculine groups."""
    p = (pronouns or "").lower().replace(" ", "")

    feminine = ("she/her", "she/they", "they/she")
    masculine = ("he/him", "he/they", "they/he")

    has_feminine = any(x in p for x in feminine)
    has_masculine = any(x in p for x in masculine)

    if has_feminine and not has_masculine:
        return "feminine"
    if has_masculine and not has_feminine:
        return "masculine"

    return None

def _has(text, word):
    """Whole-word match for Latin terms. Japanese text has no spaces between words, so terms
    written in CJK characters are matched as plain substrings instead."""
    w = word.lower()
    if any(ord(ch) >= 0x2E80 for ch in w):
        return w in text
    return re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", text) is not None

def country_of(location):
    """Country from the profile's free-text location, or None if it is missing, ambiguous
    (matches two countries) or contains a rejecting word. A heuristic: spot-check it."""
    text = (location or "").lower()
    if not text.strip():
        return None
    hits = []
    for country, cfg in COUNTRIES.items():
        if any(_has(text, r) for r in cfg["reject"]):
            continue
        if any(_has(text, t) for t in cfg["terms"]):
            hits.append(country)
    return hits[0] if len(hits) == 1 else None

def handle_user(u, seen, writer, fh, stats, args):
    """Apply the SAME rules to everyone: pronouns, country, creation year, last push."""
    if not u or u["login"].lower() in seen:
        return
    seen.add(u["login"].lower())
    group = classify(u.get("pronouns"))
    if not group:
        stats["no_explicit_pronouns"] += 1
        return
    country = country_of(u.get("location"))
    if not country:
        stats["country_unclear"] += 1
        return
    created = int(u["createdAt"][:4])
    if not (args.created_from <= created <= args.created_to):
        stats["created_out_of_range"] += 1
        return
    nodes = (u.get("repositories") or {}).get("nodes") or []
    last_push = nodes[0].get("pushedAt") if nodes else None
    if not last_push or int(last_push[:4]) < args.last_push_year:
        stats["not_recently_pushed"] += 1
        return
    row = {"login": u["login"], "profile_url": u["url"], "group": group,
           "pronouns": u["pronouns"], "country": country,
           "location": u["location"] or "", "account_created": u["createdAt"],
           "last_push": last_push}
    writer.writerow(row)
    fh.flush()
    stats["kept"] += 1
    log(f"  + {group[:4]} {country}: {u['login']}")

def build_query(term, min_repos, a, b):
    q = f'location:"{term}" repos:>={min_repos} created:{a.isoformat()}..{b.isoformat()}'
    return q + (f" language:{LANGUAGE}" if LANGUAGE else "")

def search_range(term, min_repos, a, b, seen, writer, fh, stats, args):
    """GitHub returns at most 1,000 results per search. If a date range matches more,
    split it in half and search each half, down to single days."""
    q = build_query(term, min_repos, a, b)
    s = graphql(SEARCH_QUERY, {"q": q, "after": None})["data"]["search"]
    time.sleep(2)
    if s["userCount"] > 1000 and a < b:
        mid = a + (b - a) // 2
        search_range(term, min_repos, a, mid, seen, writer, fh, stats, args)
        search_range(term, min_repos, mid + timedelta(days=1), b, seen, writer, fh, stats, args)
        return
    if s["userCount"] > 1000:
        stats["truncated_days"] += 1
        log(f"  WARNING: {s['userCount']} users on {a} for '{term}'; only 1,000 reachable")
    page = 0
    while True:
        for u in s["nodes"]:
            handle_user(u, seen, writer, fh, stats, args)
        page += 1
        if not s["pageInfo"]["hasNextPage"] or page >= MAX_PAGES:
            break
        s = graphql(SEARCH_QUERY, {"q": q, "after": s["pageInfo"]["endCursor"]})["data"]["search"]
        time.sleep(2)

def cmd_discover(args):
    seen = set()
    out = Path(args.out)
    new = not out.exists() or out.stat().st_size == 0
    if not new:
        seen = {r["login"].lower() for r in read_csv(out)}
    fh = open(out, "a", newline="", encoding="utf-8")
    writer = csv.DictWriter(fh, fieldnames=CAND_FIELDS)
    if new:
        writer.writeheader()

    # Remember which search terms are fully finished, so a rerun skips them.
    progress_path = Path(str(out) + ".progress")
    done_terms = set()
    if progress_path.exists():
        done_terms = {l.strip() for l in open(progress_path, encoding="utf-8") if l.strip()}

    stats = {"kept": 0, "no_explicit_pronouns": 0, "country_unclear": 0,
             "created_out_of_range": 0, "not_recently_pushed": 0, "truncated_days": 0}
    for country, cfg in COUNTRIES.items():
        if args.test and country != (args.only or next(iter(COUNTRIES))):
            continue
        if args.only and country != args.only:
            continue
        min_repos = args.min_repos if args.min_repos is not None else cfg["min_repos"]
        terms = cfg["terms"][:1] if args.test else cfg["terms"]
        log(f"Country: {country} (min repos {min_repos})")
        for term in terms:
            key = (f"{country}|{term}|{min_repos}|{LANGUAGE}|"
                   f"{args.created_from}-{args.created_to}|{args.last_push_year}")
            if not args.test and key in done_terms:
                log(f"Skipping finished term: {term}")
                continue
            log(f"Term: {term}")
            a = date(2016, 1, 1) if args.test else date(args.created_from, 1, 1)
            b = date(2016, 12, 31) if args.test else date(args.created_to, 12, 31)
            try:
                search_range(term, min_repos, a, b, seen, writer, fh, stats, args)
            except (GitError, RuntimeError) as exc:
                log(f"  SKIPPED '{term}' for now: {exc}. Rerun later to retry it.")
                continue                      # not marked done, so a rerun repeats it
            if not args.test:                 # mark done only after the term finishes
                with open(progress_path, "a", encoding="utf-8") as pf:
                    pf.write(key + "\n")
    fh.close()

    rows = read_csv(out)
    print("\nCandidates per country and group (the numbers that decide the sample):")
    for c in COUNTRIES:
        f_n = sum(r["country"] == c and r["group"] == "feminine" for r in rows)
        m_n = sum(r["country"] == c and r["group"] == "masculine" for r in rows)
        print(f"  {c:16s} feminine {f_n:5d}   masculine {m_n:5d}")
    print("Dropped this run:", {k: v for k, v in stats.items() if k != "kept"})
    print(f"Wrote {len(rows)} users -> {out} (PRIVATE)")
    if sum(stats.values()) == 0:
        print(f'\nNOTHING WAS FOUND. If LANGUAGE = "{LANGUAGE}" is the cause, set LANGUAGE = '
              f'"python" near the top of this file and run the test again.')

# =====================================================================================
# PRE-LLM SCREENING
# =====================================================================================
def pre_commit_total(login): return commit_total(get_api(), login, PRE_START, PRE_END)
def eligible_repos(login): return shared_eligible_repos(get_api(), login, PRE_START)
def repo_pre_commits(profile, repos): return repo_commits(get_api(), profile, repos, PRE_START, PRE_END)
def snapshot_pre(repo_dir, branch, emails): return snapshot(repo_dir, branch, emails, PRE_START, PRE_END)
def usable_files(repo_dir, files, login): return shared_usable_files(repo_dir, files, login)

LOG_FIELDS = ["uid", "login", "country", "gender", "outcome", "pre_commits_all",
              "repos_checked", "repos_used", "py_commits", "py_weeks", "py_files", "error"]
MANIFEST_FIELDS = ["uid", "period", "repo", "path", "commit"]
PASSED_FIELDS = ["uid", "login", "country", "gender", "pre_commits_all", "repos_pre"]


def screen_user(login, cache, min_commits):
    """Rules in order of cost, stopping at the first failure.
    Returns (outcome, stats, manifest_rows, repos_used)."""
    stats = dict.fromkeys(["pre_commits_all", "repos_checked", "repos_used",
                           "py_commits", "py_weeks", "py_files"], "")
    total = pre_commit_total(login)                         # rule 1: activity (cheap)
    if total is None:
        return "NOT_FOUND", stats, [], []                   # GitHub user not found
    stats["pre_commits_all"] = total
    if total < min_commits:
        return "PRE_FEW_COMMITS", stats, [], []              # Fewer than required pre-LLM commits
    profile = api_get(f"/users/{login}")
    if profile is None:
        return "NOT_FOUND", stats, [], []
    if profile.get("type") != "User":
        return "NOT_USER", stats, [], []                     # Profile missing or not a user account
    repos = eligible_repos(login)                           # rule 2: Python repos
    if not repos:
        return "NO_REPOS", stats, [], []                     # No repositories meet initial Python filters
    emails, counts = repo_pre_commits(profile, repos)
    stats["repos_checked"] = len(repos)
    ranked = sorted((r for r in repos if counts[r["full_name"]] > 0),
                    key=lambda r: -counts[r["full_name"]])[:MAX_REPOS]
    if not ranked:
        return "NO_PRE_REPO_ACTIVITY", stats, [], []         # No attributed pre-LLM commits in eligible repos

    commits, weeks, rows, used = 0, set(), [], []
    for r in ranked:                                        # rules 3-5: clone and inspect
        dest = cache / f"{r['full_name'].replace('/', '__')}.git"
        log(f"    cloning {r['name']}")
        try:
            branch = clone_or_update(r, dest)
            snap = snapshot_pre(dest, branch, emails)               # single-author rule
            if not snap:
                continue
            good, rate = usable_files(dest, snap["files"], login)   # Python 3 files
            if rate < MIN_PARSE_RATE:
                log(f"    skip {r['name']}: only {rate:.0%} of files parse as Python 3")
                continue
        except (ScreeningError, ValueError) as exc:
            raise type(exc)(f"{r['full_name']}: {exc}") from exc
        if not good:
            continue
        used.append(r["full_name"])
        commits += snap["commits"]
        weeks |= snap["weeks"]
        rows += [(r["full_name"], p, h) for p, h in good.items()]
    stats.update(repos_used=len(used), py_commits=commits,
                 py_weeks=len(weeks), py_files=len(rows))
    if len(used) < MIN_REPOS:
        return "PRE_NO_QUALIFYING_REPO", stats, [], []       # No repo passes authorship and Python checks
    if commits < MIN_PY_COMMITS or len(rows) < MIN_FILES:
        return "PRE_THIN_PYTHON", stats, [], []              # Too few Python commits or usable files
    uid = uid_for(login)
    manifest = [{"uid": uid, "period": "pre", "repo": repo, "path": p, "commit": h}
                for repo, p, h in rows]
    return "OK", stats, manifest, used                       # All pre-LLM screening criteria passed


def cmd_screen(args):
    get_api()
    if not os.environ.get('STUDY_SALT'): raise SystemExit('Set STUDY_SALT first.')
    cache = Path(args.cache); cache.mkdir(parents=True, exist_ok=True)
    rows = read_csv(args.candidates)
    if not rows or not {"login", "country", "group"}.issubset(rows[0]):
        raise SystemExit("Candidate CSV must contain login, country and group, and at least one row.")
    cands = unique_candidates([c for c in rows if c['country'] in COUNTRIES])
    excluded = sorted({c["country"] for c in rows if c["country"] not in COUNTRIES})
    if excluded: log(f"Skipping countries not in existing COUNTRIES configuration: {excluded}")
    if args.country: cands = [c for c in cands if c['country'] == args.country]
    if not cands: raise SystemExit("No candidates match the configured countries and requested filter.")
    random.Random(args.seed).shuffle(cands)
    store = ResultStore(args, {'phase':'pre','start':iso(PRE_START),'end':iso(PRE_END),
        'min_commits':args.min_commits,'seed':args.seed,'country':args.country},
        [LOG_FIELDS,PASSED_FIELDS,MANIFEST_FIELDS])
    done = store.latest(); ok = defaultdict(int)
    for r in done.values():
        if r['outcome'] == 'OK': ok[(r['country'],r['gender'])] += 1
    attempted = 0
    try:
        for c in cands:
            login,country,g = c['login'],c['country'],c['group'].strip().lower()
            old = done.get(login.lower())
            if old and not (args.retry_errors and old['outcome'].startswith('ERROR')): continue
            if args.target > 0 and ok[(country, g)] >= args.target:
                continue
            if args.max_users and attempted >= args.max_users: break
            attempted += 1
            err = ''
            try: outcome,stats,rows,used = screen_user(login,cache,args.min_commits)
            except Exception as exc:
                outcome,stats,rows,used = 'ERROR:'+type(exc).__name__,{},[],[]
                err = str(exc)
            record = {'uid':uid_for(login),'login':login,'country':country,'gender':g,'outcome':outcome,'error':err,**stats}
            passed = None
            if outcome == 'OK':
                passed = {k:record[k] for k in ('uid','login','country','gender','pre_commits_all')}
                passed['repos_pre'] = ';'.join(used)
            store.save(record,passed,rows)
            done[login.lower()] = record
            if passed: ok[(country,g)] += 1
            log(f'{login} -> {outcome} {err}')
    finally: store.close()
    log(f'Done. Pre-screen passes per (country, gender): {dict(ok)}')

def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    # Discovery arguments
    d = sub.add_parser(
        "discover", help="Find users in configured countries"
    )

    d.add_argument("--out", default="pronoun_users.csv")

    d.add_argument("--test", action="store_true",
                   help="Test discovery using one country, first term, 2016 accounts only")

    d.add_argument("--only", default=None,
                   help='Discover users in one country, e.g. "India"')

    d.add_argument("--created-from", type=int, default=2012)
    d.add_argument("--created-to", type=int, default=2018)
    d.add_argument("--last-push-year", type=int, default=2024)

    d.add_argument("--min-repos", type=int, default=None,
                   help="Override the per-country minimum repository count (default: 3)")

    d.set_defaults(fn=cmd_discover)

    # Pre-LLM screening arguments
    s = sub.add_parser("screen", help="Pre-LLM screening")

    s.add_argument("--candidates", default="pronoun_users.csv")

    s.add_argument("--target", type=int, default=0,
               help="Maximum successful developers per country and pronoun group (0 means unlimited)")

    s.add_argument("--min-commits", type=int, default=MIN_COMMITS_ALL,
                   help="Minimum total commits in the pre-LLM period (default: 25)")

    s.add_argument("--country", default=None,
                   help='Screen only one country, e.g. "India"')

    s.add_argument("--cache", default="repo_cache")
    s.add_argument("--log", default="prescreen1_log.csv")
    s.add_argument("--manifest", default="prescreen1_manifest.csv")
    s.add_argument("--passed", default="prescreen1_passed.csv")
    s.add_argument("--seed", type=int, default=42)

    s.add_argument("--retry-errors", action="store_true")
    s.add_argument("--max-users", type=int, default=0, help="0 means all")
    s.set_defaults(fn=cmd_screen)

    args = ap.parse_args()
    if args.cmd == "screen" and (
        args.min_commits < 1
        or args.target < 0
        or args.max_users < 0
    ):
        ap.error("--min-commits must be positive; --target and --max-users must be nonnegative")
    args.fn(args)


if __name__ == "__main__":
    main()