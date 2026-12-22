"""Deterministic derived artifacts, stable identities and detached offline CLI integration."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from unittest import mock
from tests import (TempCase, ROOT, SCRIPTS, SKILL, URL, applied_session, cli, entry, make_run,
                   plan_fixture, put, run_command, sha, write_plan)
from _intake import digests as d, formats, ids
import at_risk_list as risk


def dive(eid='intake-1', **patch):
    row = dict(id=eid, title='Synthetic source', url=URL, ingested_date='2026-01-02',
               verification='dive-verified', read_depth='FULL', key_claims=['Order is preserved.'],
               claim_anchors=[dict(claim_index=0, quote='x' * 400, locator='body')], categories=['systems'])
    row.update(patch)
    return row


class DigestTests(TempCase):
    def test_grouping_bare_ids_quote_cap_and_wiki_frontmatter(self):
        rows = [dive('intake-1', discovered_via='user'), dive('intake-2', discovered_via='expansion'),
                dive('intake-3', discovered_via='input'), dive('intake-4', ingested_date='2026-01-03')]
        self.assertEqual([[e['id'] for e in g] for g in d.group_runs(rows)],
                         [['intake-1', 'intake-2'], ['intake-3'], ['intake-4']])
        self.assertEqual(d._safe('intake-12 and intake-13#record'), 'intake-12#record and intake-13#record')
        docs = d.build(rows)
        self.assertEqual(len(docs), 3)
        for text in docs.values():
            self.assertTrue(text.startswith('---\n'))
            frontmatter = text.split('---\n', 2)[1]
            fields = formats._flat_yaml(frontmatter)
            self.assertTrue({'title', 'category', 'scope', 'tags', 'created', 'updated', 'sources', 'confidence'} <= set(fields))
            self.assertEqual(fields['category'], 'research')
            self.assertFalse(re.search(r'\bintake-\d+(?![\d#])', text))
            for quote in re.findall(r'anchor .*?: "(.*?)"', text):
                self.assertLessEqual(len(quote), 300)
                self.assertTrue(quote.endswith('...'))

    def test_check_without_mkdir_idempotent_mtimes_and_orphan_detection(self):
        index = put(self.tmp / 'index.json', [dive()])
        out = self.tmp / 'digests'
        self.assertEqual(self.invoke(index, out, '--check'), 1)
        self.assertFalse(out.exists())
        self.assertEqual(self.invoke(index, out), 0)
        path = next(out.glob('*.md'))
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        self.assertEqual(self.invoke(index, out), 0)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        self.assertEqual(self.invoke(index, out, '--check'), 0)
        orphan = out / 'orphan.md'
        orphan.write_text(d.GENERATED_MARKER + '\n')
        self.assertEqual(self.invoke(index, out, '--check'), 1)
        self.assertTrue(orphan.exists())
        self.assertEqual(self.invoke(index, out, '--prune'), 0)
        self.assertFalse(orphan.exists())

    def invoke(self, index, out, *args):
        from tests import call
        return call(d.main, ['--index', str(index), '--out', str(out), *args])

    def test_ledger_preserves_identity_and_build_is_nonmutating(self):
        original = [dive()]
        before = copy.deepcopy(original)
        d.build(original, ledger={'entries': [dict(id='intake-1', notes='Additional review')]})
        self.assertEqual(original, before)
        with self.assertRaises(ValueError):
            d.merge_ledger(original, [dict(id='intake-1', url=URL + '/different')])


class IdentityTests(TempCase):
    def test_live_merged_unknown_cycles_and_duplicate_detection(self):
        rows = [dict(id='intake-2', title='Surviving source', merged_ids=['intake-1'])]
        live, absorbed = ids.build_maps(rows)
        for wanted, expected in (('intake-02', ('LIVE', 'intake-2')),
                                  ('intake-1', ('MERGED', 'intake-2')), ('intake-9', ('UNKNOWN', None))):
            self.assertEqual(ids.resolve_id(wanted, live, absorbed), expected)
        for rows in ([dict(id='intake-1'), dict(id='intake-01')],
                     [dict(id='intake-1', merged_ids=['intake-2']), dict(id='intake-2', merged_ids=['intake-1'])],
                     [dict(id='intake-1', merged_ids=['intake-3']), dict(id='intake-2', merged_ids=['intake-03'])]):
            with self.assertRaises(ValueError):
                ids.build_maps(rows)
        with self.assertRaisesRegex(ValueError, 'cycle'):
            ids.resolve_id('intake-1', {}, {'intake-1': 'intake-2', 'intake-2': 'intake-1'})

    def test_map_write_check_and_cli_exit_codes(self):
        index = put(self.tmp / 'index.json', [dict(id='intake-2', title='Survivor', merged_ids=['intake-1'])])
        mapping = self.tmp / 'map.md'
        for args, expected in ((['--check-map'], 1), (['--write-map'], 0), (['--check-map'], 0),
                               (['intake-2'], 0), (['intake-1'], 0), (['intake-9'], 1)):
            result = cli('resolve_intake_id.py', '--index', index, '--map', mapping, *args, cwd=self.tmp)
            self.assertEqual(result.returncode, expected, result.stderr)
        before = mapping.read_bytes()
        self.assertEqual(cli('resolve_intake_id.py', '--index', index, '--map', mapping, '--write-map').returncode, 0)
        self.assertEqual(mapping.read_bytes(), before)
        mapping.write_bytes(before + b'changed')
        self.assertEqual(cli('resolve_intake_id.py', '--index', index, '--map', mapping, '--check-map').returncode, 1)


class RiskTests(TempCase):
    def test_import_safe_categories_sorted_tsv_and_fail_on_risk(self):
        spec = importlib.util.spec_from_file_location('risk_import_probe', SCRIPTS / 'at_risk_list.py')
        module = importlib.util.module_from_spec(spec)
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), mock.patch.object(sys, 'argv', ['ignored', '--invalid']):
            spec.loader.exec_module(module)
        self.assertEqual(stream.getvalue(), '')
        rows = [dive('intake-10', claim_anchors=[], read_depth='FULL'),
                dive('intake-2', notes='webfetch summary'), dive('intake-3', read_depth='DIGEST')]
        self.assertEqual([(r[0], r[-1]) for r in module.risk_rows(rows)],
                         [('intake-2', 'B'), ('intake-3', 'C'), ('intake-10', 'A')])
        index = put(self.tmp / 'index.json', rows)
        result = cli('at_risk_list.py', '--index', index, '--fail-on-risk')
        self.assertEqual(result.returncode, 1)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], 'id\tingested\tverification\tverdict\tflags')
        self.assertEqual([x.split('\t')[0] for x in lines[1:]], ['intake-2', 'intake-3', 'intake-10'])
        self.assertEqual(cli('at_risk_list.py', '--index', index).returncode, 0)


class StandaloneTests(TempCase):
    def test_root_validator_wrapper_matches_skill_behavior(self):
        config = put(self.tmp / 'config.json', dict(schema_version=1, mode='quick',
                     stage1=dict(external_content_quarantine=True),
                     stage2=dict(selection_policy='operator-select', max_waves=0), index=dict(index_scope='wiki')))
        taxonomy = put(self.tmp / 'taxonomy.json', {'categories': {}})
        index = put(self.tmp / 'index.json', [entry()])
        args = ['--root', str(self.tmp), '--config', str(config), '--taxonomy', str(taxonomy), '--index', str(index)]
        for valid in (True, False):
            if not valid:
                put(index, [dict(id='intake-1', title='Missing locator')])
            skill = cli('validate_intake.py', *args, cwd=self.tmp)
            root = run_command([sys.executable, '-B', '-S', ROOT / 'scripts/validate/validate_intake.py', *args], cwd=self.tmp)
            self.assertEqual((root.returncode, root.stdout, root.stderr), (skill.returncode, skill.stdout, skill.stderr))
            self.assertEqual(root.returncode, 0 if valid else 1)

    def test_detached_skill_zero_network_stdlib_e2e(self):
        # The detached integration explicitly runs outside the checkout; only the skill is copied.
        with tempfile.TemporaryDirectory(prefix='portable-intake-') as name:
            unrelated = Path(name)
            self.assertFalse(unrelated.resolve().is_relative_to(ROOT.resolve()))
            copied = unrelated / 'portable-skill'
            shutil.copytree(SKILL, copied, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'stdlib-*'))
            cwd = unrelated / 'unrelated-cwd'
            cwd.mkdir()
            minimal = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'}
            driver = r"""
import copy, json, os, pathlib, runpy, socket, subprocess, sys
scripts = pathlib.Path(sys.argv[1])
base = pathlib.Path(sys.argv[2])
sys.path.insert(0, str(scripts))
from tests import make_run, put, sha, plan_fixture, write_plan, applied_session
from _intake import anchors, formats, html_sidecar, raw_anchor_store
errors = []
def deny(*args, **kwargs):
    raise AssertionError('Network access forbidden in detached integration')
socket.create_connection = deny
socket.socket.connect = deny
fixture = make_run(base, receipts=False)
# Regenerate discovery metadata directly from retained source, without fetching.
sidecar = html_sidecar.build_sidecar_from_artifact('intake-1', fixture['artifact'], root=fixture['raw_root'])
sidecar['source_category'] = 'blog'
html_sidecar.write_sidecar(base / 'meta', 'intake-1', sidecar)
index = put(base / 'index.json', [fixture['entry']])
for a in fixture['entry']['claim_anchors']:
    a.pop('anchor_mark', None)
put(index, [fixture['entry']])
config = put(base / 'config.json', dict(schema_version=1, mode='full', stage1=dict(external_content_quarantine=True),
    stage2=dict(selection_policy='operator-select', max_waves=0), index=dict(index_scope='wiki')))
taxonomy = put(base / 'taxonomy.json', {'categories': {}})
env = dict(os.environ, RESEARCH_INTAKE_RAW_ANCHOR_ROOT=str(fixture['raw_root']))
launcher = ('import runpy,socket,sys; '
    'deny=lambda *a,**k: (_ for _ in ()).throw(AssertionError("Network forbidden")); '
    'socket.create_connection=deny; socket.socket.connect=deny; '
    'sys.path.insert(0,sys.argv[1]); target=sys.argv[2]; sys.argv=sys.argv[2:]; '
    'runpy.run_path(target,run_name="__main__")')
def run(script, *args, expected=0):
    result = subprocess.run(['nice','-n','19','taskset','-c','24-35',sys.executable,'-B','-S','-c',launcher,
        str(scripts), str(scripts / script), *map(str,args)], cwd=pathlib.Path.cwd(), env=env,
        capture_output=True, text=True, timeout=30)
    if result.returncode != expected:
        errors.append(script + ' rc=' + str(result.returncode) + '\n' + result.stdout + result.stderr)
    return result
run('validate_intake.py','--root',base,'--config',config,'--taxonomy',taxonomy,'--index',index,
    '--check-anchors','--write-marks','--raw-root',fixture['raw_root'])
marked = formats.load_index_entries(index)[0]
assert all(a['anchor_mark']['found'] is True for a in marked[0]['claim_anchors'])
run('audit_stage2_quality.py','--read-batch',fixture['text_path'],'--worker','reader-1',
    '--entry','intake-1','--run-dir',base,'--all','--policy',base / 'policy.json')
run('audit_stage2_quality.py','--run-dir',base,'--policy',base / 'policy.json','--verify-anchors')
audit = base / 'sc76'
run('run_sc76_audit.py','prepare','--run-dir',base,'--out-dir',audit,'--shards','1','--strict-coverage')
shard = json.loads((audit / 'shard_0.json').read_text())
put(audit / 'result_0.json', [dict(entry=g['entry'], claim_index=g['claim_index'], verdict='entailed',
    reason='Synthetic reviewer confirms exact source statements.') for g in shard['groups']])
run('run_sc76_audit.py','merge','--out-dir',audit)
run('run_sc76_audit.py','validate','--summary',audit / 'summary.json')
session, filing = plan_fixture(base)
session.update(stage2_quality_report=str(base / 'quality-report.json'),
    stage2_quality_sha256=sha((base / 'quality-report.json').read_bytes()), stage2_run_dir=str(base),
    sc76_audit_summary=str(audit / 'summary.json'), sc76_audit_sha256=sha((audit / 'summary.json').read_bytes()))
plan = write_plan(base, filing)
state = put(base / 'approval.json', session)
run('validate_intake.py','--plan-file',plan,'--session-file',state,'--root',base)
applied = applied_session(session, filing, plan)
put(state, applied)
run('validate_intake.py','--plan-file',plan,'--session-file',state,'--root',base)
run('intake_dive_digests.py','--index',index,'--out',base / 'digests')
run('intake_dive_digests.py','--index',index,'--out',base / 'digests','--check')
run('resolve_intake_id.py','intake-1','--index',index)
run('resolve_intake_id.py','--index',index,'--write-map')
run('resolve_intake_id.py','--index',index,'--check-map')
assert not errors, '\n'.join(errors)
print('DETACHED OFFLINE PIPELINE COMPLETE')
"""
            result = run_command([sys.executable, '-B', '-S', '-c', driver, copied / 'scripts', unrelated / 'run'],
                                 cwd=cwd, env=minimal)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('DETACHED OFFLINE PIPELINE COMPLETE', result.stdout)
