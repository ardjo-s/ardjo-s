"""Agent lookup over stars.json: accent-folded FR/EN search, ranking, filters and CLI output."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


search = _load_module('search_stars', 'search-stars.py')
stars = _load_module('sync_stars', 'sync-github-stars.py')


def repo(name, category_id, category, description='', purpose=None, keywords=None, archived=False, fork=False):
    return {
        'id': name,
        'name': name,
        'url': f'https://github.com/{name}',
        'description': description,
        'purpose': purpose or '',
        'keywords': list(keywords or ()),
        'category': category,
        'category_id': category_id,
        'archived': archived,
        'fork': fork,
    }


GAMES = ('category_23', 'Games & 3D')
MEMORY = ('category_05', 'AI Memory, Context & RAG')
TOOLS = ('category_04', 'Agent Tools & Environments')
DATA = {
    'schema_version': 1,
    'account': 'ardjo-s',
    'repository_count': 5,
    'categories': [
        {'id': 'category_04', 'name': 'Agent Tools & Environments', 'slug': 'agent-tools-environments', 'count': 1},
        {'id': 'category_05', 'name': 'AI Memory, Context & RAG', 'slug': 'ai-memory-context-rag', 'count': 2},
        {'id': 'category_23', 'name': 'Games & 3D', 'slug': 'games-3d', 'count': 2},
    ],
    'repositories': [
        repo('acme/agent-notes', *MEMORY, description='Notes app with agent memory', keywords=['notes']),
        repo('acme/memory-kit', *MEMORY, description='Persistent memory layer for agents',
             purpose='Mémoire persistante pour agents IA', keywords=['mémoire', 'agents']),
        repo('blender/blender', *GAMES, description='Free and open source 3D creation suite', keywords=['3d', 'modeling']),
        repo('old/viewer', *GAMES, description='3D model viewer', archived=True),
        repo('other/blender-mcp', *TOOLS, description='MCP server for Blender', purpose='Piloter Blender depuis un agent',
             keywords=['blender', 'mcp'], fork=True),
    ],
}


def names(matches):
    return [row['name'] for row in matches]


class SearchStarsTest(unittest.TestCase):
    def run_cli(self, *argv, stars_path: Path | None = None):
        if stars_path is not None:
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    code = search.main(['--stars', str(stars_path), *argv])
                except SystemExit as exit_:
                    code = exit_.code
            return code, out.getvalue(), err.getvalue()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'stars.json'
            path.write_text(json.dumps(DATA, ensure_ascii=False), encoding='utf-8')
            return self.run_cli(*argv, stars_path=path)

    def test_normalize_folds_accents_and_case(self):
        self.assertEqual(search.normalize('Mémoire ÉLÉPHANT Çà'), 'memoire elephant ca')

    def test_french_query_matches_with_or_without_accents(self):
        for query in ('mémoire', 'memoire', 'MÉMOIRE'):
            with self.subTest(query=query):
                self.assertEqual(names(search.search_stars(DATA, query)), ['acme/memory-kit'])

    def test_english_query_ranks_keyword_and_purpose_hits_first(self):
        matches = search.search_stars(DATA, 'memory agents')
        self.assertEqual(names(matches)[:2], ['acme/memory-kit', 'acme/agent-notes'])
        self.assertGreater(matches[0]['score'], matches[1]['score'])

    def test_term_prefixes_a_token(self):
        self.assertIn('acme/memory-kit', names(search.search_stars(DATA, 'agent')))

    def test_field_weights_follow_name_keyword_purpose_description_category(self):
        rows = {
            'name': repo('owner/widget', 'c', 'Misc'),
            'keywords': repo('owner/a', 'c', 'Misc', keywords=['widget']),
            'purpose': repo('owner/b', 'c', 'Misc', purpose='widget'),
            'description': repo('owner/c', 'c', 'Misc', description='widget'),
            'category': repo('owner/d', 'c', 'Widget tools'),
        }
        scores = [search.score_repo(row, ['widget'], 'widget') for row in rows.values()]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(len(set(scores)), len(scores))
        exact = search.score_repo(rows['name'], ['owner', 'widget'], 'owner/widget')
        self.assertGreater(exact, search.score_repo(rows['name'], ['owner', 'widget'], 'owner widget'))

    def test_exact_repo_name_ranks_first(self):
        for query in ('blender', 'blender/blender'):
            with self.subTest(query=query):
                self.assertEqual(names(search.search_stars(DATA, query))[0], 'blender/blender')

    def test_matching_every_term_beats_partial_matches(self):
        # blender-mcp scores more per term on "blender" alone; only the all-terms bonus puts blender/blender first.
        matches = search.search_stars(DATA, 'blender 3d')
        self.assertEqual(names(matches)[:2], ['blender/blender', 'other/blender-mcp'])
        self.assertLess(matches[0]['score'] - search.ALL_TERMS, matches[1]['score'])

    def test_category_filter_by_slug_id_or_name(self):
        for needle in ('games-3d', 'category_23', 'games', 'GAMES & 3d'):
            with self.subTest(needle=needle):
                self.assertEqual(
                    names(search.search_stars(DATA, '', category=needle)),
                    ['blender/blender', 'old/viewer'],
                )
        self.assertEqual(names(search.search_stars(DATA, 'blender', category='memory')), [])
        with self.assertRaisesRegex(ValueError, 'unknown category'):
            search.search_stars(DATA, 'blender', category='nope')

    def test_archived_filter_and_limit(self):
        self.assertIn('old/viewer', names(search.search_stars(DATA, '3d')))
        self.assertNotIn('old/viewer', names(search.search_stars(DATA, '3d', include_archived=False)))
        self.assertEqual(len(search.search_stars(DATA, 'agent', limit=1)), 1)
        everything = search.search_stars(DATA, '', category='games', limit=0)
        self.assertEqual(len(everything), 2)

    def test_no_match_returns_empty(self):
        self.assertEqual(search.search_stars(DATA, 'kubernetes'), [])

    def test_cli_default_line_format(self):
        code, out, _ = self.run_cli('blender', '--limit', '2')
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            'blender/blender [Games & 3D] | Free and open source 3D creation suite | https://github.com/blender/blender',
            'other/blender-mcp [Agent Tools & Environments] · fork | Piloter Blender depuis un agent | https://github.com/other/blender-mcp',
        ])

    def test_cli_json_output(self):
        code, out, _ = self.run_cli('mémoire', 'agent', '--json', '--limit', '3')
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().splitlines()), 1)
        rows = json.loads(out)
        self.assertEqual(rows[0]['name'], 'acme/memory-kit')
        self.assertEqual(set(rows[0]), set(search.JSON_FIELDS))
        self.assertEqual(rows[0]['keywords'], ['mémoire', 'agents'])
        notes = next(row for row in rows if row['name'] == 'acme/agent-notes')
        self.assertEqual(notes['purpose'], '')
        self.assertIsInstance(notes['score'], int)

    def test_cli_no_archived(self):
        _, out, _ = self.run_cli('viewer', '--no-archived')
        self.assertEqual(out, '')
        _, out, _ = self.run_cli('viewer')
        self.assertIn('old/viewer [Games & 3D] · archived', out)

    def test_cli_categories(self):
        code, out, _ = self.run_cli('--categories')
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], 'agent-tools-environments | category_04 | 1 | Agent Tools & Environments')
        self.assertEqual(len(out.splitlines()), 3)

    def test_cli_empty_query(self):
        code, _, err = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn('give a query', err)
        code, out, _ = self.run_cli('--category', 'games-3d')
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 2)

    def test_cli_unknown_category_is_a_usage_error(self):
        code, _, err = self.run_cli('x', '--category', 'nope')
        self.assertEqual(code, 2)
        self.assertIn('unknown category', err)

    def test_cli_rejects_negative_limit_and_blank_category(self):
        code, _, err = self.run_cli('--category', 'games-3d', '--limit', '-1')
        self.assertEqual(code, 2)
        self.assertIn('--limit must be >= 0', err)
        with self.assertRaisesRegex(ValueError, 'limit'):
            search.search_stars(DATA, 'blender', limit=-1)
        code, _, err = self.run_cli('--category', '   ')
        self.assertEqual(code, 2)
        self.assertIn('empty', err)

    def test_cli_reports_missing_or_malformed_stars_file_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'nope.json'
            bad_json = Path(tmp) / 'bad.json'
            bad_json.write_text('{not json', encoding='utf-8')
            bad_repo = Path(tmp) / 'bad_repo.json'
            bad_repo.write_text('{"categories":[],"repositories":[{}]}', encoding='utf-8')
            bad_bool = Path(tmp) / 'bad_bool.json'
            bad_bool.write_text(
                '{"categories":[],"repositories":[{"name":"a/b","url":"https://github.com/a/b","category":"C","category_id":"c1","archived":"yes"}]}',
                encoding='utf-8',
            )
            bad_cat = Path(tmp) / 'bad_cat.json'
            bad_cat.write_text('{"categories":[{}],"repositories":[]}', encoding='utf-8')
            for path, extra in (
                (missing, ['blender']),
                (bad_json, ['blender']),
                (bad_repo, ['blender']),
                (bad_bool, ['blender']),
                (bad_cat, ['--categories']),
            ):
                code, _, err = self.run_cli(*extra, stars_path=path)
                self.assertEqual(code, 2)
                self.assertIn('cannot load', err)
                self.assertNotIn('Traceback', err)

    def test_cli_json_normalizes_missing_or_null_optional_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'minimal.json'
            path.write_text(
                json.dumps({
                    'categories': [{'id': 'c1', 'slug': 'cat', 'name': 'Cat', 'count': 1}],
                    'repositories': [{
                        'name': 'org/minimal',
                        'url': 'https://github.com/org/minimal',
                        'category': 'Cat',
                        'category_id': 'c1',
                        'purpose': None,
                        'keywords': None,
                    }],
                }),
                encoding='utf-8',
            )
            code, out, _ = self.run_cli('minimal', '--json', stars_path=path)
            self.assertEqual(code, 0)
            row = json.loads(out)[0]
            self.assertEqual(row['description'], '')
            self.assertEqual(row['purpose'], '')
            self.assertEqual(row['keywords'], [])
            self.assertIs(row['archived'], False)
            self.assertIs(row['fork'], False)

    def test_cli_accepts_intermixed_options_and_rejects_un_tokenizable_dump(self):
        code, out, _ = self.run_cli('blender', '--json', '3d', '--limit', '2')
        self.assertEqual(code, 0)
        self.assertEqual([r['name'] for r in json.loads(out)], ['blender/blender', 'other/blender-mcp'])
        code, out, _ = self.run_cli('--category', 'games-3d', '!!!')
        self.assertEqual(code, 0)
        self.assertEqual(out, '')
        self.assertEqual(search.search_stars(DATA, '---'), [])

    def test_producer_consumer_contract_with_committed_and_rendered_stars_json(self):
        committed = search.load_stars(search.DEFAULT_STARS)
        self.assertGreater(len(committed['repositories']), 0)
        self.assertTrue(search.search_stars(committed, 'blender', limit=3))
        catalog = json.loads((ROOT / 'docs/stars/catalog.json').read_text(encoding='utf-8'))
        known = catalog['repositories'][0]
        unsorted = {
            'id': 'NEW_UNSORTED',
            'name': 'owner/fresh-unsorted',
            'url': 'https://github.com/owner/fresh-unsorted',
            'description': 'Fresh unsorted repo for contract test',
            'archived': False,
            'fork': False,
        }
        groups = stars.group_stars([known, unsorted], catalog)
        rendered = stars.render_stars_json(catalog, groups)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'stars.json'
            path.write_text(rendered, encoding='utf-8')
            loaded = search.load_stars(path)
            hits = search.search_stars(loaded, 'fresh unsorted', limit=5)
            self.assertEqual([r['name'] for r in hits], ['owner/fresh-unsorted'])
            self.assertEqual(hits[0]['purpose'], '')
            self.assertEqual(hits[0]['keywords'], [])

    def test_cpp_csharp_and_c_stay_distinct_without_prefix_noise(self):
        lang_data = {
            **DATA,
            'repositories': [
                repo('org/cpp-engine', *GAMES, description='Fast C++ graphics engine'),
                repo('org/csharp-app', *GAMES, description='Native C# desktop harness'),
                repo('org/c-lib', *GAMES, description='Minimal C library'),
                repo('org/claude-code', *TOOLS, description='Coding agent for codebases'),
            ],
        }
        self.assertEqual(names(search.search_stars(lang_data, 'C++')), ['org/cpp-engine'])
        self.assertEqual(names(search.search_stars(lang_data, 'C#')), ['org/csharp-app'])
        self.assertEqual(names(search.search_stars(lang_data, 'C')), ['org/c-lib'])

    def test_french_ligature_oe_matches_plain_oe(self):
        ligature_data = {
            **DATA,
            'repositories': [
                repo('pbakaus/radiant', *GAMES, purpose="Mettre en œuvre des animations web"),
            ],
        }
        self.assertEqual(names(search.search_stars(ligature_data, 'oeuvre')), ['pbakaus/radiant'])
        self.assertEqual(names(search.search_stars(ligature_data, 'œuvre')), ['pbakaus/radiant'])


if __name__ == '__main__':
    unittest.main()
