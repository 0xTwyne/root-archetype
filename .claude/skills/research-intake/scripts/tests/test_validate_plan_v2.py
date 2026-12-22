"""Read-only legacy and v2 approval, filing, mapping and applied-evidence gates."""
import copy
import json
from unittest import mock
from tests import (TempCase, applied_session, entry, plan_fixture, put, sha, write_plan)
from _intake import plans as p, quality, sc76


class PlanTests(TempCase):
    def setUp(self):
        super().setUp()
        self.session, self.filing = plan_fixture(self.tmp)
        self.entries = []
        self.terminal = 'decline: Existing bound is sufficient.'
        self.definitions = ''

    def check(self, session=None, filing=None):
        path = write_plan(self.tmp, self.filing if filing is None else filing,
                          terminal=self.terminal, definitions=self.definitions)
        return p.validate_plan_payload(self.session if session is None else session,
                                       path, self.entries, set(), self.tmp)

    def persist(self):
        path = write_plan(self.tmp, self.filing, terminal=self.terminal, definitions=self.definitions)
        session = applied_session(self.session, self.filing, path)
        for row in session['actionable_ledger']:
            row['terminal_mapping'] = self.terminal
        return path, session

    def test_legacy_v1_valid_null_task_and_invalid_versions(self):
        filing = dict(format_version=1, proposed_tasks=[dict(id='TASK-1', target_handoff='owner.md',
                      task_text='Verify queue', done_when='Evidence recorded')], entry_updates=[])
        self.assertEqual(self.check(filing=filing), [])
        for key in ('id', 'target_handoff', 'task_text', 'done_when'):
            bad = copy.deepcopy(filing)
            bad['proposed_tasks'][0][key] = None
            self.assertErrors(self.check(filing=bad), 'nonempty string')
        for version in (999, True, '2'):
            self.assertErrors(self.check(filing=dict(self.filing, format_version=version)), 'format_version')

    def test_full_v2_exact_fields_preapproval_fence_and_nonmutation(self):
        original = copy.deepcopy((self.session, self.filing))
        self.assertEqual(self.check(), [])
        self.assertEqual((self.session, self.filing), original)
        for key in p._V2_FILING_FIELDS:
            bad = copy.deepcopy(self.filing)
            del bad[key]
            self.assertErrors(self.check(filing=bad), 'requires')
        self.assertErrors(self.check(filing=dict(self.filing, unexpected=[])), 'permits only')
        self.assertErrors(self.check(filing=dict(self.filing, plan_sha256='0' * 64)), 'preapproval fence')
        path = write_plan(self.tmp, self.filing)
        before = {f: (f.read_bytes(), f.stat().st_mtime_ns) for f in self.tmp.rglob('*') if f.is_file()}
        self.assertEqual(p.validate_plan_payload(self.session, path, [], set(), self.tmp), [])
        after = {f: (f.read_bytes(), f.stat().st_mtime_ns) for f in self.tmp.rglob('*') if f.is_file()}
        self.assertEqual(after, before)

    def test_stage4_persisted_filing_exact_hash_and_no_fence_fallback(self):
        path, session = self.persist()
        self.assertEqual(p.validate_plan_payload(session, path, [], set(), self.tmp), [])
        for patch in ({'stage3_filing': None}, {'stage3_filing': dict(session['stage3_filing'], plan_sha256='0' * 64)}):
            self.assertErrors(p.validate_plan_payload(dict(session, **patch), path, [], set(), self.tmp))
        no_persisted = copy.deepcopy(session)
        del no_persisted['stage3_filing']
        self.assertErrors(p.validate_plan_payload(no_persisted, path, [], set(), self.tmp), 'requires persisted')
        path.write_bytes(path.read_bytes() + b'\n')
        self.assertErrors(p.validate_plan_payload(session, path, [], set(), self.tmp), 'exact plan bytes')

    def test_four_column_mapping_coverage_and_immutable_source_action(self):
        self.assertEqual(self.check(), [])
        path = self.tmp / 'plan.md'
        original = path.read_text()
        for old, new, fragment in (
            ('| Ledger row | Source or review |', '| Ledger row | Wrong |', 'four-column'),
            ('| R1 | intake-1#record |', '| R1 | intake-2#record |', 'immutable ledger source'),
            ('| Keep queue bounded |', '| Changed action |', 'immutable ledger action'),
            ('| R1 |', '| R2 |', 'coverage mismatch')):
            path.write_text(original.replace(old, new))
            self.assertErrors(p.validate_plan_payload(self.session, path, [], set(), self.tmp), fragment)

    def test_actionable_additions_union_and_stage4_equality(self):
        addition = dict(ledger_id='R1', source='intake-1', action='Keep queue bounded', terminal_mapping=self.terminal)
        self.session['actionable_ledger'] = []
        self.filing['actionable_additions'] = [addition]
        self.assertEqual(self.check(), [])
        path, session = self.persist()
        self.assertEqual(p.validate_plan_payload(session, path, [], set(), self.tmp), [])
        session['actionable_ledger'][0]['source'] = 'another source'
        self.assertErrors(p.validate_plan_payload(session, path, [], set(), self.tmp), 'already occur identically')
        self.session['actionable_ledger'] = [copy.deepcopy(addition)]
        self.assertErrors(self.check(), 'shadows retained')

    def test_steering_retained_immutable_declined_null_reason_and_sequence(self):
        retained = dict(seq=1, stage=2, verbatim='Check the workload bound.', disposition='context-only',
                        plan_ref=None, ts='2026-01-02T03:04:05Z')
        self.session['steering_ledger'] = [retained]
        reconciled = dict(retained, reason='The workload bound is documented in the source.')
        self.filing['steering_reconciliation'] = [reconciled]
        self.assertEqual(self.check(), [])
        for patch, fragment in (({'seq': True}, 'positive integer'), ({'stage': True}, 'stage 1/2/3'),
            ({'verbatim': 'Changed instruction'}, 'lost or reworded'), ({'ts': 'later'}, 'lost or reworded'),
            ({'disposition': 'planned', 'plan_ref': 'P9'}, 'declared P/K/M'),
            ({'disposition': 'declined', 'plan_ref': 'P1'}, 'null plan_ref'),
            ({'disposition': 'declined', 'reason': ''}, 'grounded reason')):
            bad = dict(self.filing, steering_reconciliation=[dict(reconciled, **patch)])
            self.assertErrors(self.check(filing=bad), fragment)
        self.assertErrors(self.check(filing=dict(self.filing, steering_reconciliation=[reconciled, reconciled])), 'unique and increasing')
        path, session = self.persist()
        self.assertEqual(p.validate_plan_payload(session, path, [], set(), self.tmp), [])
        session['steering_ledger'][0]['reason'] = 'Changed applied reason'
        self.assertErrors(p.validate_plan_payload(session, path, [], set(), self.tmp), 'Stage-4 steering_ledger')

    def test_independent_opportunity_scan_and_outcome_inverse_coverage(self):
        self.assertEqual(self.check(), [])
        for scan, fragment in (([], 'nonempty list'),
            ([dict(self.filing['opportunity_scan'][0], ledger_ids=['R9'])], 'unresolved'),
            ([dict(self.filing['opportunity_scan'][0], ledger_ids=[])], 'missing recommendations'),
            ([dict(self.filing['opportunity_scan'][0], basis='')], 'explicit basis'),
            ([dict(self.filing['opportunity_scan'][0], disposition='actionable', ledger_ids=[])], 'nonempty ledger_ids')):
            self.assertErrors(self.check(filing=dict(self.filing, opportunity_scan=scan)), fragment)
        self.assertErrors(self.check(filing=dict(self.filing, outcome_reviews={})), 'outcome review coverage')
        bad = copy.deepcopy(self.filing)
        bad['outcome_reviews']['R1']['review_status'] = 'unresolved'
        self.assertErrors(self.check(filing=bad), 'unresolved')

    def task_package(self):
        self.terminal = 'P1'
        self.definitions = '## Packets\n| P1 | Queue owner |\n'
        owner = 'handoffs/active/queue.md'
        path = self.tmp / owner
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# Queue owner\n')
        text = '- [ ] TASK-1 Verify the queue bound · class: validation · done when: bound recorded · gate: review · inputs: none'
        self.filing['proposed_tasks'] = [dict(owner=owner, task_text=text, done_when='bound recorded')]
        self.filing['outcome_reviews']['R1'] = dict(required_outcome='Keep queue bounded', review_status='preserved',
            review_basis='Direct workload validation', task_refs=[dict(owner=owner, task_id='TASK-1',
                task_text=text, acceptance='bound recorded')])
        review = dict(project_objective='Bound queues', implementation_ref='consumer.py:1', gap='Missing workload evidence',
                      operational_change='Record a bound', benefit_direction='bounded growth', owner=owner,
                      execution_conditions='Fixed workload', closure_basis='Evidence reviewed')
        self.filing['opportunity_reviews']['P1'] = review
        return path, text

    def test_proposed_tasks_exact_applied_text_lint_and_inverse_coverage(self):
        owner, text = self.task_package()
        self.assertEqual(self.check(), [])
        path, session = self.persist()
        self.assertErrors(p.validate_plan_payload(session, path, [], set(), self.tmp), 'exact applied owner checkbox')
        owner.write_text('# Queue owner\n\n' + text + '\n')
        self.assertEqual(p.validate_plan_payload(session, path, [], set(), self.tmp), [])
        self.assertEqual(p.intake_box_lint(owner, 'TASK-1'), [])
        owner.write_text('- [ ] TASK-1 Verify the queue\n')
        self.assertErrors(p.intake_box_lint(owner, 'TASK-1'), 'explicit class')
        self.filing['outcome_reviews']['R1']['task_refs'] = []
        self.assertErrors(self.check(), 'no outcome_review.task_ref mapping')

    def test_task_edit_requires_previous_exact_checkbox_and_acceptance(self):
        owner, text = self.task_package()
        previous = text.replace('Verify the queue bound', 'Inspect queue')
        owner.write_text(previous + '\n')
        self.assertErrors(self.check(), 'previous_task_text')
        self.filing['proposed_tasks'][0]['previous_task_text'] = previous
        self.assertEqual(self.check(), [])
        self.filing['outcome_reviews']['R1']['task_refs'][0]['acceptance'] = 'Different acceptance'
        self.assertErrors(self.check(), 'acceptance must match')

    def test_all_packet_kinds_need_opportunity_reviews_and_planned_steering(self):
        owner, text = self.task_package()
        self.definitions += '| K1 | Deferred |\n| M1 | Monitor |\n'
        self.assertErrors(self.check(), 'missing P/K/M')
        for packet in ('K1', 'M1'):
            self.filing['opportunity_reviews'][packet] = copy.deepcopy(self.filing['opportunity_reviews']['P1'])
        steering = dict(seq=1, stage=3, verbatim='Validate the bound.', disposition='planned', plan_ref='P1')
        self.session['steering_ledger'] = [steering]
        self.filing['steering_reconciliation'] = [dict(steering, reason='Mapped to immediate packet')]
        self.assertEqual(self.check(), [])
        self.filing['opportunity_reviews']['K1']['gap'] = ''
        self.assertErrors(self.check(), 'nonempty text')

    def test_packaged_stub_stage4_byte_identity_and_exact_index_row(self):
        owner_dir = self.tmp / 'handoffs/active'
        owner_dir.mkdir(parents=True)
        index = owner_dir / 'queue-index.md'
        index.write_text('# Queue index\n')
        content = '# Proposed queue owner\n\nA bounded follow-up owner.\n'
        row = '| QUEUE-1 | active | [Queue](queue.md) | Validate bound | Reader |'
        self.filing['proposed_stubs'] = [dict(path='handoffs/active/queue.md', content=content,
                                             index_file='handoffs/active/queue-index.md', index_row=row)]
        self.assertEqual(self.check(), [])
        path, session = self.persist()
        self.assertErrors(p.validate_plan_payload(session, path, [], set(), self.tmp), 'applied active handoff')
        owner = owner_dir / 'queue.md'
        owner.write_text(content)
        self.assertErrors(p.validate_plan_payload(session, path, [], set(), self.tmp), 'exact approved index_row')
        index.write_text('# Queue index\n' + row + '\n')
        self.assertEqual(p.validate_plan_payload(session, path, [], set(), self.tmp), [])
        owner.write_bytes(content.encode() + b'\n')
        self.assertErrors(p.validate_plan_payload(session, path, [], set(), self.tmp), 'approved stub')

    def test_entry_update_applied_index_parity(self):
        self.entries = [entry()]
        update = dict(id='intake-1', integration_disposition='declined', handoffs_updated=[], handoffs_created=[],
                      disposition_evidence=['The existing bound is sufficient for the workload.'])
        self.filing['entry_updates'] = [update]
        self.assertEqual(self.check(), [])
        path, session = self.persist()
        self.assertErrors(p.validate_plan_payload(session, path, self.entries, set(), self.tmp), 'applied index')
        self.entries[0].update(update)
        self.assertEqual(p.validate_plan_payload(session, path, self.entries, set(), self.tmp), [])
        bad = dict(self.filing, entry_updates=[dict(update, extra='unknown')])
        self.assertErrors(self.check(filing=bad), 'entry update requires exactly')

    def test_cleanup_requires_reconciled_completion(self):
        self.assertFalse(p.session_cleanup_eligible(None))
        self.assertFalse(p.session_cleanup_eligible(dict(stage='stage4-complete', stage4={})))
        self.assertTrue(p.session_cleanup_eligible(dict(stage='stage4-complete', stage4=dict(reconciled=True))))
        self.assertFalse(p.session_cleanup_eligible(dict(stage=4, stage4=dict(reconciled=True))))
        self.assertTrue(p.session_cleanup_eligible(dict(stage=4, stage4=dict(reconciled=True, status='complete'))))

    def test_quality_and_sc76_session_binding_hooks(self):
        config = dict(mode='full', stage2=dict(require_raw_anchors=True, second_reader_audit=True))
        self.assertErrors(p.verify_session_bindings({}, self.tmp, config=config), 'quality binding')
        session = dict(stage2_quality_report='report.json', stage2_quality_sha256='a' * 64,
                       sc76_audit_summary='summary.json', sc76_audit_sha256='b' * 64)
        with mock.patch.object(quality, 'verify_quality_receipt', return_value=['quality sentinel']) as qcheck, \
             mock.patch.object(sc76, 'verify_sc76_session_binding', return_value=['audit sentinel']) as scheck:
            errors = p.verify_session_bindings(session, self.tmp, config=config)
        self.assertEqual(errors, ['quality sentinel', 'audit sentinel'])
        self.assertIn('verify_anchors', qcheck.call_args.args[0]['stage2_required_checks'])
        self.assertEqual(scheck.call_args.kwargs['root'], self.tmp)
