#!/usr/bin/env python3
"""Publish staged statements as searchable, labels-pending records.

    python3 scripts/publish_pending.py                # dry run: every staged CodeChef statement
    python3 scripts/publish_pending.py --write
    python3 scripts/publish_pending.py --contest AMR17ROL --write
    python3 scripts/publish_pending.py --collection icpc-asia-yokohama-2026 --write

This is tier one of a two-tier ingest. A record written here carries the
problem's own statement (an extractive lead, never an LLM summary) and the
judge's own tags, and NOTHING of ours: `patterns` is empty and
`review_status` is "labels-pending". That is the honest claim — nobody here
has solved the problem — and it has a useful side effect: with no patterns the
record can never match a technique filter, so it cannot pollute exactly the
queries this corpus exists to answer. It still ranks on its words.

Kattis and Codeforces gyms publish no tags, so a record from them is the
statement alone and `annotation.model` says "statement-only". They are published
one registry collection at a time (`--collection`), because data/contests.json
already knows which problems a contest had and what each one is called.

Tier two (`scripts/publish_external.py`) later replaces the lead and the empty
patterns in place, after a derived solution and an independent skeptic review,
and drops `review_status`. This script never touches a record that already
exists, so a reviewed record cannot be downgraded by re-running it.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from annotate_problem_urls import slugify  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

ANNOTATION_VERSION = "problem-patterns-v1"
JUDGE_TAGS = "codechef-judge-tags"
STATEMENT_ONLY = "statement-only"
REVIEW_STATUS = "labels-pending"
MAX_STATEMENT_CHARS = 600   # scripts/validate_corpus.js warns above this
# The lead is cut well under the validator's ceiling: corpus summaries run
# ~180 characters, and 500-character leads were three times the norm. They
# did not change bm25 at all, but they were enough to push a title query that
# already sat at tfidf rank 100 ("two sum") one place past the Recall@100
# window. Shorter leads keep the index closer to its own shape.
LEAD_CHARS = 300
MAX_LABELS = 12
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# Not after "..." (a_1, ..., a_n) and not after a list number ("2. Two players").
SENTENCE_END = re.compile(r"(?<=[.!?])(?<!\.\.\.)(?<![.!?:] \d\.)\s+")

# A Codeforces statement opens with its limits, which say nothing about it.
CODEFORCES_HEADER = re.compile(r"\Atime limit per test.*?\boutput\s+standard output\s+", re.S)
# Where the description ends: the Input heading (Kattis text arrives as one
# line, so there it is just a capitalised word), or its first sentence on pages
# that lost their headings.
INPUT_SECTION = re.compile(r"\s(?:(?:Input|Interaction)(?: Format)?\s+(?=[A-Z$])"
                           r"|(?=The (?:first line|input) (?:of|contains|consists|is|starts|begins)\b))")
# The sentence that asks the question, surest wording first. "If it cannot be
# done, report so" usually comes after the question and is not it.
ASK = [re.compile(p, re.I) for p in (
    r"^(?!If\b|.*\bcan be (?:shown|prove[nd])\b).*(?:\bcan you\b|\b(?:task|goal|job) is to\b|\bquestion is\b"
    r"|\b(?:determine|find|compute|calculate|count|decide|what is|how (?:many|much|long|large)|minimi[sz]e|maximi[sz]e)\b)",
    r"\b(?:determine|find|compute|calculate|minimum|maximum|output|print|report|tell|help|to know|write a program|task)\b")]
TEX = {"le": " <= ", "leq": " <= ", "ge": " >= ", "geq": " >= ", "ne": " != ", "neq": " != ", "lt": " < ", "gt": " > ",
       "times": " x ", "cdot": " * ", "oplus": " xor ", "lor": " or ", "land": " and ", "lnot": " not ", "bmod": " mod ",
       "ldots": "...", "dots": "...", "cdots": "...", "ell": "l"}


def plain(text: str) -> str:
    """The statement as one line of prose: no limits, table rows or TeX."""
    t = CODEFORCES_HEADER.sub("", text or "").replace("$$$", "$").replace("\\\\", "\\")
    t = re.sub(r"(?m)^[ \t]*\|.*$", " ", t)
    t = re.sub(r"(?<=\w)- \$", "-$", t)
    t = re.sub(r"(?<=\d\$) s\b", "s", t)
    t = re.sub(r"\$([^$\n]{1,60})\$", r"\1", t)
    t = re.sub(r"\\[\[\]()]", " ", t)
    t = re.sub(r"\^\{?\\circ\}?", " degrees", t)
    t = re.sub(r"\\(?:text[a-z]*|math[a-z]+|operatorname|emph)\s*\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\([A-Za-z]+)", lambda m: TEX.get(m.group(1), m.group(1)), t)
    t = re.sub(r"\\(.)", r"\1", t)
    t = re.sub(r"([_^])\{(\w+)\}", r"\1\2", t)
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r" (?=[,.;:!?)](?:\s|$))", "", t)


def clip(text: str, limit: int) -> str:
    """`text`, cut after a word if it is longer than `limit`."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    return cut[: cut.rfind(" ")].rstrip(",;: ") + "…"


def extractive_lead(text: str, limit: int = LEAD_CHARS) -> str:
    """The opening of the statement and the sentence that asks the question, in
    at most `limit` characters. Deterministic; no model.

    A contest statement opens with a story and ends with the ask. The opening
    alone ("Beatriz always enjoyed reading") says nothing a search could use."""
    t = plain(INPUT_SECTION.split(text or "", maxsplit=1)[0])
    if len(t) < 60:
        t = plain(text)
    if len(t) <= limit:
        return t
    sentences = [s for s in SENTENCE_END.split(t) if s and not re.match(r"Figure \d+:", s)]
    end = next((i for wording in ASK for i in range(len(sentences) - 1, 0, -1) if wording.search(sentences[i])), 0)
    start, ask = end, clip(sentences[end], limit * 2 // 3) if end else ""
    # "What is this minimum number?" needs the sentence before it.
    if end > 1 and len(ask) < 60 and len(ask) + len(sentences[end - 1]) < limit * 2 // 3:
        start, ask = end - 1, f"{sentences[end - 1]} {ask}"
    room = limit - (len(ask) + 3 if ask else 0)
    opening = clip(sentences[0], room)
    used = 1
    while used < (start or len(sentences)) and len(opening) + 1 + len(sentences[used]) <= room:
        opening += " " + sentences[used]
        used += 1
    if not ask:
        return opening
    return f"{opening} {ask}" if used == start or opening.endswith("…") else f"{opening} … {ask}"


def judge_tags(staged: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    for tag in staged.get("judge_tags") or []:
        tag = str(tag).strip().lower()
        if SLUG_RE.match(tag) and tag not in seen:
            seen.append(tag)
        if len(seen) >= MAX_LABELS:
            break
    return seen


def build_pending_record(staged: dict[str, Any], now: int | None = None) -> dict[str, Any]:
    pid = staged["id"]
    platform = staged.get("platform") or "codechef"
    code = ((staged.get("contest_source") or {}).get("problem_code")
            or pid.split("-", 1)[-1].upper())
    source_url = staged.get("source_url") or f"https://www.codechef.com/problems/{code}"
    codechef = platform == "codechef"
    record = {
        "id": pid,
        "title": staged.get("title") or "",
        "slug": staged.get("slug") or pid.split("-", 1)[-1],
        "platform": platform,
        "source_url": source_url,
        "source_topic": staged.get("source_topic") or "",
        "source_tags": staged.get("source_tags") or [],
        "statement": extractive_lead(staged.get("source_text") or ""),
        "tags": judge_tags(staged),
        "patterns": [],
        "review_status": REVIEW_STATUS,
        "annotation": {
            "version": ANNOTATION_VERSION,
            "model": JUDGE_TAGS if codechef else STATEMENT_ONLY,
            "generated_at_unix": int(now if now is not None else time.time()),
            "pattern_confidence": {},
            "reviewed_by": None,
            "evidence": (f"https://www.codechef.com/api/contests/PRACTICE/problems/{code}"
                         if codechef else source_url),
        },
        # No comparable rating exists for these; a guessed tier would be
        # indistinguishable from a measured one.
        "difficulty": None,
    }
    for key in ("kattis_difficulty", "contest_source"):
        if staged.get(key):
            record[key] = staged[key]
    return record


def collection_entries(collection_id: str, root: Path) -> list[dict[str, Any]]:
    """A staged-shaped entry for each problem of a registry collection whose
    statement we hold: Kattis and CodeChef in external staging, Codeforces in
    the statement cache. The rest stay links on the contest page."""
    read = lambda *parts: json.loads(root.joinpath("data", *parts).read_text())
    collection = next((c for c in read("contests.json")["collections"] if c["id"] == collection_id), None)
    if collection is None:
        raise SystemExit(f"no collection {collection_id!r} in data/contests.json")
    cache = read("cache", "codeforces_statements.json")
    entries = []
    for member in collection["problems"]:
        member = member if isinstance(member, dict) else {"id": member}
        pid = member["id"]
        staged = root / "data" / "analysis" / "external-staging" / f"{pid}.json"
        if staged.exists():
            entries.append(json.loads(staged.read_text()))
        elif pid in cache:
            title = member.get("title") or cache[pid]["title"]
            entries.append({
                "id": pid, "platform": "codeforces", "title": title,
                "slug": f"{pid.split('-', 1)[1]}-{slugify(title)}",
                "source_url": cache[pid]["url"],
                "source_topic": "ICPC / " + collection["name"].removeprefix("ICPC "),
                "source_text": cache[pid]["statement"],
            })
        else:
            print(f"  link  {pid}: no statement held")
    return entries


def eligible(staged: dict[str, Any]) -> tuple[bool, str]:
    codechef = (staged.get("platform") or "codechef") == "codechef"
    if codechef and (staged.get("contest_source") or {}).get("host") != "codechef.com":
        return False, "not a CodeChef contest record"
    if len(plain(staged.get("source_text") or "")) < 150:
        return False, "statement too short"
    if codechef and not judge_tags(staged):
        return False, "no judge tags (nothing indexable beyond the statement)"
    return True, ""


def run(write: bool, contest: str | None, root: Path = ROOT, rewrite_pending: bool = False,
        collection: str | None = None) -> dict[str, int]:
    staging, corpus = root / "data" / "analysis" / "external-staging", root / "data" / "problemset_llm"
    stats = {"written": 0, "exists": 0, "skipped": 0}
    entries = (collection_entries(collection, root) if collection
               else [json.loads(p.read_text()) for p in sorted(staging.glob("codechef-*.json"))])
    for staged in entries:
        cs = staged.get("contest_source") or {}
        if contest and cs.get("name") != contest:
            continue
        ok, why = eligible(staged)
        if not ok:
            stats["skipped"] += 1
            print(f"  skip  {staged.get('id')}: {why}")
            continue
        record = build_pending_record(staged)
        out = corpus / record["platform"] / f"{staged['id']}.json"
        if out.exists():
            # A record that has been reviewed (no review_status) is never
            # touched. A record still pending may be regenerated, so a change
            # to the lead rule can be applied to the whole tier at once.
            current = json.loads(out.read_text())
            if not (rewrite_pending and current.get("review_status") == REVIEW_STATUS):
                stats["exists"] += 1
                print(f"  have  {staged['id']}  (never overwritten)")
                continue
        stats["written"] += 1
        print(f"  {'wrote' if write else 'would write'} {out.relative_to(root)}  "
              f"[{len(record['statement'])} chars, tags: {', '.join(record['tags']) or 'none'}]")
        if write:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    print(f"{stats['written']} {'written' if write else 'publishable'}, {stats['exists']} already present, "
          f"{stats['skipped']} skipped" + ("" if write else "  (dry run — nothing written)"))
    if stats["written"] and write:
        print("next: npm run embed && npm run validate && npm run bench && npm run test:search")
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true", help="write records (default: dry run)")
    ap.add_argument("--contest", help="only this CodeChef contest code, e.g. AMR17ROL")
    ap.add_argument("--collection", help="only the problems of this data/contests.json collection")
    ap.add_argument("--rewrite-pending", action="store_true",
                    help="regenerate records that are still labels-pending (reviewed records are never touched)")
    args = ap.parse_args(argv)
    run(args.write, args.contest, rewrite_pending=args.rewrite_pending, collection=args.collection)
    return 0


if __name__ == "__main__":
    sys.exit(main())
