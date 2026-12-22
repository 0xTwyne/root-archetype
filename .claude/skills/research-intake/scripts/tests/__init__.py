"""Pure-standard-library fixtures shared by the required intake tests."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
SKILL = SCRIPTS.parent
ROOT = SCRIPTS.parents[3]
sys.path.insert(0, str(SCRIPTS))

from _intake import canonical, formats, html_sidecar, machine_anchor, raw_anchor_store

PIN = ["nice", "-n", "19", "taskset", "-c", "24-35"]
URL = "https://example.test/article"
STAMP = "2026-01-02T03:04:05Z"


def sha(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def put(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return path


def metadata(url=URL, media="text/plain"):
    return dict(entry_url=url, requested_url=url, effective_url=url, retrieved_at_utc=STAMP,
                media_type=media, extractor_id=machine_anchor.EXTRACTOR_ID,
                extractor_sha256=machine_anchor.extractor_sha256())


def retain(root, raw=b"Measured throughput is 8 requests per second.", url=URL, media="text/plain"):
    return raw_anchor_store.store_raw_bytes(raw, metadata(url, media), root=Path(root))


def anchor(artifact, quote="Measured throughput is 8 requests per second.", index=0):
    return dict(claim_index=index, quote=quote, quote_sha256=canonical.quote_sha256(quote),
                source_revision=artifact["effective_url"], source_artifact=artifact, locator="body")


def entry(**extra):
    return dict(id="intake-1", title="Synthetic source", source=URL, **extra)


def call(fn, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*args, **kwargs)


def run_command(args, *, cwd=None, env=None, input=None):
    return subprocess.run(PIN + [str(a) for a in args], cwd=cwd, env=env, input=input,
                          capture_output=True, text=True, timeout=60)


def cli(script, *args, cwd=None, env=None, scripts=SCRIPTS):
    return run_command([sys.executable, "-B", "-S", scripts / script, *args], cwd=cwd, env=env)


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="stdlib-", dir=TESTS)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop(raw_anchor_store.ROOT_ENV, None)

    def assertErrors(self, errors, fragment=None):
        self.assertTrue(errors, "expected validation refusal")
        if fragment:
            self.assertIn(fragment, "\n".join(str(e) for e in errors))


def policy_fixture(path):
    from _intake import quality
    policy = copy.deepcopy(quality.FALLBACK_POLICY)
    policy["model_to_tier"] = {"test-reader": "mid"}
    policy["unmapped_model"] = "reject"
    put(path, policy)
    return quality.load_policy(path)


def dispatch_fixture(ids=None):
    return dict(worker_id="reader-1", requested_model="test-reader", requested_tier="mid",
                requested_effort="high", provider="custom", max_turns=80,
                assigned_ids=ids or ["intake-1"], exit_code=0, started_at=STAMP,
                finished_at=STAMP, resolved_model="test-reader", resolved_effort="high",
                resolved_tier="mid", stop_reason="complete")


def make_run(base, *, receipts=True):
    """Offline FULL blog fixture with original custody and two independently anchored claims."""
    from _intake import anchors, quality
    base = Path(base)
    raw_root = base / "private"
    text = ("Measured throughput is 8 requests per second. "
            "The scheduler preserves the input ordering. " +
            " ".join("Observation %s connects scheduling behavior with bounded queue consumption." % i
                     for i in range(35)))
    artifact = retain(raw_root, text.encode())
    tp = base / "text/intake-1.txt"
    tp.parent.mkdir(parents=True, exist_ok=True)
    tp.write_text(text, encoding="utf-8")
    sidecar = html_sidecar.build_sidecar_from_artifact("intake-1", artifact, root=raw_root)
    sidecar["source_category"] = "blog"
    html_sidecar.write_sidecar(base / "meta", "intake-1", sidecar)
    claims = ["Measured throughput is 8 requests per second.", "The scheduler preserves the input ordering."]
    result = entry(url=URL, key_claims=claims, read_depth="FULL", verification="dive-verified",
                   ingested_date="2026-01-02", source_type="blog", relevance="low",
                   claim_anchors=[anchor(artifact, q, i) for i, q in enumerate(claims)])
    findings, errors = anchors.check_anchors([result], root=raw_root)
    if errors:
        raise AssertionError(errors)
    for a, finding in zip(result["claim_anchors"], findings):
        a["anchor_mark"] = finding["anchor_mark"]
    put(base / "stage2/reader-1.json", {"worker_id": "reader-1", "entries": [result]})
    report = "<!-- ENTRY: intake-1 -->\n\n" + " ".join(
        "Observation %s explains how the scheduling mechanism preserves ordering while bounding queue growth under a fixed workload." % i
        for i in range(18)) + "\n"
    (base / "stage2/reader-1.md").write_text(report)
    manifest = [dict(id="intake-1", url=URL, worker="reader-1", assigned_depth="FULL",
                     source_category="blog", anchored=True, raw_sha256=artifact["raw_sha256"],
                     raw_path=str(raw_root / artifact["relative_path"]))]
    put(base / "manifest.json", {"entries": manifest})
    inv = put(base / "stack_capabilities.yaml", dict(schema_version=1, checked_at=STAMP,
               consumer_revisions={"consumer": "a" * 40}, capabilities=[]))
    rec = dispatch_fixture()
    rec["output_json_sha256"] = sha((base / "stage2/reader-1.json").read_bytes())
    rec["output_md_sha256"] = sha((base / "stage2/reader-1.md").read_bytes())
    put(base / "receipts/reader-1_dispatch.json", rec)
    pol = policy_fixture(base / "policy.json")
    if receipts:
        quality.read_sources_batch(tp, base / "receipts/reads_reader-1.jsonl", worker_id="reader-1",
                                   entry_id="intake-1", all_chunks=True)
    return dict(base=base, raw_root=raw_root, entry=result, manifest=manifest, inventory=inv,
                policy=pol, text_path=tp, artifact=artifact)


def plan_fixture(base):
    """Minimal closed-with-basis v2 plan, independent scan, and retained source ledger."""
    filing = dict(format_version=2, entry_updates=[], opportunity_reviews={}, actionable_additions=[],
                  steering_reconciliation=[], proposed_tasks=[],
                  opportunity_scan=[dict(scan_id="scan-1", source_ref="intake-1#record",
                      implementation_ref="consumer.py:1", mechanism="bounded scheduling", consumer="queue",
                      application="admission", disposition="declined", ledger_ids=["R1"],
                      basis="Measured workload does not require this mechanism.")],
                  outcome_reviews={"R1": dict(required_outcome="Keep queue bounded", review_status="closed-with-basis",
                      review_basis="Existing bound covers this workload.", task_refs=[])})
    session = dict(stage="stage3", steering_ledger=[], actionable_ledger=[dict(
        ledger_id="R1", source="intake-1", action="Keep queue bounded")])
    return session, filing


def write_plan(base, filing, *, terminal="decline: Existing bound is sufficient.", definitions=""):
    text = ("# Synthetic plan\n\n## Complete recommendation mapping\n"
            "| Ledger row | Source or review | Retained recommendation | Terminal plan mapping |\n"
            "|---|---|---|---|\n| R1 | intake-1#record | Keep queue bounded | " + terminal + " |\n\n" +
            definitions + "\n## Stage-3 filing payload\n```json\n" + json.dumps(filing) + "\n```\n")
    path = Path(base) / "plan.md"
    path.write_text(text, encoding="utf-8")
    return path


def applied_session(session, filing, plan):
    session = copy.deepcopy(session)
    session["stage"] = "stage4-complete"
    digest = sha(plan.read_bytes())
    session["stage3_filing"] = dict(copy.deepcopy(filing), plan_sha256=digest)
    session["stage4"] = dict(reconciled=True, plan_sha256=digest)
    session["steering_ledger"] = copy.deepcopy(filing["steering_reconciliation"])
    terminal = "decline: Existing bound is sufficient."
    for row in session["actionable_ledger"]:
        row["terminal_mapping"] = terminal
    session["actionable_ledger"].extend(copy.deepcopy(filing["actionable_additions"]))
    return session
