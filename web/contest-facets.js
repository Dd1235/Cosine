// Choosing contests by where and when they ran.
//
// A student asks for "India, 2026, regionals", not for a collection id. This
// is all of that logic with no DOM in it: what each menu offers, what picking
// one thing does to the rest, and whether a typed query is really a contest.
(function (root) {
  const FACETS = ['region', 'country', 'site', 'year', 'stage'];
  // The registry's stages are finer than the question is. A comma-joined value
  // is what the server already reads as "either of these".
  const ROUNDS = [
    ['regional', 'regionals'],
    ['prelims,online-round', 'online rounds'],
    ['subregional', 'national rounds'],
    ['championship,finals', 'championships'],
    ['world-finals', 'World Finals'],
  ];
  // What each menu is narrowed by. A country ignores the city, so you can go
  // from Kanpur to Bangladesh without having to clear Kanpur first.
  const NARROWED_BY = {
    region: ['year', 'stage'],
    country: ['region', 'year', 'stage'],
    site: ['region', 'country', 'year', 'stage'],
    year: ['region', 'country', 'site', 'stage'],
    stage: ['region', 'country', 'site', 'year'],
  };
  const empty = () => ({ region: '', country: '', site: '', year: '', stage: '' });
  const active = (facets) => FACETS.some((f) => facets[f]);
  const slug = (contest, facet) => (contest.facets && contest.facets[facet]) || '';

  function matches(contest, facets, keys = FACETS) {
    return keys.every((f) => !facets[f] || String(facets[f]).split(',').includes(slug(contest, f)));
  }

  // The contests a selection names, newest first. Link collections ("ICPC
  // World Finals archive") are not contests, so nothing here counts them.
  function select(contests, facets, keys = FACETS) {
    return (contests || [])
      .filter((c) => c.stage !== 'archive' && matches(c, facets, keys))
      .sort((a, b) => (b.year || 0) - (a.year || 0));
  }

  // Every option leads somewhere: a value is offered only if a contest has it
  // under the other choices, and says how many do.
  function options(contests, facets, facet) {
    const pool = select(contests, facets, NARROWED_BY[facet]).filter((c) => slug(c, facet));
    if (facet === 'stage') {
      return ROUNDS
        .map(([value, label]) => ({ value, label, count: pool.filter((c) => value.split(',').includes(slug(c, 'stage'))).length }))
        .filter((o) => o.count);
    }
    const found = new Map();
    for (const c of pool) {
      const value = slug(c, facet);
      if (!found.has(value)) found.set(value, { value, label: String(c[facet]), count: 0 });
      found.get(value).count += 1;
    }
    const byName = (a, b) => a.label.localeCompare(b.label);
    return [...found.values()].sort(facet === 'year' ? (a, b) => Number(b.value) - Number(a.value) : byName);
  }

  // Picking a region or a country can strand a city chosen earlier. Drop the
  // narrowest leftovers until the selection names something again.
  function choose(contests, facets, facet, value) {
    const next = { ...facets, [facet]: value || '' };
    for (const child of ['site', 'country', 'region']) {
      if (select(contests, next).length) break;
      if (child !== facet) next[child] = '';
    }
    return next;
  }

  function label(contests, facet, value) {
    if (!value) return '';
    if (facet === 'stage') return (ROUNDS.find(([v]) => v === value) || [])[1] || value;
    const owner = (contests || []).find((c) => slug(c, facet) === value);
    return owner ? String(owner[facet]) : value;
  }
  // "Kanpur" already says India and Asia West, so only the narrowest place is
  // named: this goes in a status line, not a form.
  function describe(contests, facets) {
    const place = facets.site ? 'site' : facets.country ? 'country' : 'region';
    return [place, 'year', 'stage'].map((f) => label(contests, f, facets[f])).filter(Boolean);
  }

  // "kanpur 2026" matches no statement, because no statement says where it was
  // set. Read it as the contest it names, but only if EVERY word is part of
  // that reading: "singapore flyer" is somebody's half-remembered problem.
  const FILLER = new Set(('acm icpc contest contests problem problems question questions pyq pyqs set sets round rounds '
    + 'paper papers site of in the from for at and').split(' '));
  const ROUND_WORDS = new Map([
    ['regional', 'regional'], ['regionals', 'regional'],
    ['prelim', 'prelims,online-round'], ['prelims', 'prelims,online-round'],
    ['preliminary', 'prelims,online-round'], ['online', 'prelims,online-round'],
    ['championship', 'championship,finals'], ['championships', 'championship,finals'],
    ['world final', 'world-finals'], ['world finals', 'world-finals'], ['wf', 'world-finals'],
  ]);
  function fromQuery(contests, query) {
    const words = String(query || '').toLowerCase().match(/[a-z0-9]+/g) || [];
    if (!words.length || words.length > 10) return null;
    // Places are compared with the gaps closed, so "danang" is Da Nang and
    // "xian" is Xi'an, and a region reads either way round: "west asia".
    const places = new Map();
    for (const f of ['region', 'country', 'site']) {
      for (const c of contests || []) {
        const value = slug(c, f), parts = value.split('-');
        // "world" alone is a word, not a place; "world finals" is read below.
        if (!value || value === 'world' || c.stage === 'archive') continue;
        for (const name of [parts, ...(f === 'region' ? [[...parts].reverse()] : [])]) {
          if (!places.has(name.join(''))) places.set(name.join(''), [f, value]);
        }
      }
    }
    const facets = empty();
    let named = false;
    for (let i = 0; i < words.length;) {
      let step = 0;
      for (let n = Math.min(4, words.length - i); n > 0 && !step; n -= 1) {
        const phrase = words.slice(i, i + n).join(' ');
        if (ROUND_WORDS.has(phrase)) { facets.stage = ROUND_WORDS.get(phrase); named = named || facets.stage === 'world-finals'; step = n; }
        else if (places.has(phrase.replace(/ /g, ''))) {
          const [f, value] = places.get(phrase.replace(/ /g, ''));
          // Two cities is not one contest, and "either" is not a thing the menus can show.
          if (facets[f] && facets[f] !== value) return null;
          facets[f] = value; named = true; step = n;
        }
        else if (n === 1 && /^20\d\d$/.test(phrase)) { facets.year = phrase; step = 1; }
        else if (n === 1 && FILLER.has(phrase)) { named = named || phrase === 'icpc' || phrase === 'acm'; step = 1; }
      }
      if (!step) return null;
      i += step;
    }
    if (!named || !active(facets)) return null;
    return select(contests, facets).length ? facets : null;
  }

  root.cosineContests = { FACETS, empty, active, matches, select, options, choose, label, describe, fromQuery };
  if (typeof module !== 'undefined' && module.exports) module.exports = root.cosineContests;
})(typeof window === 'undefined' ? globalThis : window);
