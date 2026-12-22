"""Strict structured formats, source identity, config and calendar contracts."""
import copy
import json
from tests import TempCase, entry, put
from _intake import canonical as c, formats as f
import validate_intake as v


class FormatTests(TempCase):
    def test_strict_json_rejects_duplicate_and_nonfinite(self):
        for text in ('{"a":1,"a":2}', '{"x":{"a":1,"a":2}}', '[NaN]', '[Infinity]',
                     '[-Infinity]', '[1e9999]', '{"a":'):
            with self.subTest(text=text), self.assertRaises(f.FormatError):
                f.load_json_strict(text, is_path=False)
        self.assertEqual(f.load_json_strict('{"a":[1,true,null]}', is_path=False), {"a": [1, True, None]})

    def test_flat_yaml_fail_closed(self):
        for text in ('- id: intake-1\n  id: intake-2\n', 'this is not YAML: [',
                     '- id: intake-1\n  - title: spurious\n',
                     'entries:\n  - id: intake-1\n    nested:\n      - id: intake-2\n',
                     'a: 1\na: 2\n', '- id: intake-1\n   title: odd\n'):
            with self.subTest(text=text), self.assertRaises(f.FormatError):
                f.load_index_entries(self._file(text))

    def _file(self, text):
        path = self.tmp / 'index.yaml'
        path.write_text(text)
        return path

    def test_index_json_and_flat_yaml(self):
        expected = [entry(date='2024-02-29')]
        for data in (expected, dict(schema_version=1, entries=expected)):
            rows, info = f.load_index_entries(put(self.tmp / 'index.json', data))
            self.assertEqual(rows, expected)
            self.assertEqual(info['format'], 'json')
        rows, info = f.load_index_entries(self._file(
            '- id: intake-1\n  title: Synthetic source\n  source: https://example.test/article\n  date: "2024-02-29"\n'))
        self.assertEqual(rows, expected)
        self.assertTrue(info['raw_date_quoted'][0])
        for version in (True, 2, 999, '1'):
            with self.subTest(version=version), self.assertRaises(f.FormatError):
                f.load_index_entries(put(self.tmp / 'index.json', dict(schema_version=version, entries=[])))

    def test_taxonomy_named_list_and_map(self):
        for data in ({'categories': [{'name': 'systems'}, {'name': 'methods'}]},
                     {'categories': {'systems': {}, 'methods': {}}}):
            self.assertEqual(f.load_taxonomy_categories(put(self.tmp / 'taxonomy.yaml', data)), {'systems', 'methods'})
        self.assertEqual(f.load_taxonomy_categories(self._file('categories:\n  systems:\n    description: Queue work\n')), {'systems'})
        for data in ({'categories': [{'name': 'x'}, {'name': 'x'}]}, {'categories': ['x']}):
            with self.assertRaises(f.FormatError):
                f.load_taxonomy_categories(put(self.tmp / 'taxonomy.json', data))

    def test_atomic_json_idempotent(self):
        path = self.tmp / 'object.json'
        self.assertTrue(f.write_json_atomic(path, {'x': 1}))
        before = path.stat().st_mtime_ns
        self.assertFalse(f.write_json_atomic(path, {'x': 1}))
        self.assertEqual(path.stat().st_mtime_ns, before)
        with self.assertRaises(f.FormatError):
            f.write_json_atomic(path, {'x': float('nan')})


class IndexTests(TempCase):
    def test_config_minimal_and_strict_values(self):
        cfg = dict(schema_version=1, mode='full', stage1=dict(external_content_quarantine=True),
                   stage2=dict(selection_policy='operator-select', max_waves=4), index=dict(index_scope='wiki'))
        self.assertEqual(v.validate_config(cfg), [])
        for section, key, values in ((None, 'schema_version', [True, 2, '1']),
            ('stage1', 'external_content_quarantine', [False, 1, None]),
            ('stage2', 'max_waves', [-1, 5, True, 1.0]),
            ('stage2', 'selection_policy', ['random', True]),
            ('index', 'index_scope', ['global']), (None, 'mode', ['unknown'])):
            for value in values:
                bad = copy.deepcopy(cfg)
                (bad if section is None else bad[section])[key] = value
                with self.subTest(section=section, key=key, value=value):
                    self.assertErrors(v.validate_config(bad), key)
        for wave in range(5):
            cfg['stage2']['max_waves'] = wave
            self.assertEqual(v.validate_config(cfg), [])

    def test_locatability_disjunction_and_arxiv_anti_laundering(self):
        for locator in ({'source': 'https://example.test/a'}, {'arxiv_id': '2401.12345v2'},
                        {'locator_note': 'Private supplied attachment, page 2'}):
            self.assertEqual(v.validate_index([dict(id='intake-1', title='Source', **locator)], set()), [])
        self.assertErrors(v.validate_index([{'id': 'intake-1', 'title': 'Source'}], set()), 'locatability')
        row = entry()
        row['source'] = 'https://arxiv.org/abs/2401.12345v2'
        self.assertErrors(v.validate_index([row], set()), 'anti-laundering')
        row['arxiv_id'] = '2401.12345'
        self.assertEqual(v.validate_index([row], set()), [])
        row['arxiv_id'] = '2401.99999'
        self.assertErrors(v.validate_index([row], set()), 'disagrees')

    def test_normalized_dedup_case_preserving_path_and_shared_rationale(self):
        rows = [entry(), dict(id='intake-2', title='Other', source='http://WWW.EXAMPLE.TEST/article/')]
        self.assertErrors(v.validate_index(rows, set()), 'duplicate source locator')
        for row in rows:
            row['shared_locator_rationale'] = 'Separate analyses of one source.'
        self.assertEqual(v.validate_index(rows, set()), [])
        rows[1]['source'] = 'https://example.test/Article'
        self.assertEqual(v.validate_index(rows, set()), [])
        self.assertNotEqual(c.normalize_url('https://example.test/A'), c.normalize_url('https://example.test/a'))

    def test_arxiv_base_identity_unifies_versions_and_hosts(self):
        rows = [dict(id='intake-1', title='First', source='https://arxiv.org/abs/2401.12345v1', arxiv_id='2401.12345v1'),
                dict(id='intake-2', title='Second', source='https://export.arxiv.org/pdf/2401.12345v2.pdf', arxiv_id='2401.12345v2')]
        self.assertErrors(v.validate_index(rows, set()), 'duplicate source locator')
        for url in ('https://arxiv.org.evil.test/abs/2401.12345v1', 'https://user@arxiv.org/abs/2401.12345v1'):
            self.assertIsNone(c.parse_arxiv_url(url))

    def test_iso_calendar_dates_and_quoted_legacy_dates(self):
        for value in ('2024-02-29', '2000-02-29', '2026-12-31'):
            self.assertTrue(c.is_valid_iso_date(value))
        for value in ('2023-02-29', '1900-02-29', '2026-13-01', '2026-01-00', '2026-1-01', True, None):
            with self.subTest(value=value):
                self.assertFalse(c.is_valid_iso_date(value))
                self.assertErrors(v.validate_index([entry(date=value)], set()), 'calendar date')
        path = self.tmp / 'index.yaml'
        path.write_text('- id: intake-1\n  title: Source\n  source: https://example.test/a\n  date: 2024-02-29\n')
        self.assertErrors(v.validate_index_files([path], set())[0], 'quoted')
