"""The collector's IAM policy (generic/terraform/aws) allows exactly the AWS calls aws_tools.py makes.

A call the policy misses fails on every account built from the module; an extra allow is a right nobody needs.
The calls are read from the source, so a new call without its action fails here before it fails in AWS.
"""
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
POLICY = HERE.parents[0] / "terraform" / "aws" / "policies.tf"
# boto names an operation in snake_case; IAM names it in CamelCase, except where the two differ.
IAM_NAME = {("budgets", "describe_budget"): "budgets:ViewBudget"}


CALL = re.compile(r'\.call\(\s*"([a-z0-9-]+)",\s*"([a-z0-9_]+)"')


def code_actions():
    calls = CALL.findall((HERE / "aws_tools.py").read_text())
    return {IAM_NAME.get((svc, op), f"{svc}:{''.join(w.title() for w in op.split('_'))}") for svc, op in calls}


def allowed_actions():
    tf = POLICY.read_text()
    start, end = tf.index("collector_statements"), tf.index('Sid    = "NeverThese"')
    assert '"Allow"' not in tf[end:], "an Allow statement after NeverThese is not counted: keep Allows before it"
    return set(re.findall(r'"([a-z0-9-]+:[A-Za-z]+)"', tf[start:end]))


class TestCollectorPolicy(unittest.TestCase):
    def test_reads_every_call(self):
        src = (HERE / "aws_tools.py").read_text()
        self.assertEqual(len(CALL.findall(src)), src.count(".call("),
                         "a .call( the pattern cannot read: write it as .call(\"service\", \"operation\", ...)")

    def test_allows_exactly_the_calls(self):
        self.assertEqual(allowed_actions(), code_actions())


if __name__ == "__main__":
    unittest.main()
