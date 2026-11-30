#!/usr/bin/env python3
"""Property tests for the shared mask's two entry points. Needs requirements-dev.txt (Hypothesis).
Run with: cd generic/lib && ../../.venv/bin/python -m unittest discover -p 'test_*.py'"""
import unittest
from unittest import mock

import hermes_mask
from mask_contract import gate_contract, tool_contract


class GateMask(gate_contract(hermes_mask.mask)):
    def test_short_tokens_and_aws_ids_are_masked(self):
        self.assertEqual(hermes_mask.mask("glpat-AbCdEf0123456789xyZQ leaked"), "[long-value] leaked")
        self.assertNotIn("1dc5c17a", hermes_mask.mask("(task 1dc5c17a4f0e4b6a8c2f9d3e7a1b5c60) failed"))
        self.assertNotIn("8f3b2a10", hermes_mask.mask("RequestId: 8f3b2a10-5c4d-4e6f-9a7b-0c1d2e3f4a5b"))


class ToolMask(tool_contract(hermes_mask.mask_tool_output)):
    pass


def with_identifiers(text):
    with mock.patch.dict("os.environ", {"HERMES_MASK_IDENTIFIERS": "1"}):
        return hermes_mask.mask_tool_output(text)


class ToolMaskWithIdentifiers(tool_contract(with_identifiers)):
    """The same contract with the flag on: hiding account IDs must never let a secret show."""


if __name__ == "__main__":
    unittest.main()
