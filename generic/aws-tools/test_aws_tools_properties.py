#!/usr/bin/env python3
"""The shared mask's contract, run against the AWS tools' own mask. Needs requirements-dev.txt (Hypothesis).
Run with: cd generic/aws-tools && ../../.venv/bin/python -m unittest discover -p 'test_*.py'"""
import unittest

import aws_tools as at  # also puts generic/lib on the path
from mask_contract import tool_contract


class MaskProperties(tool_contract(at.mask)):
    pass


if __name__ == "__main__":
    unittest.main()
