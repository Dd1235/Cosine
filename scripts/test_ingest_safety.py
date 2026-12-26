"""Offline regressions for shared cache safety and read-only discovery."""
import json
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cache_io
import ingest_contest as ingest
from annotate_problem_urls import (
    UrlItem,
    canonical_problem_id,
    codeforces_problem_key,
    predicted_output_path,
)


def merge_worker(path, key):
    cache_io.merge_json_map(Path(path), {key: {'statement': key}})


class IngestionSafetyTests(unittest.TestCase):
    def test_parallel_merges_keep_every_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.json'
            path.write_text('{"original": {"statement": "original"}}')
            workers = [multiprocessing.Process(target=merge_worker, args=(str(path), str(i))) for i in range(6)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(10)
                self.assertEqual(worker.exitcode, 0)
            self.assertEqual(set(json.loads(path.read_text())), {'original', *map(str, range(6))})

    def test_bad_cache_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.json'
            path.write_text('{broken')
            with self.assertRaises(json.JSONDecodeError):
                cache_io.merge_json_map(path, {'new': {}})
            self.assertEqual(path.read_text(), '{broken')

    def test_expired_index_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'index.json'
            path.write_text('{"fetched_at":"2000-01-01T00:00:00+00:00","keys":{}}')
            before = path.read_bytes()
            with patch.object(ingest, 'HF_INDEX', path), patch.object(ingest, 'request_json', return_value={'num_rows_total': 0}):
                self.assertEqual(ingest.hf_lookup({'codeforces-1-a'}, write=False), {})
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    def test_staging_dry_run_reads_cached_gym_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / 'statements.json'
            key = 'codeforces-106179-a'
            entry = {'id': key, 'statement': 'a' * 100, 'title': 'A', 'url': 'https://codeforces.com/gym/106179/problem/A'}
            cache.write_text(json.dumps({key: entry}))
            with patch.object(ingest, 'CF_STATEMENTS', cache), patch.object(ingest, 'CORPUS', root / 'corpus'), patch.object(ingest, 'hf_lookup', return_value={}) as lookup, patch.object(ingest, 'merge_statements') as merge, patch.object(ingest, 'append_seed_block') as append:
                result = ingest.stage_codeforces([{'index': 'A'}], 106179, 'Gym', dry_run=True)
                self.assertEqual(result['staged'], 1)
                lookup.assert_called_once_with(set(), write=False)
                merge.assert_not_called()
                append.assert_not_called()
            self.assertEqual(len(list(root.iterdir())), 1)

    def test_gym_identity_and_links(self):
        self.assertEqual(ingest.parse_contest_url('https://codeforces.com/gym/106179'), ('codeforces', 106179))
        self.assertEqual(codeforces_problem_key('https://codeforces.com/gym/106179/problem/A'), (106179, 'A'))
        self.assertEqual(codeforces_problem_key('https://codeforces.com/contest/2259/problem/B'), (2259, 'B'))
        _, entry = ingest.row_to_entry({'contest_id': 106179, 'index': 'A', 'description': 'x' * 100})
        self.assertEqual(entry['url'], 'https://codeforces.com/gym/106179/problem/A')

    def test_codechef_letters_are_not_part_of_the_title(self):
        rows = lambda *names: ingest.codechef_contest_rows(
            {'problems': {f'P{i}': {'code': f'P{i}', 'name': n} for i, n in enumerate(names)}})
        lettered = rows('A - Array Balancing', 'B - Bicycle Coloring')
        self.assertEqual([(r['letter'], r['name']) for r in lettered],
                         [('A', 'Array Balancing'), ('B', 'Bicycle Coloring')])
        plain = rows('B - Tree', 'Two Sum')
        self.assertEqual([(r.get('letter'), r['name']) for r in plain], [(None, 'B - Tree'), (None, 'Two Sum')])

    def test_codechef_math_survives_the_html_parser(self):
        from annotate_problem_urls import html_to_text
        from external_judges import codechef_markup
        text = lambda raw: html_to_text(codechef_markup(raw))
        self.assertIn('$$ p_1<p_2<\\ldots<p_k>p_{k+1} $$', text('if $$\np_1<p_2<\\ldots<p_k>p_{k+1}\n$$ holds'))
        self.assertIn('$s \\neq t$ and $i \\notin S$', text('$s \\neq t$ and $i \\notin S$'))
        self.assertEqual(text('one\\nother line'), 'one other line')
        self.assertEqual(text('<b>bold</b> $a<b$'), 'bold $a<b$')

    def test_kattis_figures_are_not_part_of_the_statement(self):
        from external_judges import kattis_body
        page = ('<div class="problembody"><div style="width:35%" class="illustration"><img class="illustration">'
                '<div class="description">Someone, CC BY-SA 4.0</div></div><p>There are trees.</p>'
                '<div class="sample">kept</div></div><div>footer</div>')
        self.assertEqual(kattis_body(page), '<p>There are trees.</p><div class="sample">kept</div>')
        with self.assertRaises(ValueError):
            kattis_body('<div class="problembody"><p>cut off')

    def test_pending_lead_keeps_the_question(self):
        from publish_pending import extractive_lead, plain
        story = 'A very long tale about the harvest. ' * 12
        gym = ('time limit per test\n\n1 second\n\ninput\n\nstandard input\n\noutput\n\nstandard output\n\n'
               f'Hazel has $$$n$$$ trees. {story}Find the largest $$$k \\le n$$$ that works. If there is none, report it.'
               '\n\nInput\n\nThe first line contains the minimum of nothing.')
        self.assertEqual(extractive_lead(gym, 100),
                         'Hazel has n trees. A very long tale about the harvest. … Find the largest k <= n that works.')
        # Kattis: one line, and nothing to cut when it already fits.
        self.assertEqual(extractive_lead('Given $a$ and $b$ , print the largest number made of the digits of $a+b$ . '
                                         'Input The only line has $a$ .'),
                         'Given a and b, print the largest number made of the digits of a+b.')
        self.assertEqual(plain('an $n\\times m$ grid, $x \\neq y$, base- $10$ , $0$ s'), 'an n x m grid, x != y, base-10, 0s')

    def test_pending_records_from_a_registry_collection(self):
        import publish_pending
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for part in ('cache', 'analysis/external-staging', 'problemset_llm'):
                (root / 'data' / part).mkdir(parents=True)
            text = 'Count the ways to plant the trees in a row so that no two neighbors are equal. ' * 3
            (root / 'data/contests.json').write_text(json.dumps({'collections': [{
                'id': 'icpc-x-2026', 'name': 'ICPC X Regional 2026',
                'problems': [{'id': 'codeforces-1-a', 'title': 'Two Trees'}, 'kattis-trees', 'icpc-x-2026-c']}]}))
            (root / 'data/cache/codeforces_statements.json').write_text(json.dumps({
                'codeforces-1-a': {'statement': text, 'title': 'codeforces-1-a', 'url': 'https://codeforces.com/gym/1/problem/A'}}))
            (root / 'data/analysis/external-staging/kattis-trees.json').write_text(json.dumps({
                'id': 'kattis-trees', 'platform': 'kattis', 'title': 'Trees', 'slug': 'trees', 'source_text': text,
                'source_url': 'https://open.kattis.com/problems/trees', 'kattis_difficulty': {'score': 2.1}}))
            stats = publish_pending.run(True, None, root, collection='icpc-x-2026')
            self.assertEqual(stats, {'written': 2, 'exists': 0, 'skipped': 0})
            read = lambda *parts: json.loads(root.joinpath('data/problemset_llm', *parts).read_text())
            gym, kattis = read('codeforces', 'codeforces-1-a.json'), read('kattis', 'kattis-trees.json')
            self.assertEqual((gym['title'], gym['slug'], gym['source_topic']),
                             ('Two Trees', '1-a-two-trees', 'ICPC / X Regional 2026'))
            for record in (gym, kattis):
                self.assertEqual((record['review_status'], record['patterns'], record['tags'], record['annotation']['model']),
                                 ('labels-pending', [], [], 'statement-only'))
            self.assertEqual(kattis['kattis_difficulty'], {'score': 2.1})
            # A second run leaves both alone.
            self.assertEqual(publish_pending.run(True, None, root, collection='icpc-x-2026')['written'], 0)

    def test_registry_skeletons_say_where_and_when(self):
        rows = [{'code': 'IC26AM', 'letter': 'A', 'name': 'Adjacent', 'position': 1}]
        facets = lambda e: tuple(e[k] for k in ('id', 'stage', 'region', 'country', 'site', 'year'))
        entry = lambda name: facets(ingest.codechef_registry_entry({'code': 'X'}, rows, name))
        self.assertEqual(entry('ICPC Kanpur 2025 Onsite - Replay Round'),
                         ('icpc-asia-kanpur-2025', 'regional', 'Asia West', 'India', 'Kanpur', 2025))
        self.assertEqual(entry('ICPC 2026 Preliminary Online - Post-Contest'),
                         ('icpc-india-prelims-2026', 'prelims', 'Asia West', 'India', None, 2026))
        member = ingest.codechef_registry_entry({'code': 'X'}, rows, 'ICPC Kanpur 2025')['problems'][0]
        self.assertEqual((member['letter'], member['title'], 'order' in member), ('A', 'Adjacent', False))
        kattis = lambda name: facets(ingest.kattis_registry_entry({}, 'https://open.kattis.com/x', name, []))
        self.assertEqual(kattis('ICPC World Finals 2025')[1:], ('world-finals', 'World', None, None, 2025))
        # A source page does not say where; a person has to.
        self.assertEqual(kattis('2026 ICPC Pacific Northwest Regional')[1:], ('regional', None, None, None, 2026))

    def test_contest_alias_uses_state_owning_record(self):
        self.assertEqual(canonical_problem_id('codeforces-2256-c'), 'codeforces-2255-a')
        with tempfile.TemporaryDirectory() as directory:
            predicted = predicted_output_path(
                Path(directory),
                UrlItem('https://codeforces.com/contest/2256/problem/C', 'Codeforces / Contest 2256'),
            )
            self.assertEqual(predicted, Path(directory) / 'codeforces' / 'codeforces-2255-a.json')


if __name__ == '__main__':
    unittest.main()
