#!/usr/bin/env python3
"""Explicit, fail-closed required suite; no discovery, plugins, or third-party packages."""
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
MODULES = (
    "tests.test_formats_and_index",
    "tests.test_raw_anchor_store",
    "tests.test_machine_anchor_and_sidecar",
    "tests.test_anchor_gates_and_fetch",
    "tests.test_quality_and_sc76",
    "tests.test_validate_plan_v2",
    "tests.test_digests_ids_and_standalone",
)
OPTIONAL_TEST_IDS = frozenset()


def main():
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for module in MODULES:
        part = loader.loadTestsFromName(module)
        if part.countTestCases() < 1:
            print("Required module contributed no tests: " + module, file=sys.stderr)
            return 1
        suite.addTests(part)
    if loader.errors:
        print("\n".join(loader.errors), file=sys.stderr)
        return 1
    with mock.patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access")):
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    required_skips = [(test, reason) for test, reason in result.skipped
                      if test.id() not in OPTIONAL_TEST_IDS]
    if required_skips:
        print("Required tests skipped: " + repr(required_skips), file=sys.stderr)
    return int(not result.wasSuccessful() or bool(required_skips))


if __name__ == "__main__":
    raise SystemExit(main())
