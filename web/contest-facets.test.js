// The contest menus: "India, 2026, regionals" rather than a collection id.
//
// Two halves. The logic is pure and is asserted directly; the wiring is driven
// through the real page in jsdom, because what goes wrong here is a menu that
// filters the list and not the request, or a link that restores one of them.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { JSDOM } = require("jsdom");
const { createCollections } = require("../server/collections");
const contests = require("./contest-facets");

const contest = (id, name, short, region, country, site, year, stage, problems = [`${id}-p`]) =>
  ({ id, name, short, region, country, site, year, stage, family: "icpc", problems, resources: [] });
const registry = { version: 1, aliases: {}, collections: [
  contest("icpc-asia-kanpur-2019", "ICPC Kanpur Regional 2019", "Kanpur 19", "Asia West", "India", "Kanpur", 2019, "regional"),
  contest("icpc-asia-kanpur-2026", "ICPC Kanpur Regional 2026", "Kanpur 26", "Asia West", "India", "Kanpur", 2026, "regional"),
  contest("icpc-asia-chennai-2026", "ICPC Chennai Regional 2026", "Chennai 26", "Asia West", "India", "Chennai", 2026, "regional"),
  contest("icpc-india-prelims-2026", "ICPC India Prelims 2026", "India Prelims 26", "Asia West", "India", null, 2026, "prelims"),
  contest("icpc-asia-kanpur-2014-online", "ICPC Kanpur Online Round 2014", "KAN online 14", "Asia West", "India", "Kanpur", 2014, "online-round"),
  contest("icpc-asia-dhaka-2026", "ICPC Dhaka Regional 2026", "Dhaka 26", "Asia West", "Bangladesh", "Dhaka", 2026, "regional"),
  contest("icpc-asia-chengdu-2026", "ICPC Chengdu Regional 2026", "Chengdu 26", "Asia East", "China", "Chengdu", 2026, "regional"),
  contest("icpc-world-finals-2024", "ICPC World Finals 2024", "WF 2024", "World", null, null, 2024, "world-finals"),
  contest("icpc-india-archive", "ICPC India archive", undefined, "Asia West", "India", null, null, "archive", []),
] };
// Chengdu is listed but nothing from it is indexed, which is a real state.
const problems = registry.collections.filter((c) => c.id !== "icpc-asia-chengdu-2026")
  .flatMap((c) => c.problems.map((id) => ({ id, platform: "codeforces", title: id })));
const payload = createCollections(problems, registry).payload();
const all = payload.collections;
const pick = (...pairs) => pairs.reduce((f, [facet, value]) => contests.choose(all, f, facet, value), contests.empty());
const ids = (facets) => contests.select(all, facets).map((c) => c.id);
const offered = (facets, facet) => contests.options(all, facets, facet).map((o) => `${o.label} ${o.count}`);

// ── what the menus offer ─────────────────────────────────────────────────────
assert.deepEqual(offered(contests.empty(), "region"), ["Asia East 1", "Asia West 6", "World 1"], "an archive of links is not a contest");
assert.deepEqual(offered(contests.empty(), "year"), ["2026 5", "2024 1", "2019 1", "2014 1"], "newest year first");
assert.deepEqual(offered(contests.empty(), "stage"), ["regionals 5", "online rounds 2", "World Finals 1"], "prelims and online rounds are one question");
assert.deepEqual(offered(pick(["country", "india"]), "site"), ["Chennai 1", "Kanpur 3"], "cities follow the country");
assert.deepEqual(offered(pick(["country", "india"], ["site", "kanpur"]), "country"), ["Bangladesh 1", "China 1", "India 5"],
  "but the country menu does not collapse to the one you are in");
assert.deepEqual(offered(pick(["site", "kanpur"]), "year"), ["2026 1", "2019 1", "2014 1"]);

// ── what a choice does to the others ─────────────────────────────────────────
assert.deepEqual(ids(pick(["country", "india"], ["year", "2026"], ["stage", "regional"])), ["icpc-asia-kanpur-2026", "icpc-asia-chennai-2026"]);
assert.deepEqual(ids(pick(["site", "kanpur"])), ["icpc-asia-kanpur-2026", "icpc-asia-kanpur-2019", "icpc-asia-kanpur-2014-online"], "newest first");
assert.deepEqual(pick(["country", "india"], ["site", "kanpur"], ["country", "bangladesh"]),
  { ...contests.empty(), country: "bangladesh" }, "a city that is not in the new country is dropped");
assert.deepEqual(pick(["country", "india"], ["site", "kanpur"], ["region", "asia-east"]),
  { ...contests.empty(), region: "asia-east" }, "and so is a country that is not in the new region");
assert.deepEqual(pick(["country", "india"], ["site", "kanpur"], ["region", "asia-west"]),
  { ...contests.empty(), region: "asia-west", country: "india", site: "kanpur" }, "nothing is dropped that still fits");
assert.deepEqual(contests.describe(all, pick(["region", "asia-west"], ["country", "india"], ["site", "kanpur"], ["year", "2026"])), ["Kanpur", "2026"],
  "the narrowest place says the rest");

// ── a typed contest name ─────────────────────────────────────────────────────
const asked = (q) => { const f = contests.fromQuery(all, q); return f && contests.describe(all, f).join(" · "); };
assert.equal(asked("kanpur 2026"), "Kanpur · 2026");
assert.equal(asked("ICPC Asia West regionals 2026"), "Asia West · 2026 · regionals");
assert.equal(asked("kanpur online round problems"), "Kanpur · online rounds");
assert.equal(asked("world finals"), "World Finals");
assert.equal(asked("icpc 2026"), "2026");
for (const q of ["", "2026", "regional", "icpc", "kanpur 2025", "chennai express", "graph 2026", "world", "minimum spanning tree"]) {
  assert.equal(asked(q), null, `${JSON.stringify(q)} is an ordinary search`);
}
assert.equal(asked("kanpur chennai 2026"), null, "two cities is not one contest");
assert.equal(asked("west asia 2026"), "Asia West · 2026", "a region reads either way round");
{
  const spelled = createCollections([], { version: 1, aliases: {}, collections: [
    contest("icpc-asia-danang-2026", "ICPC Da Nang Regional 2026", "Da Nang 26", "Asia Pacific", "Vietnam", "Da Nang", 2026, "regional", []),
    contest("icpc-asia-xian-2026", "ICPC Xi'an Regional 2026", "Xi'an 26", "Asia East", "China", "Xi'an", 2026, "regional", []),
  ] }).payload().collections;
  for (const [q, site] of [["danang 2026", "Da Nang"], ["da nang", "Da Nang"], ["xian regional", "Xi'an"], ["Xi'an 2026", "Xi'an"]]) {
    assert.equal(contests.describe(spelled, contests.fromQuery(spelled, q))[0], site, q);
  }
}

// ── the page ─────────────────────────────────────────────────────────────────
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate); };
async function open(search) {
  const dom = new JSDOM(fs.readFileSync(`${__dirname}/index.html`, "utf8"), { url: `http://local/${search}`, runScripts: "outside-only" });
  const w = dom.window, requests = [];
  // Reduced motion, so the status line is written rather than typed out.
  w.matchMedia = (q) => ({ matches: /reduced-motion/.test(q), addEventListener() {}, addListener() {} });
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollIntoView = () => {};
  w.fetch = async (url) => ({ ok: true, status: 200, json: async () => {
    requests.push(String(url));
    if (url === "/api/auth/me") return { user: null };
    if (url === "/api/rankers") return { available: ["bm25"], default: "bm25", difficulty: { named: [], rated: [] } };
    if (url === "/api/collections") return payload;
    if (String(url).startsWith("/api/search")) {
      const p = new URL(url, "http://local").searchParams;
      const hits = p.get("region") === "asia-east" ? [] : [{ problem: { id: "icpc-asia-kanpur-2026-p", platform: "codeforces", title: "P" }, score: 0, competitions: [] }];
      return { hits, total: hits.length };
    }
    return {};
  } });
  for (const file of ["difficulty.js", "contest-facets.js"]) w.eval(fs.readFileSync(`${__dirname}/${file}`, "utf8"));
  w.eval(fs.readFileSync(`${__dirname}/app.js`, "utf8"));
  await settle();
  const doc = w.document;
  const menu = (facet) => doc.querySelector(`select[data-facet="${facet}"]`);
  return {
    dom, w, doc, menu, requests,
    choose: async (facet, value) => { const m = menu(facet); m.value = value; m.dispatchEvent(new w.Event("change", { bubbles: true })); await settle(); },
    last: () => new URL(requests.filter((r) => r.startsWith("/api/search")).at(-1), "http://local").searchParams,
    url: () => new URLSearchParams(w.location.search),
    links: () => [...doc.querySelectorAll(".contest-list .contest-link")].map((b) => b.textContent),
  };
}

(async () => {
  {
    const page = await open("");
    assert.equal(page.doc.getElementById("contest-row").classList.contains("hidden"), false);
    assert.deepEqual([...page.menu("country").options].map((o) => o.textContent), ["any country", "Bangladesh (1)", "China (1)", "India (5)"]);
    await page.choose("country", "india");
    await page.choose("year", "2026");
    assert.equal(page.last().get("country"), "india", "the request carries the menus");
    assert.equal(page.last().get("year"), "2026");
    assert.equal(page.last().has("contest"), false);
    assert.equal(page.url().get("country"), "india", "and so does the address bar");
    assert.deepEqual(page.links(), ["Kanpur 26", "Chennai 26", "India Prelims 26"]);
    assert.match(page.doc.getElementById("filter-summary").textContent, /India · 2026/);

    // A contest in the list opens its page, and back is the list again.
    page.doc.querySelector('.contest-link[data-collection="icpc-asia-chennai-2026"]').click();
    await settle();
    assert.equal(page.url().get("view"), "contest");
    assert.equal(page.url().get("contest"), "icpc-asia-chennai-2026");
    assert.match(page.doc.querySelector(".contest-name").textContent, /Chennai Regional 2026/);
    assert.equal(page.doc.querySelector('.contest-link[aria-pressed="true"]').textContent, "Chennai 26", "the others stay one click away");
    page.doc.getElementById("contest-open").click();
    await settle();
    assert.equal(page.url().has("contest"), false);
    assert.equal(page.url().get("country"), "india");
    assert.equal(page.last().get("year"), "2026");

    // A chip the menus rule out would leave an empty list behind.
    page.w.eval('addCollection("icpc-asia-kanpur-2026")');
    await settle();
    await page.choose("country", "bangladesh");
    assert.equal(page.url().has("contest"), false, "the Kanpur chip goes when the country becomes Bangladesh");
    assert.deepEqual(page.links(), ["Dhaka 26"]);

    await page.choose("country", "china");
    await page.choose("region", "asia-east");
    assert.match(page.doc.getElementById("status").textContent, /no searchable problems yet.*open a contest above/,
      "listed but unindexed is not the same as no match");

    page.doc.getElementById("reset-filters").click();
    await settle();
    assert.equal(page.url().toString(), "");
    for (const f of contests.FACETS) assert.equal(page.menu(f).value, "", f);
    assert.equal(page.doc.getElementById("collection-resources").hidden, true);
    page.dom.window.close();
  }
  {
    // A shared link: the menus say what is filtered, and can undo it.
    const page = await open("?region=asia-west&stage=regional&year=2026");
    assert.equal(page.menu("region").value, "asia-west");
    assert.equal(page.menu("stage").value, "regional");
    assert.equal(page.last().get("region"), "asia-west");
    assert.deepEqual(page.links(), ["Kanpur 26", "Chennai 26", "Dhaka 26"]);
    // A value this registry has never heard of is shown, not silently dropped.
    const stale = await open("?country=atlantis");
    assert.equal(stale.menu("country").value, "atlantis");
    assert.equal(stale.last().get("country"), "atlantis");
    page.dom.window.close(); stale.dom.window.close();
  }
  {
    // Typing the contest's name offers the contest, and so does a link that
    // searched for it before the registry had arrived.
    const page = await open("?q=kanpur%202026");
    const hint = page.doc.getElementById("contest-hint");
    assert.equal(hint.classList.contains("hidden"), false);
    assert.match(hint.textContent, /open ICPC Kanpur Regional 2026/);
    hint.click();
    await settle();
    assert.equal(page.url().get("contest"), "icpc-asia-kanpur-2026");
    assert.equal(page.url().get("view"), "contest");
    page.w.eval('runSearch("minimum spanning tree")');
    await settle();
    assert.equal(hint.classList.contains("hidden"), true, "an ordinary search is left alone");
    page.w.eval('runSearch("kanpur 2026")');
    await settle();
    assert.equal(hint.classList.contains("hidden"), false);
    page.w.eval('runSimilar({ id: "icpc-asia-kanpur-2026-p", title: "P" })');
    await settle();
    assert.equal(hint.classList.contains("hidden"), true, "and the offer does not outlive the search");
    page.dom.window.close();
  }
  console.log("contest menus passed (options, cascade, typed names, requests, URL, contest pages, reset)");
})().catch((err) => { console.error(err); process.exitCode = 1; });
