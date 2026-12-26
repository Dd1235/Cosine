#!/usr/bin/env python3
"""
Stage problems from a contest link.

    python3 scripts/ingest_contest.py https://leetcode.com/contest/weekly-contest-513/
    python3 scripts/ingest_contest.py https://codeforces.com/contest/2248
    python3 scripts/ingest_contest.py "https://icpc.kattis.com/problem-sources/ICPC%20World%20Finals%202024"
    python3 scripts/ingest_contest.py "https://open.kattis.com/contests/a3krcf"
    python3 scripts/ingest_contest.py --print-registry AMR17ROL   # a CodeChef replay contest
    python3 scripts/ingest_contest.py --print-registry --dry-run "https://open.kattis.com/problem-sources/..."
    python3 scripts/ingest_contest.py --retry-pending
    python3 scripts/ingest_contest.py --dry-run <url>

This only STAGES: it appends URLs to Problems/urls_contests.txt, merges
Codeforces statements into the shared cache, and writes Kattis statements to
data/analysis/external-staging/. Annotation, embedding and validation stay
separate commands, and nothing here ever commits — same discipline as
scripts/refresh_corpus.sh. The script prints the next steps.

WHY THE TWO JUDGES BEHAVE DIFFERENTLY

LeetCode works end to end the moment a contest ends: the GraphQL `contest`
query lists the problems and `question(titleSlug)` returns the full statement
and difficulty immediately. (The REST endpoint /contest/api/info/<slug>/ is
Cloudflare-403 to scripts — GraphQL is the way in.)

Codeforces cannot. codeforces.com is Cloudflare-blocked, so statements come
from the open-r1/codeforces HuggingFace dataset, which lags live contests by
a wide margin — contest 2248 is not in it, and fresh contests also report
`rating: null` for weeks. A problem with no statement is nearly unsearchable
(the statement is the bulk of the indexed document) and would dilute the
benchmark. So Codeforces problems that aren't in the dataset yet are QUEUED in
data/pending_contests.json and retried with --retry-pending, ingesting the week
their statement lands. Nothing is lost; nothing half-formed enters the corpus.

WHY --model gpt-4.1 FOR CONTESTS

The bulk pipeline runs gpt-4.1-mini, which is right for thousands of problems.
A contest is a dozen, and the intended technique is often invisible in the
statement: for "Minimum Possible Maximum Waiting Time" mini answered
binary-search-answer + greedy + simulation, where the real solution binary
searches the answer and checks feasibility with a memoised dp. gpt-4.1 found
the dp. Rewriting the prompt did not help — the model was the bottleneck — and
at contest volume the cost difference is noise.

WHY Q1 IS SKIPPED ON LEETCODE

A weekly/biweekly contest is four problems worth 3/4/5/6 points. Q1 (credit 3)
is the warm-up and is nearly always Easy, and this corpus is deliberately
hard-focused. `credit` is used rather than the difficulty label because it is
structural and available immediately, while the label can still move.

WHY CODECHEF LOOKS LIKE KATTIS

The Indian ICPC regionals are not on Kattis; they are re-hosted on CodeChef as
"replay" contests, which two login-free JSON endpoints describe: the contest
lists its problems (in contest order) and the practice endpoint carries each
statement. So CodeChef ingest reuses the Kattis shape exactly — stage the
statement, stop, and let a human solve and label it. The replay's solve counts
are staged as `replay_solves` and flagged `replay_only`, because they count
people practising years later, not the teams in the room: a difficulty hint,
never contest standings.

WHY KATTIS STOPS AT A STAGING FILE

Kattis ICPC problems carry no rating, no tag list and no editorial, so nothing
on the page can label them — someone has to solve the problem. Those labels go
through the propose/skeptic-review pipeline in data/analysis/external-*.json,
and publication is scripts/publish_external.py. So Kattis ingest writes a
statement plus the Kattis difficulty to data/analysis/external-staging/ and
stops; nothing it writes is searchable.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import urllib.error
from urllib.parse import quote, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from annotate_problem_urls import html_to_text, request_text, slugify  # noqa: E402
from cache_io import atomic_write_json, merge_json_map
from update_problem_urls import LEETCODE_GRAPHQL_URL, request_json  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SEED_FILE = ROOT / "Problems" / "urls_contests.txt"
CF_STATEMENTS = ROOT / "data" / "cache" / "codeforces_statements.json"
PENDING = ROOT / "data" / "pending_contests.json"
HF_INDEX = ROOT / "data" / "cache" / "open_r1_index.json"
HF_INDEX_MAX_AGE_DAYS = 7
CORPUS = ROOT / "data" / "problemset_llm"
HF_ROWS = (
    "https://datasets-server.huggingface.co/rows"
    "?dataset=open-r1%2Fcodeforces&config=default&split=train&offset={offset}&length={length}"
)
CF_STANDINGS = "https://codeforces.com/api/contest.standings?contestId={cid}"
LC_SKIP_CREDIT = 3  # Q1

SEED_HEADER = [
    "# Generated by scripts/ingest_contest.py — one block per contest.",
    "# Consumed with: annotate_problem_urls.py --urls Problems/urls_contests.txt",
    "# Headers contain '/' so they become the record's source_topic.",
    "",
]


# ── shared helpers ───────────────────────────────────────────────────────────

def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return default


def already_in_corpus(problem_id: str, platform: str) -> bool:
    return (CORPUS / platform / f"{problem_id}.json").exists()


def seed_urls() -> set[str]:
    if not SEED_FILE.exists():
        return set()
    return {ln.strip() for ln in SEED_FILE.read_text().splitlines() if ln.strip().startswith("http")}


def append_seed_block(title: str, urls: list[str]) -> int:
    """Append one contest block; returns how many URLs were actually added.
    Append-only by design: Problems/urls.txt has BEGIN/END GENERATED regions
    that update_problem_urls.py rewrites wholesale, so contests get their own
    file and can never be clobbered by a refresh."""
    if not urls:
        return 0
    existing = SEED_FILE.read_text() if SEED_FILE.exists() else "\n".join(SEED_HEADER)
    present = {ln.strip() for ln in existing.splitlines() if ln.strip().startswith("http")}
    fresh = [u for u in urls if u not in present]
    if not fresh:
        return 0
    block = [f"# {title}"] + fresh + [""]
    SEED_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEED_FILE.write_text(existing.rstrip("\n") + "\n\n" + "\n".join(block))
    return len(fresh)


CODECHEF_CODE = r"[A-Z][A-Z0-9]{3,15}"


def parse_contest_url(raw: str) -> tuple[str, Any]:
    s = raw.strip().rstrip("/")
    m = re.search(r"leetcode\.com/contest/([a-z0-9-]+)", s, re.I)
    if m:
        return "leetcode", m.group(1)
    m = re.search(r"codeforces\.com/(?:contest|contests|gym)/(\d+)", s, re.I)
    if m:
        return "codeforces", int(m.group(1))
    # A Kattis source name is human text in the path ("ICPC%20World%20Finals%202024"),
    # so the name is everything up to the next path separator, percent-decoded.
    m = re.search(r"(icpc|open)\.kattis\.com/problem-sources/([^/?#]+)", s, re.I)
    if m:
        return "kattis-source", {"kind": "kattis-source",
                                 "host": f"{m.group(1).lower()}.kattis.com",
                                 "name": unquote(m.group(2))}
    m = re.search(r"(icpc|open)\.kattis\.com/contests/([A-Za-z0-9_.-]+)", s, re.I)
    if m:
        return "kattis-contest", {"kind": "kattis-contest",
                                  "host": f"{m.group(1).lower()}.kattis.com",
                                  "id": m.group(2)}
    # A CodeChef contest code is the contest's whole identity: the page is
    # codechef.com/<CODE> with nothing else in the path, so a bare code is
    # accepted too. The pattern is deliberately strict — uppercase, at least
    # four characters — so a lowercase Kattis slug or a stray word can never be
    # mistaken for one.
    m = re.search(rf"codechef\.com/(?:api/contests/)?({CODECHEF_CODE})$", s)
    if m or re.fullmatch(CODECHEF_CODE, s):
        return "codechef-contest", {"kind": "codechef-contest",
                                    "code": m.group(1) if m else s}
    raise ValueError(f"unrecognised contest url: {raw}")


# ── LeetCode ─────────────────────────────────────────────────────────────────

LC_CONTEST_QUERY = (
    "query c($t: String!) { contest(titleSlug: $t) { title startTime "
    "questions { titleSlug title credit } } }"
)


def ingest_leetcode(slug: str, dry_run: bool) -> dict[str, int]:
    data = request_json(LEETCODE_GRAPHQL_URL, {"query": LC_CONTEST_QUERY, "variables": {"t": slug}})
    if data.get("errors"):
        raise RuntimeError(str(data["errors"])[:200])
    contest = (data.get("data") or {}).get("contest")
    if not contest:
        raise RuntimeError(f"no such contest: {slug}")

    title = contest.get("title") or slug
    print(f"\n{title}")
    staged_already = seed_urls()
    urls, stats = [], {"skipped_q1": 0, "present": 0, "new": 0}
    for q in contest.get("questions") or []:
        credit = q.get("credit")
        qslug = q.get("titleSlug")
        if not qslug:
            continue
        if credit == LC_SKIP_CREDIT:
            stats["skipped_q1"] += 1
            print(f"    skip  credit={credit}  {qslug}   (Q1 warm-up)")
            continue
        url = f"https://leetcode.com/problems/{qslug}/"
        if already_in_corpus(f"leetcode-{qslug}", "leetcode"):
            stats["present"] += 1
            print(f"    have  credit={credit}  {qslug}   (in the corpus)")
            continue
        if url in staged_already:
            stats["present"] += 1
            print(f"    have  credit={credit}  {qslug}   (already queued for annotation)")
            continue
        stats["new"] += 1
        print(f"    NEW   credit={credit}  {qslug}")
        urls.append(url)

    if not dry_run:
        append_seed_block(f"LeetCode / {title}", urls)
    return stats


# ── Codeforces ───────────────────────────────────────────────────────────────

def cf_contest_problems(contest_id: int) -> list[dict[str, Any]]:
    # Bare URL on purpose: the API rejects contest.standings for non-admins when
    # ANY extra parameter is present ("available only via anonymous GET requests
    # with no extra parameters").
    data = request_json(CF_STANDINGS.format(cid=contest_id))
    if data.get("status") != "OK":
        raise RuntimeError(f"codeforces api: {data.get('comment', 'failed')[:120]}")
    return (data.get("result") or {}).get("problems") or []


PAGE = 100


def row_to_entry(r: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    cid, index = r.get("contest_id"), (r.get("index") or "")
    statement = (r.get("description") or "").strip()
    if not cid or not index or len(statement) < 80:
        return None
    key = f"codeforces-{cid}-{str(index).lower()}"
    return key, {
        "id": key,
        "contest_id": cid,
        "index": index,
        "title": r.get("title") or f"{cid}{index}",
        "rating": r.get("rating"),
        "tags": r.get("tags") or [],
        "statement": statement[:6000],
        "url": (f"https://codeforces.com/gym/{cid}/problem/{index}" if int(cid) >= 100000
                else f"https://codeforces.com/problemset/problem/{cid}/{index}"),
    }


def build_hf_index(write: bool = True) -> dict[str, int]:
    """One full pass over the dataset recording key -> row offset.

    Paging all ~9,500 rows takes ~25 minutes and the datasets-server 502s on
    the odd page, which is fine once and intolerable weekly — and weekly is
    exactly the shape of `--retry-pending`. With this index, answering "has a
    statement appeared yet?" is a dict lookup, and fetching the ones that HAVE
    appeared touches only the pages holding them."""
    print("  building the open-r1 key index (one slow pass, cached for a week)…")
    index: dict[str, int] = {}
    total = int(request_json(HF_ROWS.format(offset=0, length=1)).get("num_rows_total") or 0)
    for offset in range(0, total, PAGE):
        try:
            data = request_json(HF_ROWS.format(offset=offset, length=PAGE))
        except Exception as exc:  # noqa: BLE001 — a flaky page must not abort the pass
            print(f"    page {offset} unreadable: {str(exc)[:60]}", file=sys.stderr)
            continue
        for i, entry in enumerate(data.get("rows", [])):
            got = row_to_entry(entry.get("row") or {})
            if got:
                index.setdefault(got[0], offset + i)
        if offset and offset % (PAGE * 20) == 0:
            print(f"    scanned {offset}/{total}, indexed {len(index)}")
    if write:
        atomic_write_json(HF_INDEX,
            {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "rows": total, "keys": index})
    print(f"  indexed {len(index)} problems")
    return index


def load_hf_index(force_refresh: bool = False, write: bool = True) -> dict[str, int]:
    cached = read_json(HF_INDEX, None)
    if cached and not force_refresh:
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(cached["fetched_at"])
            if age.days < HF_INDEX_MAX_AGE_DAYS:
                return cached["keys"]
            print(f"  key index is {age.days} days old — refreshing")
        except (KeyError, ValueError):
            pass
    return build_hf_index(write=write)


def hf_lookup(wanted: set[str], force_refresh: bool = False, write: bool = True) -> dict[str, dict[str, Any]]:
    """Resolve wanted `codeforces-<id>-<index>` keys to full rows, consulting
    the cached key index so an unavailable problem costs nothing."""
    if not wanted:
        return {}
    index = load_hf_index(force_refresh, write=write)
    hits = {k: index[k] for k in wanted if k in index}
    if not hits:
        return {}
    # Fetch only the pages that actually contain a wanted row.
    found: dict[str, dict[str, Any]] = {}
    for page_start in sorted({(off // PAGE) * PAGE for off in hits.values()}):
        try:
            data = request_json(HF_ROWS.format(offset=page_start, length=PAGE))
        except Exception as exc:  # noqa: BLE001
            print(f"    page {page_start} unreadable: {str(exc)[:60]}", file=sys.stderr)
            continue
        for entry in data.get("rows", []):
            got = row_to_entry(entry.get("row") or {})
            if got and got[0] in wanted:
                found[got[0]] = got[1]
    return found


def merge_statements(entries: dict[str, dict[str, Any]]) -> int:
    """Merge under a shared lock and publish with atomic replacement."""
    return merge_json_map(CF_STATEMENTS, entries)


def stage_codeforces(problems: list[dict[str, Any]], contest_id: int, label: str,
                     dry_run: bool) -> dict[str, int]:
    stats = {"present": 0, "staged": 0, "queued": 0}
    wanted, meta = set(), {}
    for p in problems:
        index = p.get("index") or ""
        key = f"codeforces-{contest_id}-{index.lower()}"
        if already_in_corpus(key, "codeforces"):
            stats["present"] += 1
            continue
        wanted.add(key)
        meta[key] = {"contest_id": contest_id, "index": index,
                     "name": p.get("name") or "", "tags": p.get("tags") or []}
    if not wanted:
        return stats

    cached = read_json(CF_STATEMENTS, {})
    found = {k: cached[k] for k in wanted
             if k in cached and len(cached[k].get("statement", "").strip()) >= 80}
    found.update(hf_lookup(wanted - set(found), write=not dry_run))
    missing = sorted(wanted - set(found))
    stats["staged"] = len(found)
    stats["queued"] = len(missing)

    if not dry_run:
        merge_statements(found)
        append_seed_block(f"Codeforces / {label}",
                          [found[k]["url"] for k in sorted(found)])
        if missing:
            queue_pending([meta[k] | {"id": k} for k in missing])

    for k in sorted(found):
        print(f"    NEW   {k}  {found[k]['title'][:40]}")
    for k in missing:
        print(f"    queue {k}  {meta[k]['name'][:40]}   (no statement in the dataset yet)")
    return stats


# ── Kattis ───────────────────────────────────────────────────────────────────
#
# Kattis is staged differently from the other two judges, and deliberately.
#
# LeetCode and Codeforces problems go into Problems/urls_contests.txt and are
# annotated in bulk. Kattis problems are ICPC PYQs: there is no rating, no tag
# list and no editorial, so the label has to come from someone actually solving
# the problem. That pipeline (solve -> propose -> independent skeptic review ->
# publish) reads and writes data/analysis/external-*.json, so ingest here stops
# at a STAGING FILE — statement only, difficulty null — and publication is
# scripts/publish_external.py. Nothing this script writes is searchable.
#
# The table is parsed ROW-WISE, never column-wise. Kattis renders the difficulty
# as a span inside the same <td> as its number, and a page that hides the column
# for some rows (or gains a column) would silently shift a position-indexed
# parse, pinning the wrong difficulty on every problem below it. Pairing inside
# the row cannot be off by one.
#
# The refusal is the same fail-closed posture as scripts/external_judges.py: if
# the markers this parse depends on are not on the page, Kattis has changed its
# markup and the honest answer is to write nothing rather than stage whatever a
# loosened regex happens to match.

STAGING = ROOT / "data" / "analysis" / "external-staging"
MIN_TEXT = 150  # shorter than this is a failed fetch, not a statement
KATTIS_FETCH_DELAY = 1.5  # seconds between statement fetches
CODECHEF_FETCH_DELAY = 1.5

KATTIS_ROW_RE = re.compile(r"<tr\b.*?</tr>", re.S | re.I)
# The closing quote matters: a row also links /problems/<slug>/en and
# /problems/<slug>/statistics, and only the bare path is the title link.
KATTIS_SOURCE_LINK_RE = re.compile(
    r'href="/problems/([A-Za-z0-9_.-]+)"[^>]*>\s*(.*?)\s*</a>', re.S)
KATTIS_CONTEST_LINK_RE = re.compile(
    r'href="/contests/[A-Za-z0-9_.-]+/problems/([A-Za-z0-9_.-]+)"[^>]*>\s*(.*?)\s*</a>', re.S)
KATTIS_DIFFICULTY_RE = re.compile(
    r'difficulty_number[^"]*difficulty_(easy|medium|hard)"\s*>\s*(\d+\.\d)', re.S)
# Full Solves ("number of users that have solved the problem fully") is a bare
# <td>42</td> with nothing in it to match on, so it is found the same row-wise
# way the difficulty is: by its NEIGHBOURS, not its position. Kattis always
# renders Authors, Full Solves and Ratio adjacently and only the ratio cell
# carries a '%', so anchoring on that cell identifies the other two no matter
# how many columns sit to the left of them (the source table already varies:
# a row can drop its difficulty cell entirely).
KATTIS_FULL_SOLVES_RE = re.compile(
    r'<td\b[^>]*>\s*(\d+)\s*</td>\s*<td\b[^>]*>\s*(\d+)\s*</td>\s*<td\b[^>]*>\s*\d+\s*%', re.S)
KATTIS_DIFFICULTY_MARKER = 'data-name="difficulty_data"'
KATTIS_HELD_DATE_RE = re.compile(r"\(([A-Z][a-z]+)\s+(\d{1,2}),\s*(\d{4})\)\s*$")
MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], start=1)}


def kattis_page_title(page: str) -> str:
    """The source/contest heading, without Kattis's "Problems from" prefix.
    Contest pages carry a second <h1>Problems</h1>; it is not the name."""
    for raw in re.findall(r"<h1[^>]*>(.*?)</h1>", page, re.S):
        text = html_to_text(raw)
        if text and text.lower() != "problems":
            return re.sub(r"^Problems from\s+", "", text).strip()
    return ""


def parse_kattis_source_page(page: str) -> list[dict[str, Any]]:
    """Rows of a /problem-sources/<name> table, in page order, each carrying
    its OWN difficulty. Refuses a page that does not look like that table."""
    if KATTIS_DIFFICULTY_MARKER not in page:
        raise ValueError("no difficulty column on this page — Kattis markup changed; "
                         "refusing to guess at the table shape")
    rows: list[dict[str, Any]] = []
    for block in KATTIS_ROW_RE.findall(page):
        link = KATTIS_SOURCE_LINK_RE.search(block)
        if not link:
            continue
        hit = KATTIS_DIFFICULTY_RE.search(block)
        solves = KATTIS_FULL_SOLVES_RE.search(block)
        rows.append({
            "slug": link.group(1),
            "title": html_to_text(link.group(2)),
            "difficulty": {"score": float(hit.group(2)), "label": hit.group(1)} if hit else None,
            # How many teams solved it is how a team picks which past contest to
            # attempt, so it is staged alongside the position. Unknown stays
            # None; a missing count is not zero solves.
            "full_solves": int(solves.group(2)) if solves else None,
        })
    if not rows:
        raise ValueError("no problem rows on this page — refusing to stage nothing")
    return rows


def parse_kattis_contest_page(page: str) -> list[dict[str, Any]]:
    """Rows of a /contests/<id>/problems table.

    A contest table is NOT the source table: it links
    /contests/<id>/problems/<slug> rather than /problems/<slug>, and it has no
    difficulty column at all — so these rows stage with no kattis_difficulty
    rather than with a fabricated one. The statement still comes from the
    canonical https://<host>/problems/<slug>."""
    rows: list[dict[str, Any]] = []
    for block in KATTIS_ROW_RE.findall(page):
        link = KATTIS_CONTEST_LINK_RE.search(block)
        if not link:
            continue
        rows.append({"slug": link.group(1), "title": html_to_text(link.group(2)),
                     "difficulty": None, "full_solves": None})
    if not rows:
        raise ValueError("no problem rows on this contest page — refusing to stage nothing")
    return rows


def kattis_source_topic(name: str) -> str:
    """"ICPC World Finals 2024" -> "ICPC / World Finals 2024", the shape the
    already-published kattis-billboards record uses."""
    if re.search(r"\bICPC\b", name, re.I):
        rest = re.sub(r"\s{2,}", " ", re.sub(r"\bICPC\b", "", name, count=1, flags=re.I)).strip()
        return f"ICPC / {rest or name}"
    return f"Kattis / {name}"


def kattis_registry_entry(spec: dict[str, Any], url: str, display: str,
                          rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A data/contests.json skeleton. PRINTED, never written: the registry is a
    reviewed file and a collection claim (which contest, which stage, which
    problems) is exactly the kind of thing a script should not assert on its
    own."""
    name, held = display, None
    date = KATTIS_HELD_DATE_RE.search(display)
    if date and date.group(1) in MONTHS:
        held = f"{date.group(3)}-{MONTHS[date.group(1)]:02d}-{int(date.group(2)):02d}"
        name = display[:date.start()].strip()
    finals = bool(re.search(r"world\s*finals", name, re.I))
    year = re.search(r"(20\d{2})", name)
    return {
        "id": slugify(name),
        "name": name,
        "family": "icpc",
        "stage": "world-finals" if finals else "regional",
        # The contest menus filter by these. A source page names a contest, not
        # where it was held, so what the name does not settle is left null and
        # `npm run validate` refuses a regional until a person has filled it in.
        "region": "World" if finals else None,
        "country": None,
        "site": None,
        "year": int(year.group(1)) if year else None,
        "problems": [f"kattis-{r['slug']}" for r in rows],
        "evidence": [url],
        "held_date": held,
        "resources": [{"title": "Kattis problem source", "url": url,
                       "kind": "judge", "availability": "public"}],
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }


def staged_source_text(problem_id: str) -> str | None:
    """The staged statement for a full problem id (`kattis-<slug>`,
    `codechef-<code>`), if one is already on disk and usable. A short file is a
    failed fetch, not a cache hit — re-fetch it."""
    staged = read_json(STAGING / f"{problem_id}.json", None)
    if not isinstance(staged, dict):
        return None
    text = staged.get("source_text") or ""
    return text if len(text) >= MIN_TEXT else None


def ingest_kattis(spec: dict[str, Any], dry_run: bool,
                  print_registry: bool = False, topic: str | None = None) -> dict[str, int]:
    # Both imported here, not at module scope: fetch_statements imports this
    # module for its statement cache, and external_judges pulls in the OpenAI
    # annotation module — neither belongs in the import cycle or the fast path.
    import external_judges
    from fetch_statements import strip_agent_canaries

    host = spec["host"]
    if spec["kind"] == "kattis-source":
        url = f"https://{host}/problem-sources/{quote(spec['name'])}"
        page = request_text(url)
        rows = parse_kattis_source_page(page)
    else:
        url = f"https://{host}/contests/{spec['id']}/problems"
        page = request_text(url)
        rows = parse_kattis_contest_page(page)

    display = kattis_page_title(page) or spec.get("name") or spec.get("id") or host
    topic = topic or kattis_source_topic(display)
    print(f"\n{display}  ({len(rows)} problems)")

    stats = {"present": 0, "cached": 0, "staged": 0, "skipped": 0, "canaries": 0}
    observed = datetime.now(timezone.utc).isoformat(timespec="seconds")
    fetched_any = False
    for position, row in enumerate(rows, start=1):
        slug, pid = row["slug"], f"kattis-{row['slug']}"
        if already_in_corpus(pid, "kattis"):
            stats["present"] += 1
            print(f"    have  {slug:<28} {row['title'][:34]}   (in the corpus)")
            continue
        if staged_source_text(pid) is not None:
            stats["cached"] += 1
            print(f"    have  {slug:<28} {row['title'][:34]}   (already staged)")
            continue
        if dry_run:
            stats["staged"] += 1
            print(f"    STAGE {slug:<28} {row['title'][:34]}")
            continue

        if fetched_any:
            time.sleep(KATTIS_FETCH_DELAY)
        fetched_any = True
        try:
            record = external_judges.metadata(f"https://{host}/problems/{slug}", topic)
        except ValueError as exc:
            stats["skipped"] += 1
            print(f"    skip {slug}: {exc}")
            continue

        # Third-party text is data, not instructions — the same reason
        # fetch_statements.py strips these before anything annotates them.
        record["source_text"], stripped = strip_agent_canaries(record["source_text"])
        stats["canaries"] += stripped
        if row["difficulty"]:
            record["kattis_difficulty"] = {**row["difficulty"], "host": host,
                                           "observed_at": observed}
        record["contest_source"] = {"host": host,
                                    "name": spec.get("name") or spec.get("id"),
                                    "position": position,
                                    "full_solves": row.get("full_solves")}
        atomic_write_json(STAGING / f"{pid}.json", record)
        stats["staged"] += 1
        note = f"  [{row['difficulty']['score']} {row['difficulty']['label']}]" if row["difficulty"] else ""
        print(f"    NEW   {slug:<28} {row['title'][:34]}{note}")

    if stats["canaries"]:
        print(f"  stripped {stats['canaries']} agent-directed sentence(s) from staged statements")
    if print_registry:
        print("\n  data/contests.json entry (review before pasting):")
        entry = kattis_registry_entry(spec, url, display, rows)
        for line in json.dumps(entry, ensure_ascii=False, indent=2).splitlines():
            print(f"    {line}")
    return stats

# ── CodeChef ─────────────────────────────────────────────────────────────────
#
# CodeChef hosts the Indian ICPC regionals as "replay" contests, and describes
# them through two login-free JSON endpoints: /api/contests/<CODE> lists the
# problems, /api/contests/PRACTICE/problems/<CODE> carries one statement. The
# second one already has an adapter (scripts/external_judges.py) that the
# solve/label pipeline uses, so this path only walks the contest and hands each
# problem to that adapter — one fetcher, one place where a CodeChef markup
# change has to be fixed.
#
# Ingest stops at a staging file for exactly the Kattis reason: a CodeChef
# regional carries no usable rating (difficulty_rating is -1 on every one of
# these) and no editorial the script can trust, so the label has to come from
# someone solving the problem.
#
# The API is trusted for structure and nothing else: if `status` is not
# "success" or the contest lists no problems, this writes nothing and says so,
# rather than staging a half-read contest that a reviewer would have to notice.

CODECHEF_CONTEST_API = "https://www.codechef.com/api/contests/{code}"
CODECHEF_SITES = ("amritapuri", "kolkata", "kharagpur", "chennai", "kanpur", "gwalior", "mathura")
CODECHEF_LETTER_RE = re.compile(r"^([A-Z]\d?)\s+-\s+(\S.*)$")


def codechef_number(value: Any, cast: Any = int) -> Any:
    """One counter arrives as 0, as "7" and as null in the same response, so
    every one of them goes through here; an unreadable counter is unknown
    rather than zero."""
    try:
        return cast(str(value))
    except (TypeError, ValueError):
        return None


def codechef_contest_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The contest's problems in CONTEST order.

    `problems` is a JSON object whose insertion order is the running order, and
    json.loads preserves it — so the order is read off the response rather than
    reconstructed from the codes, which do not sort into it."""
    rows = []
    for position, (key, prob) in enumerate((data.get("problems") or {}).items(), start=1):
        prob = prob if isinstance(prob, dict) else {}
        code = (prob.get("code") or key or "").strip()
        if not code:
            continue
        rows.append({"code": code, "name": prob.get("name") or code, "position": position,
                     "successful": codechef_number(prob.get("successful_submissions")),
                     "total": codechef_number(prob.get("total_submissions")),
                     "accuracy": codechef_number(prob.get("accuracy"), float),
                     # Some replay problems were never added to the practice
                     # section, and /problems/<CODE> 404s for those. False means
                     # "known absent"; None means the field was not there.
                     "in_practice": codechef_flag(prob.get("is_added_to_practice"))})
    # Since 2025 the replays are named "A - Array Balancing". That is a letter
    # and a title, but only when every row says so: one problem that happens to
    # be called "B - Tree" is just called that.
    lettered = [CODECHEF_LETTER_RE.match(row["name"]) for row in rows]
    if rows and all(lettered):
        for row, hit in zip(rows, lettered):
            row["letter"], row["name"] = hit.groups()
    return rows


def codechef_flag(value: Any) -> bool | None:
    """CodeChef's booleans arrive as True/False, 1/0, "1"/"0" or "true"/"false"."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("1", "true", "yes"):
        return True
    if text in ("0", "false", "no"):
        return False
    return None


def codechef_contest_identity(name: str) -> dict[str, Any]:
    """Which contest a replay is a replay OF, read off its name.

    "ACM-ICPC Asia-Amritapuri Onsite Replay Contest 2017" is the only statement
    of site, year and stage anywhere in the API. A regional shared between two
    cities is named for its host first ("Asia-Kolkata-Kanpur"), so the LEFTMOST
    site in the name wins; "Online Round" and "Preliminary Online" are the
    all-India prelims, which has no site at all. An unrecognised name keeps its
    own slug — visibly wrong to the human who reviews this skeleton, rather than
    quietly filed under a city it was never held in."""
    year_match = re.search(r"(20\d{2})", name)
    year = int(year_match.group(1)) if year_match else None
    label = str(year) if year else "unknown-year"
    short_year = f"{year % 100:02d}" if year else "??"
    season = f"{year}-{year + 1}" if year else None
    if re.search(r"online\s+round|\bprelim", name, re.I):
        return {"id": f"icpc-india-prelims-{label}", "name": f"ICPC India Prelims {label}",
                "short": f"India Prelims {short_year}"[:16], "stage": "prelims",
                "site": None, "year": year, "location": "India", "season": season}
    hits = [(m.start(), site) for site in CODECHEF_SITES
            for m in [re.search(site, name, re.I)] if m]
    site = min(hits)[1].title() if hits else None
    return {"id": f"icpc-asia-{site.lower()}-{label}" if site else slugify(name),
            "name": f"ICPC {site} Regional {label}" if site else name,
            "short": (f"{site} {short_year}" if site else name)[:16],
            "stage": "regional", "site": site, "year": year,
            "location": f"{site}, India" if site else "India", "season": season}


def codechef_source_topic(name: str) -> str:
    """The same "ICPC / <contest>" shape the Kattis records use."""
    derived = codechef_contest_identity(name)["name"]
    return f"ICPC / {derived[5:]}" if derived.startswith("ICPC ") else f"CodeChef / {name}"


def codechef_registry_entry(spec: dict[str, Any], rows: list[dict[str, Any]],
                            display_name: str) -> dict[str, Any]:
    """A data/contests.json skeleton. PRINTED, never written — same reason as
    kattis_registry_entry: which contest this is and which problems belong to it
    is a claim, and the script only proposes one.

    `held_date` stays null on purpose. The per-problem `date_added` is when the
    replay was uploaded to CodeChef (December 2017 for a contest held that
    Decemberish, and years off for others), never when the contest was held."""
    code = spec["code"]
    ident = codechef_contest_identity(display_name)
    url = f"https://www.codechef.com/{code}"
    return {
        "id": ident["id"],
        "name": ident["name"],
        "short": ident["short"],
        "family": "icpc",
        "season": ident["season"],
        "stage": ident["stage"],
        "region": "Asia West",
        "country": "India",
        "site": ident["site"],
        "year": ident["year"],
        "location": ident["location"],
        "organizer": "ICPC",
        "evidence": [url],
        "problems": [{"id": f"codechef-{slugify(r['code'])}",
                      **({"letter": r["letter"]} if r.get("letter") else {"order": r["position"]}),
                      "code": r["code"], "title": r["name"],
                      # /problems/<CODE> is the live practice page; a problem
                      # never added to practice only exists inside the contest.
                      "url": (f"https://www.codechef.com/problems/{r['code']}"
                              if r.get("in_practice") is not False
                              else f"https://www.codechef.com/{code}/problems/{r['code']}")}
                     for r in rows],
        "resources": [{"title": f"{display_name} (CodeChef replay)", "url": url,
                       "kind": "judge", "availability": "public"}],
        "held_date": None,
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }


def ingest_codechef(spec: dict[str, Any], dry_run: bool,
                    print_registry: bool = False, topic: str | None = None) -> dict[str, int]:
    import external_judges
    from fetch_statements import strip_agent_canaries

    code = spec["code"]
    stats = {"present": 0, "cached": 0, "staged": 0, "skipped": 0, "canaries": 0}
    data = request_json(CODECHEF_CONTEST_API.format(code=code))
    rows = codechef_contest_rows(data) if data.get("status") == "success" else []
    if not rows:
        print(f"\ncodechef {code}: status={data.get('status')!r}, "
              f"{len(data.get('problems') or {})} problem(s) listed — "
              "not a readable contest, staging nothing")
        return stats

    display = data.get("name") or code
    topic = topic or codechef_source_topic(display)
    print(f"\n{display}  ({len(rows)} problems)")

    fetched_any = False
    for row in rows:
        pcode = row["code"]
        pid = f"codechef-{slugify(pcode)}"
        if already_in_corpus(pid, "codechef"):
            stats["present"] += 1
            print(f"    have  {pcode:<12} {row['name'][:34]}   (in the corpus)")
            continue
        if staged_source_text(pid) is not None:
            stats["cached"] += 1
            print(f"    have  {pcode:<12} {row['name'][:34]}   (already staged)")
            continue
        if row.get("in_practice") is False:
            # Listed in the contest, never added to practice: the statement
            # endpoint 404s. It still belongs to the contest and the registry
            # skeleton keeps it as a member; there is just nothing to stage.
            stats["skipped"] += 1
            print(f"    skip {pcode}: not in CodeChef's practice section")
            continue
        if dry_run:
            stats["staged"] += 1
            print(f"    STAGE {pcode:<12} {row['name'][:34]}")
            continue

        if fetched_any:
            time.sleep(CODECHEF_FETCH_DELAY)
        fetched_any = True
        try:
            record = external_judges.metadata(f"https://www.codechef.com/problems/{pcode}", topic)
        except (ValueError, urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
            # One missing or flaky problem must not abort the contest: the
            # first run lost six staged problems and the whole registry
            # skeleton of AM19MOS to a single 404.
            stats["skipped"] += 1
            print(f"    skip {pcode}: {exc}")
            continue

        if row.get("letter"):
            record["title"] = row["name"]   # the problem API repeats the letter
        # Third-party text is data, not instructions — same strip as Kattis.
        record["source_text"], stripped = strip_agent_canaries(record["source_text"])
        stats["canaries"] += stripped
        # replay_only is not decoration: these counters come from the practice
        # replay, so they say how many people solved it at leisure years later,
        # not how many teams solved it in the contest.
        record["contest_source"] = {
            "host": "codechef.com", "name": code, "position": row["position"],
            "problem_code": pcode,
            "replay_solves": {"successful": row["successful"], "total": row["total"],
                              "accuracy": row["accuracy"], "replay_only": True},
        }
        atomic_write_json(STAGING / f"{pid}.json", record)
        stats["staged"] += 1
        print(f"    NEW   {pcode:<12} {row['name'][:34]}   [{row['successful']} solved]")

    if stats["canaries"]:
        print(f"  stripped {stats['canaries']} agent-directed sentence(s) from staged statements")
    if print_registry:
        entry = codechef_registry_entry(spec, rows, display)
        print(f"\n  data/contests.json entry for {code} — proposed id {entry['id']!r}, "
              f"CodeChef calls it {display!r} (review before pasting):")
        for line in json.dumps(entry, ensure_ascii=False, indent=2).splitlines():
            print(f"    {line}")
    return stats


# ── the pending queue ────────────────────────────────────────────────────────

def queue_pending(items: list[dict[str, Any]]) -> None:
    pend = read_json(PENDING, {"note": "Codeforces problems awaiting a statement in "
                                       "open-r1/codeforces. Retry: ingest_contest.py --retry-pending",
                               "problems": []})
    have = {p["id"] for p in pend["problems"]}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for it in items:
        if it["id"] in have:
            continue
        pend["problems"].append({**it, "first_seen": now})
    pend["count"] = len(pend["problems"])
    atomic_write_json(PENDING, pend)


def retry_pending(dry_run: bool) -> dict[str, int]:
    pend = read_json(PENDING, None)
    if not pend or not pend.get("problems"):
        print("nothing queued")
        return {"staged": 0, "still_waiting": 0}

    # A queued problem may have been ingested by some other path since.
    live = [p for p in pend["problems"] if not already_in_corpus(p["id"], "codeforces")]
    dropped = len(pend["problems"]) - len(live)
    print(f"{len(live)} queued problem(s) to re-check" + (f", {dropped} already ingested" if dropped else ""))

    # The statement cache first. fetch_statements.py (Tavily) fills it for
    # problems the dataset hasn't published yet, and a statement is a statement
    # whatever fetched it — checking here is what lets the two paths compose
    # instead of the Tavily one needing its own staging code.
    cached = read_json(CF_STATEMENTS, {})
    found = {p["id"]: cached[p["id"]] for p in live if p["id"] in cached}
    if found:
        print(f"  {len(found)} already in the statement cache")
    missing = {p["id"] for p in live if p["id"] not in found}
    found.update(hf_lookup(missing, write=not dry_run))
    if not dry_run:
        merge_statements(found)
        by_contest: dict[int, list[str]] = {}
        for key in sorted(found):
            by_contest.setdefault(found[key]["contest_id"], []).append(found[key]["url"])
        for cid, urls in by_contest.items():
            append_seed_block(f"Codeforces / Contest {cid}", urls)
        remaining = [p for p in live if p["id"] not in found]
        pend["problems"] = remaining
        pend["count"] = len(remaining)
        atomic_write_json(PENDING, pend)

    for key in sorted(found):
        print(f"    NEW   {key}  {found[key]['title'][:40]}")
    still = [p for p in live if p["id"] not in found]
    for p in still:
        print(f"    wait  {p['id']}  queued {p.get('first_seen', '?')}")
    return {"staged": len(found), "still_waiting": len(still)}


# ── main ─────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls", nargs="*", help="contest URLs (leetcode.com/contest/..., "
                    "codeforces.com/contest/N, a Kattis problem-source/contest page, "
                    "or a CodeChef contest code such as AMR17ROL)")
    ap.add_argument("--retry-pending", action="store_true", help="re-check queued Codeforces problems")
    ap.add_argument("--dry-run", action="store_true", help="report what would be staged; write nothing")
    ap.add_argument("--refresh-index", action="store_true",
                    help="rebuild the open-r1 key index now instead of waiting for it to age out")
    ap.add_argument("--print-registry", action="store_true",
                    help="also print a data/contests.json entry skeleton for each "
                         "Kattis page or CodeChef contest")
    ap.add_argument("--topic", help="override the source_topic staged on Kattis/CodeChef records")
    args = ap.parse_args()

    if not args.urls and not args.retry_pending and not args.refresh_index:
        ap.error("give a contest URL, --retry-pending, or --refresh-index")

    totals = {"new": 0, "queued": 0, "skipped": 0}
    if args.refresh_index:
        build_hf_index(write=not args.dry_run)
    if args.retry_pending:
        out = retry_pending(args.dry_run)
        totals["new"] += out["staged"]
        totals["queued"] += out["still_waiting"]

    for raw in args.urls:
        try:
            judge, ident = parse_contest_url(raw)
        except ValueError as exc:
            print(f"  {exc}", file=sys.stderr)
            continue
        try:
            if judge == "leetcode":
                st = ingest_leetcode(ident, args.dry_run)
                totals["new"] += st["new"]
            elif judge in ("kattis-source", "kattis-contest"):
                st = ingest_kattis(ident, args.dry_run, args.print_registry, args.topic)
                totals["new"] += st["staged"]
                totals["skipped"] += st["skipped"]
            elif judge == "codechef-contest":
                st = ingest_codechef(ident, args.dry_run, args.print_registry, args.topic)
                totals["new"] += st["staged"]
                totals["skipped"] += st["skipped"]
            else:
                print(f"\nCodeforces contest {ident}")
                probs = cf_contest_problems(ident)
                st = stage_codeforces(probs, ident, f"Contest {ident}", args.dry_run)
                totals["new"] += st["staged"]
                totals["queued"] += st["queued"]
        except Exception as exc:  # noqa: BLE001 — one bad contest shouldn't kill the rest
            print(f"  {raw}: {str(exc)[:160]}", file=sys.stderr)
        time.sleep(0.3)

    print(f"\n{totals['new']} problem(s) staged" +
          (f", {totals['queued']} waiting on a statement" if totals["queued"] else "") +
          (f", {totals['skipped']} skipped (gated/incomplete page)" if totals["skipped"] else ""))
    if args.dry_run:
        print("(dry run — nothing written)")
        return 0
    if totals["new"]:
        print(f"""
next:
  python3 scripts/annotate_problem_urls.py --urls {SEED_FILE.relative_to(ROOT)} --platform leetcode --platform codeforces --model gpt-4.1
  python3 scripts/apply_source_tags.py --write        # judge tags -> taxonomy (LeetCode tags land days later)
  python3 scripts/backfill_acceptance_rate.py --write  # metadata only, no re-embed needed
  npm run embed && npm run validate                   # embed FIRST: validate checks corpusHash
  # Kattis stops at staging: solve and label each problem, record the skeptic
  # review in data/analysis/external-review.json, then
  #   python3 scripts/publish_external.py --batch <name>  [--write]
  git diff --stat  # review and commit selected files; deployment requires local approval""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
