"""Anchor gates, bounded offline fetch dispatch and disposable revision checks."""
import copy
import json
import os
from pathlib import Path
import sys
from unittest import mock
from tests import (TempCase, URL, STAMP, anchor, call, entry, put, retain, run_command, sha)
from tests.test_machine_anchor_and_sidecar import Response
from _intake import anchors as a, canonical as c, formats, html_sidecar as h
import dive_preflight as d
import fetch_sources as f


class AnchorTests(TempCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / 'private'
        self.artifact = retain(self.root)
        self.row = entry(claim_anchors=[anchor(self.artifact)])

    def verdict(self, row):
        return a.check_anchors([row], root=self.root)[0][0]['verdict']

    def test_exact_fabricated_whitespace_wrong_hash_and_unavailable(self):
        self.assertEqual(self.verdict(self.row), 'verified')
        for quote, digest, verdict in (
            ('invented quote', c.quote_sha256('invented quote'), 'quote_not_found'),
            ('Measured  throughput is 8 requests per second.', c.quote_sha256('Measured throughput is 8 requests per second.'), 'quote_not_found'),
            ('Measured throughput is 8 requests per second.', 'f' * 64, 'quote_sha_mismatch')):
            row = copy.deepcopy(self.row)
            row['claim_anchors'][0].update(quote=quote, quote_sha256=digest)
            self.assertEqual(self.verdict(row), verdict)
        row = copy.deepcopy(self.row)
        del row['claim_anchors'][0]['source_artifact']
        self.assertEqual(self.verdict(row), 'no_retained_source')
        findings, _ = a.check_anchors([self.row], root=self.tmp / 'missing')
        self.assertEqual(findings[0]['verdict'], 'source_unavailable')
        self.assertIsNone(findings[0]['anchor_mark'])

    def test_cross_entry_paste_is_refused(self):
        other = copy.deepcopy(self.row)
        other['id'] = 'intake-2'
        findings, errors = a.check_anchors([self.row, other], root=self.root)
        self.assertEqual([x['verdict'] for x in findings], ['cross_pasted', 'cross_pasted'])
        self.assertEqual(len(errors), 2)

    def test_marks_are_recomputed_and_forgeries_rejected(self):
        findings, errors = a.check_anchors([self.row], root=self.root)
        self.assertEqual(errors, [])
        mark = findings[0]['anchor_mark']
        self.row['claim_anchors'][0]['anchor_mark'] = mark
        self.assertEqual(a.check_anchor_marks([self.row], findings), [])
        self.row['claim_anchors'][0]['anchor_mark'] = dict(mark, found=False)
        self.assertErrors(a.check_anchor_marks([self.row], findings), 'recomputation')

    def test_atomic_marks_keyed_by_entry_and_claim_with_sibling_hashes(self):
        self.row['claim_anchors'].append(anchor(self.artifact, index=1))
        findings, _ = a.check_anchors([self.row], root=self.root)
        self.assertEqual([x['verdict'] for x in findings], ['verified', 'verified'])
        findings[1]['anchor_mark'] = dict(findings[1]['anchor_mark'], found=False)
        path = put(self.tmp / 'ledger.json', {'entries': [self.row]})
        with mock.patch.object(a, 'write_json_atomic', wraps=formats.write_json_atomic) as write:
            self.assertEqual(a.write_anchor_marks(path, findings), 2)
            write.assert_called_once()
        rows = json.loads(path.read_text())['entries'][0]['claim_anchors']
        self.assertEqual([x['anchor_mark']['found'] for x in rows], [True, False])
        before = path.stat().st_mtime_ns
        self.assertEqual(a.write_anchor_marks(path, findings), 0)
        self.assertEqual(path.stat().st_mtime_ns, before)
        with self.assertRaises(formats.FormatError):
            a.write_anchor_marks(path, [findings[0], dict(findings[0], anchor_mark={'found': False})])

    def test_legacy_exact_substring_and_optional_raw_hash(self):
        raw = self.tmp / 'source.txt'
        raw.write_text('The exact quote\nspans two lines.')
        manifest = self.tmp / 'anchors.json'
        row = dict(raw_file='source.txt', verdict='CONFIRMED', quote='exact quote\nspans')
        for extra in ({}, {'raw_sha256': sha(raw.read_bytes())}):
            put(manifest, dict(schema_version=1, anchors=[dict(row, **extra)]))
            self.assertEqual(a.validate_legacy_anchors_manifest(manifest, self.tmp), ([], 1))
        for patch, fragment in (({'quote': 'exact quote spans'}, 'exact quote'),
                                ({'raw_sha256': '0' * 64}, 'raw_sha256 mismatch')):
            put(manifest, dict(anchors=[dict(row, **patch)]))
            self.assertErrors(a.validate_legacy_anchors_manifest(manifest, self.tmp)[0], fragment)


class FetchTests(TempCase):
    def fetcher(self, versions=None):
        return f.Fetcher(self.tmp / 'out', self.tmp / 'private', 5, versions or {})

    def test_atom_batch_and_explicit_version_preservation(self):
        atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>https://arxiv.org/abs/2401.12345v9</id><author><name>Ada Reader</name></author></entry></feed>'
        with mock.patch.object(f.urllib.request, 'urlopen', return_value=Response(atom)) as get:
            versions, authors = f.resolve_arxiv_metadata(['2401.12345', '2401.12345'])
        self.assertEqual(versions, {'2401.12345': 9})
        self.assertEqual(authors, {'2401.12345': ['Ada Reader']})
        get.assert_called_once()
        self.assertIn('id_list=2401.12345&', get.call_args.args[0].full_url)
        fetcher = self.fetcher(versions)
        raw = b'<h1>Source</h1><p>' + b'Complete source body. ' * 500 + b'</p>'
        url = 'https://arxiv.org/abs/2401.12345v2'
        artifact = retain(self.tmp / 'private', raw, url=url, media='text/html')
        artifact['requested_url'] = artifact['effective_url'] = 'https://arxiv.org/html/2401.12345v2'
        with mock.patch.object(fetcher, 'anchored', return_value=('Full source text.', artifact)) as anchored:
            result = fetcher.fetch_arxiv({'id': 'intake-1', 'url': url}, '2401.12345')
        self.assertEqual(result['arxiv_version'], 2)
        self.assertEqual(anchored.call_args.args[0], url)

    def test_host_lookalikes_are_not_provider_identities(self):
        self.assertIsNone(f.arxiv_base('https://arxiv.org.evil.test/abs/2401.12345v2'))
        fetcher = self.fetcher()
        with mock.patch.object(fetcher, 'fetch_github') as gh, mock.patch.object(fetcher, 'anchored', return_value=(None, None)) as generic:
            result = fetcher.process({'id': 'intake-1', 'url': 'https://github.com.evil.test/acme/q'})
        gh.assert_not_called()
        generic.assert_called_once()
        self.assertEqual(result['fetch_status'], 'miss')

    def test_wrapper_falls_back_to_exact_version_pdf(self):
        fetcher = self.fetcher({'2401.12345': 2})
        url = 'https://arxiv.org/abs/2401.12345v2'
        artifact = retain(self.tmp / 'private', b'<p>Abstract</p>', url=url, media='text/html')
        with mock.patch.object(fetcher, 'anchored', return_value=('Abstract', artifact)), \
             mock.patch.object(f, '_get_response', return_value=(b'%PDF-1.0\n', 'https://arxiv.org/pdf/2401.12345v2', 'application/pdf')) as get, \
             mock.patch.object(h, '_pdf_backend', return_value=None):
            result = fetcher.fetch_arxiv({'id': 'intake-1', 'url': url}, '2401.12345')
        self.assertEqual(result['fetch_status'], 'pdf_fallback')
        self.assertEqual(result['extraction_status'], 'pdf_backend_unavailable')
        self.assertEqual(get.call_args.args[0], 'https://arxiv.org/pdf/2401.12345v2')
        self.assertTrue((self.tmp / 'out/extras/intake-1__html_wrapper.json').is_file())
        self.assertFalse(result['anchored'])
        self.assertIsNone(result['source_artifact'])

    def test_github_pr_missing_gh_and_repository_readme_license(self):
        fetcher = self.fetcher()
        url = 'https://github.com/acme/q/pull/12'
        artifact = retain(self.tmp / 'private', b'A pull request body. ' * 30, url=url)
        with mock.patch.object(fetcher, 'anchored', return_value=('Pull request', artifact)), \
             mock.patch.object(f, '_get', side_effect=OSError('offline')), \
             mock.patch.object(f.subprocess, 'run', side_effect=FileNotFoundError('missing gh')):
            result = fetcher.fetch_github({'id': 'intake-1'}, url)
        self.assertEqual(result['fetch_status'], 'ok')
        self.assertEqual(result['extras'][0]['status'], 'unavailable')
        self.assertEqual(result['extras'][0]['detail'], 'FileNotFoundError')
        def anchored(source):
            text = 'MIT License' if source.endswith('/LICENSE') else '# Queue\nA complete repository description.'
            return text, retain(self.tmp / 'private', text.encode(), url=source)
        with mock.patch.object(fetcher, 'anchored', side_effect=anchored):
            result = fetcher.fetch_github({'id': 'intake-2'}, 'https://github.com/acme/q')
        self.assertEqual(result['fetch_status'], 'ok')
        meta = json.loads(Path(result['meta_path']).read_text())
        self.assertTrue(any(x['channel'] == 'license_file' for x in meta['article']['license_signals']))

    def test_inline_safe_unique_ids_before_writes_and_job_clamping(self):
        manifest = self.tmp / 'manifest.json'
        out = self.tmp / 'fetched'
        for rows in ([{'id': '../escape', 'url': 'inline:a'}],
                     [{'id': 'intake-1', 'url': 'inline:a'}] * 2,
                     [{'id': 'intake-1', 'url': 'http://example.test/a'}]):
            put(manifest, rows)
            self.assertEqual(call(f.main, ['--manifest', str(manifest), '--out-dir', str(out)]), 2)
            self.assertFalse(out.exists())
        original = dict(entries=[dict(id='intake-1', url='inline:a', inline_text='local source')], retained='field')
        put(manifest, original)
        original_bytes = manifest.read_bytes()
        real_executor = f.concurrent.futures.ThreadPoolExecutor
        for jobs, expected in ((-3, 1), (100, 16)):
            with mock.patch.object(f, 'resolve_arxiv_metadata', return_value=({}, {})), \
                 mock.patch.object(f.concurrent.futures, 'ThreadPoolExecutor', wraps=real_executor) as executor:
                self.assertEqual(call(f.main, ['--manifest', str(manifest), '--out-dir', str(out),
                                              '--jobs', str(jobs), '--update-manifest']), 0)
            self.assertEqual(executor.call_args.kwargs['max_workers'], expected)
            resolved = json.loads(manifest.read_text())
            self.assertEqual(resolved['retained'], 'field')
            self.assertFalse(resolved['entries'][0]['anchored'])
            self.assertEqual(resolved['entries'][0]['fetch_status'], 'inline')
            self.assertEqual((self.tmp / 'manifest_input.json').read_bytes(), original_bytes)


class RevisionTests(TempCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('symbolic-ref', 'HEAD', 'refs/heads/main')
        self.base = self.new_revision('original\nsecond\n')
        self.git('update-ref', 'refs/heads/main', self.base)
        self.git('update-ref', 'refs/remotes/origin/main', self.base)

    def git(self, *args, input=None):
        env = dict(os.environ, GIT_AUTHOR_NAME='Test Reader', GIT_AUTHOR_EMAIL='reader@example.test',
                   GIT_COMMITTER_NAME='Test Reader', GIT_COMMITTER_EMAIL='reader@example.test')
        result = run_command(['git', '-C', self.repo, *args], input=input, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def new_revision(self, text, parent=None):
        blob = self.git('hash-object', '-w', '--stdin', input=text)
        tree = self.git('mktree', input='100644 blob ' + blob + '\tfile.txt\n')
        args = ['commit-tree', tree]
        if parent:
            args += ['-p', parent]
        return self.git(*args, input='Synthetic revision\n')

    def test_preflight_current_behind_diverged_and_linked_worktree(self):
        self.assertEqual(d.preflight(self.repo), (True, 'ok', self.base))
        self.assertEqual(d.preflight(self.repo, require_worktree=True)[1], 'shared_clone_not_lane_worktree')
        newer = self.new_revision('upstream\n', self.base)
        self.git('update-ref', 'refs/remotes/origin/main', newer)
        self.assertIn('head_behind_', d.preflight(self.repo)[1])
        local = self.new_revision('local\n', self.base)
        self.git('update-ref', 'refs/heads/main', local)
        self.assertFalse(d.preflight(self.repo)[0])
        self.git('update-ref', 'refs/remotes/origin/main', local)
        lane = self.tmp / 'lane'
        self.git('worktree', 'add', '-q', '--detach', str(lane), local)
        self.assertTrue(d.preflight(lane, require_worktree=True)[0])
        self.assertEqual(d.preflight(self.repo, '-unsafe')[1], 'invalid_upstream')

    def test_lane_citations_check_revision_range_quote_and_epoch(self):
        text = '"original" file.txt:L1-L2 @ ' + self.base
        self.assertEqual(a.verify_lane_citations(text, self.repo)[0]['verdict'], 'ok')
        for text, expected in (
            ('"invented" file.txt:1 @ ' + self.base, 'quote_not_at_sha'),
            ('file.txt:9 @ ' + self.base, 'line_range_absent'),
            ('missing.txt:1 @ ' + self.base, 'path_absent_at_sha'),
            ('../file.txt:1 @ ' + self.base, 'invalid_locator')):
            self.assertEqual(a.verify_lane_citations(text, self.repo)[0]['verdict'], expected)
        newer = self.new_revision('changed\n', self.base)
        self.git('update-ref', 'refs/remotes/origin/main', newer)
        self.assertEqual(a.verify_lane_citations('file.txt:1 @ ' + self.base, self.repo)[0]['verdict'], 'stale_epoch')
