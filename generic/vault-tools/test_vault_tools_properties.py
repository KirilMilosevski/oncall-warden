#!/usr/bin/env python3
"""The shared mask's contract, run against the vault tools' own mask. Needs requirements-dev.txt (Hypothesis).
Run with: cd generic/vault-tools && ../../.venv/bin/python -m unittest discover -p 'test_*.py'"""
import unittest

import vault_tools as vt  # also puts generic/lib on the path
from mask_contract import tool_contract


class MaskProperties(tool_contract(vt.mask)):
    pass


if __name__ == "__main__":
    unittest.main()
