# Competition practice

Competitions live in the judge row: a `+ competition` chip at its end opens a
picker (arrow keys, Enter, Escape, click-outside), and each active competition
is a removable chip beside the judge chips. The chip is hidden until the
registry loads and while every collection is already active, so an unused
feature has no footprint. Selected collections form a union; judge, difficulty,
technique and progress filters intersect that union. A collection link restores
its selection through `contest=id,id`. Unknown collection IDs produce no
matches rather than broadening the search.

Adding or removing a competition is the one facet change that pushes a history
entry, so Back undoes it; typing and every other facet still replace the
current entry, because a debounced search box must not bury the previous page
under partial queries. Back and Forward re-apply the whole URL state through
one function, the same one the page boots from. Logout keeps competitions, as
it keeps judges. A `practice=1` link ignores `contest=` on load — practice
excludes the source contest by definition, so the pair can only be empty.

Contests can also be chosen by where and when they ran. Five menus under
Filters — region (ICPC's own: Asia West, Asia Pacific, Asia East and so on),
country, city, year and round — narrow each other, and the contests that remain
are listed newest first above the results, each one a click from its contest
page. The URL carries the choice as
`region=asia-west&country=india&site=kanpur&year=2026&stage=regional`. Values of
one facet are alternatives (`stage=prelims,online-round`), different facets have
to hold for the same contest, and a combination nothing satisfies matches
nothing. `kanpur 2026` typed as a search appears in no statement, so the page
offers that contest instead. `year` is the one in the contest's name: Amritapuri
2025 is 2025 although it was held in January 2026. The registry validator wants
a region and a year on every ICPC contest and refuses a city that two entries
put in different countries, because every value is a menu entry.

Collection membership is separate from judge and technique. Browse uses the
published problem order. Every card that belongs to a collection carries a
small competition tag (the collection's short name); clicking it adds that
collection. Technique labels on a card are hidden by default behind a per-user
switch — one card reveals with a click, the switch reveals all of them, and
difficulty is always visible. `:compare` is a ranker lens and
ignores collections; the status line says so. A resource can link an official
booklet, editorial, practice judge or non-coding round without becoming a
ranked problem. Counts distinguish searchable members from members still
awaiting statement or solution review, and a collection with no indexed
problems says so in the status line instead of reading as a broken filter.

With exactly one competition selected, the resources panel offers a contest
page (`?contest=<id>&view=contest`). It lists the whole set rather than the
searchable part of it: one row per registry member, indexed or not, with the
letter or CodeChef code in a fixed cell, the card the search results use where
a statement exists, and a title, difficulty and judge link where one does not.
The header carries the date, location and organiser, where the statements came
from, how many of the set you have marked done, the collection's resource links
with editorials and booklets first, and a `by topic` tally that is never open by
default — topic labels are hints, so the view that hides them stays the one you
land on. Order is `member.order`, then `member.letter`, then registry position;
for the seven Kattis-sourced collections registry order is alphabetical by slug
and no letters are published, so those headers say "problem order not verified
— listed alphabetically" rather than inventing letters. That per-problem
metadata lives in the registry itself: a membership in `data/contests.json` is
either a bare id or an object carrying `letter`, `order`, `title`, `url`,
`kattis_difficulty`, `solves` or `code`, validated by `validateRegistry` and
shipped to the client as `members` alongside the flat `problems` id list every
other consumer reads. There is no timer and no virtual-contest mode.

Members arrive through `scripts/ingest_contest.py`, which reads a Kattis
problem-source page (`icpc.kattis.com` and `open.kattis.com`, where ICPC World
Finals and the Asia regionals are hosted) or an `open.kattis.com/contests/<id>`
page, stages every statement into `data/analysis/external-staging/`, and prints
a registry skeleton. CodeChef problems stage through the same adapter module.
Staging authorises nothing: a problem publishes only through
`scripts/publish_external.py`, which requires a derived solution, an independent
skeptic review pinned to the statement's hash, and canonical labels. A problem
that could not be solved stays staged and counts as "not yet indexed". Kattis
publishes a per-host difficulty score; it is stored as `kattis_difficulty`
metadata and shown on the card as "<score> · Kattis", never mapped onto a
rating, a filter or a sort. No Indian regional is hosted on Kattis. Indian regionals, online rounds and
prelims from 2010–2019 come from CodeChef's public contest API instead
(`scripts/ingest_contest.py <CODE>`), in two tiers: every statement is
published at once as a `labels-pending` record — the problem's own words and
the judge's tags, none of our labels, so it can never match a technique filter
— and reviewed labels replace that in place later through the same gate
(`scripts/publish_pending.py`, then `scripts/publish_external.py`).

A Kattis or Codeforces gym contest can go through the same first tier, one
registry collection at a time (`publish_pending.py --collection <id>`). Those
judges publish no tags, so the record is the statement alone — its opening and
the sentence that asks the question — and `annotation.model` says
`statement-only`. The 2026 Indian and Dhaka sets, the Asia Pacific Championship,
NERC and SWERC went through the full solve and review; the other regionals of
that season are first-tier records where a judge hosts the statements. National
rounds, sets published only as a PDF, and the Chinese regionals, whose
statements are not ours to copy, are links.

Find similar keeps the source in the URL, excludes the source and verified
aliases, and filters before pagination. It retains the current facets and saved
list context. Practice this idea is a separate action: it removes the source
collection and saved-list scope, requests not-done practice, and excludes other
problems from the source contest. Explicit judge, difficulty and technique
choices remain. These are recommendations, not claims of PYQ membership.
Empty results offer an explicit reset action.

CSES uses its own five estimated bands and an explicitly selected personal band.
The preference is local for visitors and account-scoped for signed-in users.
There is no conversion from Codeforces rating. Unknown difficulty never passes
a rating filter and sorts last in either direction. Cards and Sheets share the
same formatter.

CSES publishes no difficulty, so every band is an estimate and is labelled as
one. Each of the 400 tasks got two independent solution reviews from the
statement; the band is their rounded mean, and fourteen specialist checks with
a proof or a finite computation override that mean where a review was unsafe.
Confidence states how much the two reviews agreed: high means both chose the
band, medium means they were one band apart, low means a specialist check
resolved it rather than agreement. It is agreement between reviews, not human
calibration, and it maps to no rating on any other judge. No count-based
adjustment is applied; the two public CSES counters are unlabelled, so every
statistical variant contributes zero. The method, the held-out numbers and the
open questions are in `experiments/19-cses-reviewed-bands.md`; the reviews,
snapshots, published bands and the publisher's gates are under `data/cses/`,
described in `data/cses/README.md`.

Sheets tokens stay memory-only; note content stays between the browser and
Google. Acknowledgements apply only to the values and mutation generation sent.
An edit during a sync triggers a later sync, and an account change invalidates
old callbacks. Google Sheets live writes are not part of the isolated preview
check; HTTP failures, in-flight edits and account switches have local tests.

The production similarity order remains reproducible dense cosine pending an
independently judged solution-transfer experiment. Technique explanations use
canonical family-collapsed labels, with structural overlap as the dense-disabled
fallback. Scores are not probabilities and are not displayed as such.

Research inspiration: [AlgoSimBench](https://arxiv.org/abs/2507.15378) uses
algorithmically different semantic distractors and attempted solutions;
[CPRet](https://arxiv.org/abs/2505.12925) separates problem-duplicate retrieval
from code-oriented tasks. Neither establishes that a new ranker improves this
application. Our held-out evaluation and slice gates remain required.

Local release gate: use the isolated PostgreSQL preview and verify the finished
UI before any production migration, push, merge or deployment. The regular
startup script runs configured migrations and must not be used for that preview.
