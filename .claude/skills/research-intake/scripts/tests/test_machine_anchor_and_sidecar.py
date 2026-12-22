"""Frozen extraction, source-bound verification and offline discovery metadata."""
import email.message
import hashlib
import inspect
import json
from unittest import mock
from tests import TempCase, URL, SCRIPTS, anchor, cli, metadata, retain, sha
from _intake import canonical as c, html_sidecar as h, machine_anchor as m, raw_anchor_store as s


class Response:
    def __init__(self, raw, url=URL, media='text/plain'):
        self.raw, self.url = raw, url
        self.headers = email.message.Message()
        self.headers['Content-Type'] = media
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
    def read(self, size):
        return self.raw[:size]
    def geturl(self):
        return self.url


class MachineTests(TempCase):
    def test_extractor_identity_is_frozen_and_deterministic(self):
        expected = sha('\0'.join((m.EXTRACTOR_ID, inspect.getsource(m.extract_text),
                                  '\n'.join(sorted(m.SUPPORTED_MEDIA_TYPES)))))
        self.assertEqual(m.extractor_sha256(), expected)
        self.assertEqual(m.extractor_sha256(), m.extractor_sha256())
        self.assertEqual(len(expected), 64)

    def test_html_script_style_tags_entities_and_strict_utf8(self):
        raw = b'<style>hidden</style><script>hidden</script><p>A &amp; B&nbsp; &lt; C</p>'
        self.assertEqual(m.extract_text(raw, 'text/html'), 'A & B < C')
        self.assertEqual(m.extract_text(b' A\n B ', 'text/plain'), 'A B')
        with self.assertRaises(UnicodeDecodeError):
            m.extract_text(b'\xff', 'text/plain')
        with self.assertRaises(s.ArtifactUnavailable):
            m.extract_text(b'%PDF-', 'application/pdf')

    def test_exact_arxiv_version_pin_and_redirect_mismatch(self):
        url = 'https://arxiv.org/abs/2401.12345v2'
        raw = b'Long source paragraph with evidence. ' * 60
        with mock.patch.object(m.urllib.request, 'urlopen', return_value=Response(raw, 'https://arxiv.org/html/2401.12345v2')) as get:
            result = m.fetch_document(url, root=self.tmp / 'private')
        self.assertEqual(result['status'], 'ok')
        self.assertTrue(result['anchored'])
        self.assertEqual(get.call_args.args[0].full_url, 'https://arxiv.org/html/2401.12345v2')
        with mock.patch.object(m.urllib.request, 'urlopen', return_value=Response(raw, 'https://arxiv.org/html/2401.12345v3')):
            result = m.fetch_document(url, root=self.tmp / 'private')
        self.assertFalse(result['anchored'])
        self.assertIn('version-pinned', result['detail'])
        with mock.patch.object(m.urllib.request, 'urlopen') as get:
            result = m.fetch_document('https://arxiv.org/abs/2401.12345')
            get.assert_not_called()
        self.assertIn('explicit version', result['detail'])

    def test_fetch_missing_custody_and_invalid_response(self):
        with mock.patch.object(m.urllib.request, 'urlopen', return_value=Response(b'A source sentence. ' * 80)):
            result = m.fetch_document(URL)
        self.assertEqual(result['status'], 'custody_unavailable')
        self.assertTrue(result['detail'].startswith('unknown: '))
        for url in ('http://example.test/a', 'https://u:p@example.test/a'):
            with mock.patch.object(m.urllib.request, 'urlopen') as get:
                self.assertFalse(m.fetch_document(url)['anchored'])
                get.assert_not_called()
        for raw in (b'short', b'\xff' * 500):
            with mock.patch.object(m.urllib.request, 'urlopen', return_value=Response(raw)):
                self.assertFalse(m.fetch_document(URL)['anchored'])

    def test_numeric_agreement_positive_negative_and_years(self):
        for claim, quote, expected in (
            ('gain 8.0x', 'gain 8x', True), ('gain 9x', 'gain 8x', False),
            ('The method preserves order.', 'order is preserved', True),
            ('Published in 2026', 'method', True), ('gain 8x', 'nothing quantitative', False)):
            with self.subTest(claim=claim):
                self.assertEqual(m.numeric_agreement(claim, quote), expected)

    def test_verify_source_anchor_pass_mismatch_and_unavailable(self):
        root = self.tmp / 'private'
        artifact = retain(root)
        q = 'Measured throughput is 8 requests per second.'
        self.assertEqual(m.verify_source_anchor(URL, URL, q, c.quote_sha256(q), artifact, root=root), (True, 'verified'))
        for url, rev, quote, digest, extra in (
            (URL, URL, 'invented text', c.quote_sha256('invented text'), {}),
            (URL, URL, q, '0' * 64, {}), (URL + '/other', URL, q, c.quote_sha256(q), {}),
            (URL, URL + '/other', q, c.quote_sha256(q), {}),
            (URL, URL, q, c.quote_sha256(q), {'claim': 'throughput 9'})):
            ok, reason = m.verify_source_anchor(url, rev, quote, digest, artifact, root=root, **extra)
            self.assertFalse(ok)
            self.assertTrue(reason.startswith('unknown: '), reason)
        self.assertFalse(m.verify_source_anchor(URL, URL, q, c.quote_sha256(q), artifact, root=self.tmp / 'missing')[0])


class SidecarTests(TempCase):
    HTML = b'''<html><head><title>Queue Study</title>
<meta name="citation_author" content="Ada Reader"><meta name="citation_title" content="Queue Study">
<meta name="license" content="MIT"></head><body>
<nav><a href="https://github.com/acme/chrome">Home</a></nav>
<h1 id="title">Queue Study</h1><h2 id="results">Results</h2>
<p>Our code is available at <a href="https://github.com/Acme/Queue.git">official repository</a>.</p>
<p>Built on <a href="https://github.com/acme/base">dependency</a>.</p>
<section class="bibliography"><a href="https://github.com/acme/prior">Prior work</a></section>
<table class="d-block user-select-contain"><tr><td>layout</td></tr></table>
<table id="metrics"><caption>Latency in ms</caption><tr><th>Method</th><th>ms</th></tr><tr><td>Queue</td><td>8</td></tr></table>
<figure id="result-fig"><img src="plot.png" alt="Latency results"><figcaption>Latency results, 8 ms</figcaption></figure>
<math id="equation">x = 8</math><a rel="license" href="https://opensource.org/licenses/MIT">MIT license</a>
<img src="badge.svg" alt="MIT license">
<script type="application/ld+json">{"@type":"Article","author":{"name":"Ben Reader"},"url":"https://github.com/acme/json"}</script>
</body></html>'''

    def sidecar(self):
        return h.build_sidecar_from_bytes('intake-1', URL, URL, self.HTML, 'text/html')

    def test_html_links_relationships_and_normalized_identity(self):
        sidecar = self.sidecar()
        by_id = {r['normalized_id']: r for r in sidecar['links']}
        self.assertEqual(by_id['github:acme/queue']['relationship'], 'own')
        self.assertEqual(by_id['github:acme/base']['relationship'], 'dependency')
        self.assertEqual(by_id['github:acme/chrome']['relationship'], 'chrome')
        self.assertEqual(by_id['github:acme/prior']['relationship'], 'baseline')
        self.assertEqual(by_id['github:acme/json']['channel'], 'json_ld')
        for link in sidecar['links']:
            self.assertGreaterEqual(link['char_offset'], 0)
        for url, expected in (
            ('https://github.com/Acme/Queue.git#readme', ('github:acme/queue', 'github_repo')),
            ('https://github.com/acme/q/pull/12', ('github:acme/q/pull/12', 'github_pr')),
            ('https://huggingface.co/acme/model', ('hf:model:acme/model', 'hf_model')),
            ('https://arxiv.org/pdf/2401.12345v2.pdf', ('arxiv:2401.12345v2', 'arxiv'))):
            self.assertEqual(h.normalize_link_identity(url), expected)
        self.assertNotEqual(h.normalize_link_identity('https://github.com.evil.test/acme/q')[1], 'github_repo')

    def test_tables_layout_figures_headings_equations_authors_license(self):
        sidecar = self.sidecar()
        self.assertTrue(sidecar['parse_complete'])
        self.assertEqual(sidecar['raw_table_count'], 2)
        self.assertEqual(sidecar['data_table_count'], 1)
        self.assertEqual(sidecar['tables'][0]['id'], 'metrics')
        self.assertTrue(sidecar['tables'][0]['has_numeric_metrics'])
        self.assertEqual(sidecar['result_figure_count'], 1)
        self.assertEqual(sidecar['figures'][0]['id'], 'result-fig')
        self.assertIn('Results', [x['text'] for x in sidecar['headings']])
        self.assertTrue(sidecar['equations'])
        self.assertEqual(set(sidecar['article']['authors']), {'Ada Reader', 'Ben Reader'})
        self.assertTrue({'meta', 'link', 'badge'} <= {s['channel'] for s in sidecar['article']['license_signals']})

    def test_wrapper_detection_and_markdown(self):
        for url, raw, reason in (
            ('https://arxiv.org/abs/2401.12345v2', b'<p>Abstract</p>', 'arxiv_abstract'),
            ('https://arxiv.org/html/2401.12345v2', b'<p>No HTML available</p>', 'arxiv_rendering_error'),
            (URL, b'<p>Enable Javascript</p>', 'challenge_wrapper')):
            result = h.extract_html_sidecar(raw, url)
            self.assertTrue(result['is_abstract_or_error_wrapper'])
            self.assertEqual(result['wrapper_reason'], reason)
        result = h.build_sidecar_from_bytes('intake-1', URL + '/README.md', URL,
            b'# Queue\nOur code https://github.com/acme/q\nSPDX-License-Identifier: MIT', 'text/plain')
        self.assertEqual(result['source_kind'], 'markdown')
        self.assertTrue(result['links'])
        self.assertTrue(result['article']['license_signals'])

    def test_safe_ids_and_artifact_uses_retained_bytes_without_refetch(self):
        for eid in ('../escape', '/absolute', 'x/y', '', 'a..b'):
            with self.subTest(eid=eid), self.assertRaises(ValueError):
                h.build_sidecar_from_bytes(eid, URL, URL, b'text', 'text/plain')
            with self.assertRaises(ValueError):
                h.write_sidecar(self.tmp / 'meta', eid, {})
        artifact = retain(self.tmp / 'private', self.HTML, media='text/html')
        with mock.patch('urllib.request.urlopen', side_effect=AssertionError('unexpected network')):
            result = h.build_sidecar_from_artifact('intake-1', artifact, root=self.tmp / 'private')
        self.assertEqual(result['raw_sha256'], artifact['raw_sha256'])
        path = h.write_sidecar(self.tmp / 'meta', 'intake-1', result)
        self.assertEqual(json.loads(path.read_text()), result)

    def test_missing_pdf_backend_is_clean_under_no_site(self):
        with mock.patch.object(h, '_pdf_backend', return_value=None):
            result = h.build_sidecar_from_bytes('intake-1', URL + '.pdf', URL + '.pdf', b'%PDF-1.0\n', 'application/pdf')
        self.assertEqual(result['status'], 'pdf_backend_unavailable')
        self.assertFalse(result['parse_complete'])
        self.assertIsNone(result['data_table_count'])
        from tests import run_command
        import sys
        code = ('import sys; sys.path.insert(0,sys.argv[1]); from _intake import html_sidecar as h; '
                'r=h.build_sidecar_from_bytes("intake-1","https://example.test/a.pdf",'
                '"https://example.test/a.pdf",b"%PDF-1.0","application/pdf"); '
                'assert r["status"]=="pdf_backend_unavailable" and r["parse_complete"] is False')
        result = run_command([sys.executable, '-B', '-S', '-c', code, SCRIPTS], cwd=self.tmp,
                             env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'})
        self.assertEqual(result.returncode, 0, result.stderr)
