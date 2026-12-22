"""Depth quality policy and grouped independent reader audit contracts."""
import copy
import json
import os
from unittest import mock
from tests import (TempCase, STAMP, applied_session, call, dispatch_fixture, make_run,
                   plan_fixture, policy_fixture, put, sha, write_plan)
from _intake import plans, quality as q, sc76 as s


def rules(findings):
    return {f.rule_id for f in findings}


class ContractTests(TempCase):
    def setUp(self):
        super().setUp()
        self.policy = policy_fixture(self.tmp / 'policy.json')
        self.manifest = [dict(id='intake-1', worker='reader-1', assigned_depth='FULL', source_category='paper')]
        self.dispatch = dispatch_fixture()

    def check(self, dispatch=None, manifest=None):
        return q.check_worker_contract(dispatch or self.dispatch, manifest or self.manifest,
                                       phase='pre', policy=self.policy, expected_worker='reader-1')

    def test_prelaunch_model_tier_effort_turns_and_assignment(self):
        self.assertEqual(self.check(), [])
        for patch, rule in (
            ({'requested_model': 'unknown-reader'}, 'MODEL_DISALLOWED'),
            ({'requested_tier': 'cheap'}, 'MODEL_DISALLOWED'),
            ({'requested_effort': 'low'}, 'EFFORT_DISALLOWED'),
            ({'provider': 'claude', 'max_turns': 69}, 'MAX_TURNS_TOO_LOW'),
            ({'provider': 'claude', 'max_turns': True}, 'MAX_TURNS_TOO_LOW'),
            ({'assigned_ids': ['intake-2']}, 'BATCH_ASSIGNMENT_MISMATCH'),
            ({'assigned_ids': ['intake-1', 'intake-1']}, 'BATCH_ASSIGNMENT_MISMATCH'),
            ({'assigned_ids': []}, 'BATCH_ASSIGNMENT_MISMATCH'),
            ({'worker_id': 'other'}, 'DISPATCH_IDENTITY_MISMATCH')):
            with self.subTest(patch=patch):
                self.assertIn(rule, rules(self.check(dict(self.dispatch, **patch))))
        manifest = self.manifest + [dict(self.manifest[0], id='intake-2')]
        self.assertIn('BATCH_ASSIGNMENT_MISMATCH', rules(self.check(manifest=manifest)))
        other = self.manifest + [dict(self.manifest[0], id='intake-2', worker='reader-2')]
        self.assertEqual(self.check(manifest=other), [])

    def test_batch_full_paper_units_light_caps_and_reread(self):
        for category, depth, expected in (
            ('paper', 'FULL', {'BATCH_OVERFULL_PAPERS', 'BATCH_OVERFULL_UNITS'}),
            ('blog', 'FULL', {'BATCH_OVERFULL_UNITS'}),
            ('blog', 'LIGHT', {'BATCH_OVERFULL_LIGHT'})):
            manifest = [dict(id='intake-' + str(i), worker='reader-1', source_category=category,
                             assigned_depth=depth) for i in range(1, 5)]
            dispatch = dict(self.dispatch, assigned_ids=[e['id'] for e in manifest])
            self.assertTrue(expected <= rules(self.check(dispatch, manifest)))
            for e in manifest:
                e['assigned_depth'], e['reread_required'] = 'LIGHT', True
            self.assertIn('BATCH_OVERFULL_UNITS', rules(self.check(dispatch, manifest)))

    def test_post_execution_failure_classes(self):
        for patch, expected in (({'exit_code': 1}, 'WORKER_NONZERO_EXIT'),
                                ({'finished_at': None}, 'WORKER_INCOMPLETE'),
                                ({'resolved_model': None}, 'PROVIDER_METADATA_MISSING'),
                                ({'stop_reason': 'max_turns'}, 'WORKER_BUDGET_EXHAUSTED')):
            findings = q.check_worker_contract(dict(self.dispatch, **patch), self.manifest, policy=self.policy)
            self.assertIn(expected, rules(findings))
            self.assertEqual(q.exit_code_for(findings), 3)

    def test_prelaunch_reads_real_manifest_and_dispatch(self):
        put(self.tmp / 'manifest.json', self.manifest)
        put(self.tmp / 'receipts/reader-1_dispatch.json', self.dispatch)
        report = q.prelaunch_check(self.tmp, 'reader-1', policy=self.policy)
        self.assertEqual(report['exit_code'], 0, report)
        put(self.tmp / 'receipts/reader-1_dispatch.json', dict(self.dispatch, assigned_ids=['intake-9']))
        self.assertEqual(q.prelaunch_check(self.tmp, 'reader-1', policy=self.policy)['exit_code'], 1)


class ReadTests(TempCase):
    def test_chunk_receipts_boundaries_chain_overlap_and_worker_identity(self):
        source = self.tmp / 'text.txt'
        source.write_text('é' + 'a' * 48000)
        receipt = self.tmp / 'reads.jsonl'
        chunks = q.read_sources_batch(source, receipt, worker_id='reader-1', entry_id='intake-1',
                                      chunk_chars=999999, all_chunks=True)
        self.assertEqual([len(c['text']) for c in chunks], [24000, 24000, 1])
        self.assertEqual(''.join(c['text'] for c in chunks), source.read_text())
        rows, errors = q.load_read_receipts(receipt)
        self.assertEqual(errors, [])
        self.assertEqual(q.receipt_coverage(rows, 'intake-1', source, worker_id='reader-1'), (1.0, []))
        self.assertEqual(q.receipt_coverage(rows + rows, 'intake-1', source, worker_id='reader-1'), (1.0, []))
        coverage, findings = q.receipt_coverage(rows, 'intake-1', source, worker_id='reader-2')
        self.assertEqual(coverage, 0)
        self.assertIn('READ_RECEIPT_FORGED', rules(findings))
        rows[0]['chunk_sha256'] = '0' * 64
        self.assertIn('READ_RECEIPT_FORGED', rules(q.receipt_coverage(rows, 'intake-1', source, worker_id='reader-1')[1]))
        receipt.write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
        self.assertErrors(q.load_read_receipts(receipt)[1], 'row_sha256')
        with self.assertRaises(q.InputError):
            q.read_sources_batch(source, receipt, worker_id='reader-1', entry_id='intake-1')

    def test_stale_source_and_invalid_worker_start_or_chunk(self):
        source = self.tmp / 'source.txt'
        source.write_text('source text')
        receipt = self.tmp / 'reads.jsonl'
        q.read_sources_batch(source, receipt, worker_id='reader-1', entry_id='intake-1')
        rows, _ = q.load_read_receipts(receipt)
        source.write_text('changed source')
        self.assertIn('READ_RECEIPT_STALE', rules(q.receipt_coverage(rows, 'intake-1', source, worker_id='reader-1')[1]))
        for patch in ({'worker_id': '../bad'}, {'entry_id': '../bad'}, {'chunk_chars': True},
                      {'start_char': -1}, {'start_char': 999}, {'chunk_chars': 0}):
            kwargs = dict(worker_id='reader-1', entry_id='intake-1')
            kwargs.update(patch)
            with self.subTest(patch=patch), self.assertRaises(q.InputError):
                q.read_sources_batch(source, self.tmp / 'new.jsonl', **kwargs)


class DepthTests(TempCase):
    def test_exact_paper_nonpaper_and_light_budgets(self):
        for n, t in ((100000, 0), (100001, 1), (500000, 1), (500001, 2), (1000000, 2), (1000001, 3)):
            meta = dict(content_bytes=n, data_table_count=6, result_figure_count=9)
            self.assertEqual(q.depth_budget(meta, category='paper'), dict(
                tier=t, claims_min=min(16, 7 + 2 * t), bytes_min=2220 + 500 * t, words_min=333 + 75 * t))
        for n, expected in ((20000, (0, 2, 800, 120)), (20001, (1, 3, 1200, 180)),
                             (100000, (1, 3, 1200, 180)), (100001, (2, 5, 1800, 270))):
            actual = q.depth_budget(dict(content_bytes=n), category='blog')
            self.assertEqual(tuple(actual[k] for k in ('tier', 'claims_min', 'bytes_min', 'words_min')), expected)
        self.assertEqual(q.depth_budget({}, category='paper', light=True),
                         dict(tier=None, claims_min=0, bytes_min=300, words_min=45))
        maximum = q.depth_budget(dict(content_bytes=2000000, data_table_count=100, result_figure_count=100), category='paper')
        self.assertEqual(maximum, dict(tier=3, claims_min=16, bytes_min=6300, words_min=945))

    def test_prose_excludes_code_quotes_tables_json_templates_and_repeats(self):
        prose = 'The queue consumes a bounded batch while preserving order.'
        excluded = '# Heading\n\n> quoted source\n\n| table | data |\n\n```python\nprint("code")\n```\n\n{"field": 8}\n'
        self.assertEqual(q.prose_stats(excluded), (0, 0))
        self.assertEqual(q.prose_stats(prose + '\n\n' + prose + '\n\n' + excluded), q.prose_stats(prose))
        seen = set()
        self.assertNotEqual(q.prose_stats(prose, seen), (0, 0))
        self.assertEqual(q.prose_stats(prose, seen), (0, 0))

    def test_full_wrapper_skip_unread_digest_and_abstract_only(self):
        meta = dict(content_bytes=600000, extracted_text_bytes=600000, data_table_count=0,
                    result_figure_count=0, parse_complete=True, source_category='paper', raw_sha256='a' * 64)
        entry = dict(id='intake-1', read_depth='FULL', key_claims=['a', 'b', 'c'],
                     claim_anchors=[dict(claim_index=0, char_offset=0, locator='abstract')])
        for patch, note, expected in (
            ({'is_abstract_or_error_wrapper': True}, '', 'FALSE_FULL_WRAPPER'),
            ({}, 'I did not read the appendix.', 'FALSE_FULL_SKIPPED'),
            ({}, '', 'FALSE_FULL_UNREAD'), ({'parse_complete': False}, '', 'PARSE_INCOMPLETE')):
            findings, _ = q.check_depth_budget(entry, dict(meta, **patch), [], note)
            self.assertIn(expected, rules(findings))
            self.assertIn('ABSTRACT_ONLY_ANCHORS', rules(findings))
        entry['read_depth'] = 'DIGEST'
        self.assertIn('READ_DEPTH_DIGEST', rules(q.check_depth_budget(entry, meta, [], '')[0]))
        entry['verification'] = 'dive-verified'
        self.assertIn('UNVERIFIED_PROMOTION', rules(q.check_depth_budget(entry, meta, [], '')[0]))


class CoverageTests(TempCase):
    def test_negative_claims_against_artifacts_license_metrics_and_inventory(self):
        meta = dict(links=[dict(url='https://github.com/acme/q', artifact_type='github_repo',
                              normalized_id='github:acme/q', relationship='own')],
                    article=dict(license_signals=[dict(channel='license_file', text='MIT', url='LICENSE')]))
        caps_path = put(self.tmp / 'stack_capabilities.yaml', dict(schema_version=1, checked_at=STAMP,
            consumer_revisions={'consumer': 'a' * 40},
            capabilities=[dict(id='vision-reader', modality='image', state='supported')]))
        from _intake.formats import load_capabilities
        caps = load_capabilities(caps_path)
        self.assertEqual(q.validate_capabilities_doc(caps), [])
        for text, expected in (('No code is available.', 'NEG_ARTIFACT_CONTRADICTION'),
                               ('No license is available.', 'NEG_LICENSE_CONTRADICTION'),
                               ('No latency measurements are reported.', 'NEG_METRIC_CONTRADICTION'),
                               ('The stack does not support image inputs.', 'NEG_CAPABILITY_CONTRADICTION')):
            findings = q.check_negative_claims(dict(id='intake-1', notes=text), '', meta, caps,
                                               source_text='Latency is 8 ms.')
            self.assertIn(expected, rules(findings), (text, [f.to_dict() for f in findings]))

    def test_forbidden_sole_declines_and_mechanism_outcomes(self):
        policy = copy.deepcopy(q.FALLBACK_POLICY)
        for reason in policy['forbidden_sole_decline_reasons']:
            entry = dict(id='intake-1', relevance='high', verdict='not_applicable', decline_reasons=[reason])
            self.assertTrue({'DISPOSITION_COVERAGE_MISSING', 'BUILD_COST_NOT_CONSTRAINT'} <=
                            rules(q.check_disposition_coverage(entry, '', policy=policy)))
        entry = dict(id='intake-1', relevance='high', verdict='not_applicable',
                     mechanism_outcomes=[dict(mechanism='queue admission', outcome='covered', target_consumer='queue',
                        evidence=dict(symbol='consume', revision='a' * 40, path='consumer.py:1'))])
        self.assertEqual(q.check_disposition_coverage(entry, ''), [])
        entry['mechanism_outcomes'][0]['evidence'] = 'already covered'
        self.assertIn('BUILD_COST_NOT_CONSTRAINT', rules(q.check_disposition_coverage(entry, '')))

    def test_expansion_closure_typed_skips_and_wave_cap(self):
        manifest = [dict(id='intake-1', url='https://example.test/a')]
        meta = {'intake-1': dict(links=[dict(url='https://github.com/acme/q', normalized_id='github:acme/q',
                                            artifact_type='github_repo', relationship='own')])}
        outputs = {'reader-1': dict(entries=[dict(id='intake-1', relevance='high')])}
        self.assertIn('EXPANSION_UNRESOLVED', rules(q.check_expansion_closure(manifest, meta, outputs, {})))
        decision = dict(from_entry='intake-1', candidate='https://github.com/acme/q', relationship='own',
                        decision='skip', discovered_wave=0, skip_reason='wave_cap_reached', predicate='Wave cap reached',
                        expected='Excluded from proof', recheck_condition='More waves authorized', evidence_locator='body')
        self.assertIn('EXPANSION_SKIP_INVALID', rules(q.check_expansion_closure(manifest, meta, outputs,
            {'current_wave': 0}, decisions=[decision])))
        self.assertIn('EXPANSION_WAVE_CAP', rules(q.check_expansion_closure(manifest, meta, outputs,
            {'current_wave': 4, 'stage2b_max_waves': 99}, decisions=[decision])))
        decision['skip_reason'] = 'baseline_or_dependency'
        self.assertEqual(q.check_expansion_closure(manifest, meta, outputs, {}, decisions=[decision]), [])
        decision.pop('predicate')
        self.assertIn('EXPANSION_DECISION_INVALID', rules(q.check_expansion_closure(manifest, meta, outputs,
            {}, decisions=[decision])))

    def test_issue_bound_waivers_valid_unwaivable_and_hash_mismatch(self):
        evidence = self.tmp / 'evidence.txt'
        evidence.write_text('Narrow scope approved.\n')
        finding = q._finding('PARTIAL_ASSIGNED_FULL', 'partial source', entry_id='intake-1', severity='WARN')
        waiver = dict(issue_id=finding.issue_id, rule_id=finding.rule_id, entry_id='intake-1', source_sha256='a' * 64,
                      scope='Narrow source section', reason_code='approved_narrow_partial',
                      evidence=[dict(path='evidence.txt', sha256=sha(evidence.read_bytes()), locator='L1',
                                     expected='Narrow scope approved.')], excluded_claim_indices=[],
                      resolution_predicate='Only that section is claimed', recheck_condition='Full source acquired')
        kwargs = dict(run_dir=self.tmp, metas={'intake-1': {'raw_sha256': 'a' * 64}}, claim_counts={'intake-1': 2})
        self.assertEqual(q.check_waivers([finding], [waiver], **kwargs), [])
        self.assertTrue(finding.waived)
        finding.waived = False
        self.assertIn('WAIVER_INVALID', rules(q.check_waivers([finding], [dict(waiver, source_sha256='b' * 64)], **kwargs)))
        wrong_evidence = copy.deepcopy(waiver)
        wrong_evidence['evidence'][0]['sha256'] = '0' * 64
        self.assertIn('WAIVER_INVALID', rules(q.check_waivers([finding], [wrong_evidence], **kwargs)))
        hard = q._finding('ANCHOR_MISSING', 'missing', entry_id='intake-1')
        self.assertIn('WAIVER_UNWAIVABLE', rules(q.check_waivers([hard],
            [dict(waiver, issue_id=hard.issue_id, rule_id=hard.rule_id)], **kwargs)))
        self.assertFalse(hard.waived)

    def test_exit_precedence_two_three_one_zero(self):
        findings = [q._finding('TEST', 'case', exit_class=c, key=str(c)) for c in (1, 3, 2)]
        for subset, expected in (([], 0), (findings[:1], 1), (findings[:2], 3), (findings, 2)):
            self.assertEqual(q.exit_code_for(subset), expected)
        for f in findings:
            f.waived = True
        self.assertEqual(q.exit_code_for(findings), 0)


class QualityRunTests(TempCase):
    def test_valid_offline_full_run_passes_without_check_crashes(self):
        fixture = make_run(self.tmp)
        report = q.run_audit(self.tmp, policy=fixture['policy'])
        self.assertEqual(report['exit_code'], 0, report['findings'])

    def test_quality_report_snapshot_receipt_and_tamper_detection(self):
        fixture = make_run(self.tmp)
        # A note-only LIGHT re-encounter independently exercises receipt archival and replay.
        fixture['manifest'][0].update(assigned_depth='LIGHT', reencounter=True)
        put(self.tmp / 'manifest.json', fixture['manifest'])
        output = self.tmp / 'stage2/reader-1.json'
        put(output, dict(entries=[], reencounter_notes=[dict(id='intake-1',
            note='Retained source identity is unchanged; the bounded light review is complete.')]))
        dispatch = json.loads((self.tmp / 'receipts/reader-1_dispatch.json').read_text())
        dispatch['output_json_sha256'] = sha(output.read_bytes())
        put(self.tmp / 'receipts/reader-1_dispatch.json', dispatch)
        try:
            report = q.require_stage2_quality(self.tmp, policy=fixture['policy'])
        except q.Stage2QualityError as exc:
            self.fail('Valid offline fixture refused: ' + str(exc.report['findings']))
        path = self.tmp / 'quality-report.json'
        self.assertEqual(json.loads(path.read_text()), report)
        snapshot = self.tmp / q.INVENTORY_SNAPSHOT_NAME
        self.assertEqual(snapshot.read_bytes(), fixture['inventory'].read_bytes())
        session = dict(stage2_quality_report=str(path), stage2_quality_sha256=sha(path.read_bytes()))
        self.assertEqual(q.verify_quality_receipt(session, policy=fixture['policy']), [])
        original = path.read_bytes()
        path.write_bytes(original + b' ')
        self.assertErrors(q.verify_quality_receipt(session, policy=fixture['policy']), 'bytes on disk')
        path.write_bytes(original)
        snapshot.write_bytes(snapshot.read_bytes() + b' ')
        self.assertErrors(q.verify_quality_receipt(session, policy=fixture['policy']), 'snapshot tampered')
        snapshot.write_bytes(fixture['inventory'].read_bytes())
        fixture['text_path'].write_text('changed source')
        self.assertErrors(q.verify_quality_receipt(session, policy=fixture['policy']), 'inputs changed')


class Sc76Tests(TempCase):
    def rows(self):
        return [dict(entry='intake-1', claim_index=0, claim='Queue preserves ordering', quote='First supporting quote.'),
                dict(entry='intake-1', claim_index=0, claim='Queue preserves ordering', quote='Second supporting quote.')]

    def prepared(self):
        groups = s.build_groups(self.rows())
        return s.prepare(groups, self.tmp / 'audit', 4)

    def results(self, rows):
        put(self.tmp / 'audit/result_0.json', rows)
        return s.merge(self.tmp / 'audit')

    def test_claim_group_union_conflicts_digest_and_stale_clearing(self):
        groups = s.build_groups(self.rows() + [dict(self.rows()[0], quote=' First  supporting quote. ')])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]['quotes']), 2)
        self.assertEqual(s.grouped_input_sha256(groups), s.grouped_input_sha256(s.build_groups(self.rows()[::-1])))
        with self.assertRaises(s.InputError):
            s.build_groups(self.rows() + [dict(self.rows()[0], claim='Contradictory claim')])
        audit = self.tmp / 'audit'
        audit.mkdir()
        for name in ('result_9.json', 'workers.json', 'summary.json', 'shard_9.json'):
            (audit / name).write_text('stale')
        manifest = s.prepare(groups, audit, 4)
        self.assertEqual(manifest['shards'], 1)
        for name in ('result_9.json', 'workers.json', 'summary.json', 'shard_9.json'):
            self.assertFalse((audit / name).exists())
        self.assertEqual(s.load_prepared(audit)[0]['grouped_input_sha256'], manifest['grouped_input_sha256'])

    def test_merge_pass_and_strict_result_set_failures(self):
        self.prepared()
        good = dict(entry='intake-1', claim_index=0, verdict='entailed', reason='Both quotes support the claim')
        code, summary = self.results([good])
        self.assertEqual(code, 0, summary)
        self.assertEqual(s.validate_sc76_summary_obj(summary), [])
        for rows, field in (([], 'missing_keys'), ([good, good], 'duplicate_keys'),
                           ([good, dict(good, entry='intake-2')], 'unexpected_keys'),
                           ([dict(good, verdict='invalid')], 'invalid_verdicts'),
                           ([dict(good, verdict='not_entailed')], 'not_entailed_items')):
            with self.subTest(field=field):
                code, summary = self.results(rows)
                self.assertGreater(code, 0)
                self.assertTrue(summary[field])
                self.assertErrors(s.validate_sc76_summary_obj(summary))

    def test_bad_worker_return_and_parsed_flags_refused(self):
        manifest = self.prepared()
        audit = self.tmp / 'audit'
        for patch in ({'rc': 4}, {'parsed': False}, {'rc': True}):
            worker = dict(shard=0, rc=0, parsed=True)
            worker.update(patch)
            put(audit / 'workers.json', dict(workers=[worker], attempt_id='attempt-1',
                grouped_input_sha256=manifest['grouped_input_sha256']))
            put(audit / 'result_0.json', dict(results=[dict(entry='intake-1', claim_index=0, verdict='entailed')],
                attempt_id='attempt-1', shard=0, grouped_input_sha256=manifest['grouped_input_sha256']))
            code, summary = s.merge(audit)
            self.assertEqual(code, 1)
            self.assertErrors(summary['validation_errors'], 'did not complete')

    def test_shared_summary_validator_and_session_binding_hooks(self):
        self.prepared()
        code, summary = self.results([dict(entry='intake-1', claim_index=0, verdict='entailed')])
        self.assertEqual(code, 0)
        path = self.tmp / 'audit/summary.json'
        session = dict(sc76_audit_summary=str(path), sc76_audit_sha256=sha(path.read_bytes()),
                       sc76_grouped_input_sha256=summary['grouped_input_sha256'])
        self.assertEqual(s.verify_sc76_session_binding(session, root=self.tmp), [])
        self.assertEqual(plans.verify_session_bindings(session, self.tmp), [])
        path.write_bytes(path.read_bytes() + b' ')
        self.assertErrors(s.verify_sc76_session_binding(session, root=self.tmp), 'exact bytes')
        self.assertErrors(plans.verify_session_bindings(session, self.tmp), 'exact bytes')
        self.assertErrors(s.verify_sc76_session_binding({'sc76_required': True}), 'requires')
