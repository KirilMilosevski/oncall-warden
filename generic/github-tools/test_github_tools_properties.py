#!/usr/bin/env python3
"""The shared mask's contract, run against the GitHub tools' own mask. Needs requirements-dev.txt (Hypothesis).
Run with: cd generic/github-tools && ../../.venv/bin/python -m unittest discover -p 'test_*.py'"""
import unittest

import github_tools as gt  # also puts generic/lib on the path
from mask_contract import tool_contract


class MaskProperties(tool_contract(gt.mask)):
    pass


if __name__ == "__main__":
    unittest.main()
