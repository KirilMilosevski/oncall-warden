#!/usr/bin/env python3
"""Run with: python3 generic/aws-tools/test_aws_tools.py (the MCP test needs requirements.txt)."""
import asyncio
import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import aws_tools as at
import hermes_guard

NOW = dt.datetime(2026, 1, 8, 12, 0, tzinfo=dt.timezone.utc)


class FakeClient:
    def __init__(self, calls, responses):
        self.calls, self.responses = calls, responses

    def __getattr__(self, operation):
        def call(**params):
            self.calls.append((operation, params))
            response = self.responses.get(operation, {})
            if isinstance(response, Exception):
                raise response
            if callable(response):
                return response(**params)
            return response
        return call


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.audit = Path(self.tmp.name) / "calls.jsonl"
        self.calls, self.responses = [], {}
        self.aws = at.Aws(lambda service: FakeClient(self.calls, self.responses), self.audit,
                          at.CallCap(3, clock=lambda: self.clock))
        self.clock = 0
        self.tools = at.Tools(self.aws, "123456789012", "proj-dev",
                              ("proj-dev-cost-cap", "proj-dev-usage-alert"), now=lambda: NOW)

    def tearDown(self):
        self.tmp.cleanup()

    def audit_lines(self):
        return [json.loads(line) for line in self.audit.read_text().splitlines()]


class CapAndAuditTest(Base):
    def test_cap_refuses_past_the_limit_and_audits_it(self):
        for _ in range(3):
            self.tools.dashboards()
        with self.assertRaises(at.CapReached):
            self.tools.dashboards()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual([r["outcome"] for r in self.audit_lines()], ["ok"] * 3 + ["refused"])

    def test_cap_frees_calls_after_the_window(self):
        for _ in range(3):
            self.tools.dashboards()
        self.clock = 3600
        self.tools.dashboards()
        self.assertEqual(len(self.calls), 4)

    def test_relay_calls_skip_the_cap_but_are_audited(self):
        for _ in range(5):
            self.aws.call("sqs", "receive_message", source="relay", QueueUrl="q")
        self.assertEqual({r["source"] for r in self.audit_lines()}, {"relay"})
        self.assertEqual(len(self.audit_lines()), 5)

    def test_errors_are_audited(self):
        self.responses["list_dashboards"] = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            self.tools.dashboards()
        self.assertEqual(self.audit_lines()[0]["outcome"], "error: RuntimeError")


class MaskTest(unittest.TestCase):
    def test_masks_secret_shapes(self):
        cases = {
            "key AKIAABCDEFGHIJKLMNOP used": "key [aws-key] used",
            "Authorization: Bearer abc.def-ghi_123": "Authorization: [masked] [token]",
            'login {"password": "hunter22"}': 'login {"password": "[masked]"}',
            "jwt eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl here": "jwt [jwt] here",
            "blob " + "a" * 44: "blob [long-value]",
        }
        for raw, masked in cases.items():
            self.assertEqual(at.mask(raw), masked, raw)

    def test_leaves_ordinary_text(self):
        self.assertEqual(at.mask("GET /api/health 200 in 12 ms"), "GET /api/health 200 in 12 ms")


class ToolsTest(Base):
    def test_no_raw_account_id_reaches_the_model_with_the_flag_on(self):
        """Every route to the model: a tool's output, an alarm's reason and a plain notice from the queue."""
        account = "123456789012"
        arn = f"arn:aws:cloudwatch:eu-west-1:{account}:alarm:proj-dev-api-5xx"
        self.responses["filter_log_events"] = {"events": [
            {"timestamp": int(NOW.timestamp() * 1000), "message": f"assumed role arn:aws:iam::{account}:role/x in {account}"}]}
        self.responses["describe_alarms"] = {"MetricAlarms": [{
            "AlarmName": "proj-dev-api-5xx", "StateValue": "ALARM", "StateUpdatedTimestamp": NOW,
            "StateReason": f"Threshold crossed, see {arn}"}]}
        alarm = json.dumps({"Type": "Notification", "Subject": "ALARM: x", "Message": json.dumps({
            "AlarmName": "proj-dev-api-5xx", "NewStateValue": "ALARM", "AlarmArn": arn,
            "NewStateReason": f"Threshold crossed in {account}", "StateChangeTime": "2026-01-08T12:00:00Z"})})
        notice = json.dumps({"Subject": "AWS Budgets", "Message": f"account {account} spend alert"})
        with mock.patch.dict("os.environ", {"HERMES_MASK_IDENTIFIERS": "1"}):
            seen = [self.tools.recent_logs("api"), self.tools.list_alarms(), at.alarm_text(alarm), at.alarm_text(notice)]
        for text in seen:
            self.assertNotIn(account, text)
        self.assertIn("[account]", seen[0])
        with mock.patch.dict("os.environ", {"HERMES_MASK_IDENTIFIERS": ""}):
            self.assertIn(account, self.tools.recent_logs("api"))

    def test_recent_logs_reads_only_dev_ecs_groups(self):
        self.responses["filter_log_events"] = {"events": [
            {"timestamp": int(NOW.timestamp() * 1000), "message": f"ERROR token=s3cr3t failed {i}\n"}
            for i in range(300)]}
        out = self.tools.recent_logs("api", minutes=5000, limit=999, pattern="ERROR")
        operation, params = self.calls[-1]
        self.assertEqual(params["logGroupName"], "/ecs/proj-dev/api")
        self.assertEqual(len(out.splitlines()), 200)
        self.assertTrue(out.endswith("failed 299"))
        self.assertEqual(params["startTime"], int((NOW - dt.timedelta(minutes=1440)).timestamp() * 1000))
        self.assertIn("token=[masked]", out)
        self.assertNotIn("s3cr3t", out)
        for bad in ["/aws/lambda/x", "../api", "api:*", "Api"]:
            with self.assertRaises(ValueError):
                self.tools.recent_logs(bad)

    def test_ecs_services_only_lists_prefixed_clusters(self):
        self.responses["list_clusters"] = {"clusterArns": ["arn:x:cluster/proj-dev", "arn:x:cluster/other"]}
        self.responses["list_services"] = {"serviceArns": ["s1"]}
        self.responses["describe_services"] = {"services": [{
            "serviceName": "api", "status": "ACTIVE", "runningCount": 1, "desiredCount": 1,
            "pendingCount": 0, "taskDefinition": "arn:aws:ecs:eu-central-1:123456789012:task-definition/api:57",
            "deployments": [{"status": "ACTIVE", "createdAt": NOW - dt.timedelta(days=1)},
                            {"status": "PRIMARY", "createdAt": NOW}],
            "events": [{"createdAt": NOW, "message": "steady state"}]}]}
        out = self.tools.ecs_services()
        self.assertEqual([p.get("cluster") for op, p in self.calls if op == "list_services"], ["arn:x:cluster/proj-dev"])
        self.assertIn(f"api: ACTIVE, running 1/1, pending 0, taskdef api:57, deployed {NOW:%Y-%m-%d %H:%M}Z\n", out)

    def activity(self, minutes_ago, status, description, cause, message=None):
        item = {"StartTime": NOW - dt.timedelta(minutes=minutes_ago), "StatusCode": status,
                "Description": description, "Cause": cause}
        return {**item, "StatusMessage": message} if message else item

    def test_asg_activity_shows_a_lost_host_with_its_time(self):
        self.responses["describe_scaling_activities"] = {"Activities": [
            self.activity(3, "Successful", "Launching a new EC2 instance: i-0aaa111122223333a",
                          "At 2026-01-08T11:57:00Z an instance was launched in response to a difference between desired and actual capacity."),
            self.activity(9, "Successful", "Terminating EC2 instance: i-0bbb111122223333b",
                          "At 2026-01-08T11:51:00Z an instance was taken out of service in response to a failed health check.")]}
        out = self.tools.asg_activity("proj-dev-workers", count=5)
        operation, params = self.calls[-1]
        self.assertEqual((operation, params), ("describe_scaling_activities",
                                               {"AutoScalingGroupName": "proj-dev-workers", "MaxRecords": 5}))
        self.assertEqual(out.splitlines()[0], "2 scaling activities of proj-dev-workers, newest first")
        self.assertIn("2026-01-08 11:51Z Successful Terminating EC2 instance: i-0bbb111122223333b | At 2026-01-08T11:51:00Z", out)

    def test_asg_activity_shows_a_launch_that_failed_and_why(self):
        self.responses["describe_scaling_activities"] = {"Activities": [
            self.activity(2, "Failed", "Launching a new EC2 instance", "At 2026-01-08T11:58:00Z an instance was started.",
                          "There is not enough capacity available that matches your request."),
        ], "NextToken": "more"}
        out = self.tools.asg_activity("proj-dev-workers")
        self.assertIn("older ones exist", out.splitlines()[0])
        self.assertIn("Failed Launching a new EC2 instance | At 2026-01-08T11:58:00Z an instance was started. | There is not enough capacity", out)

    def test_asg_activity_copes_with_optional_fields_missing(self):
        self.responses["describe_scaling_activities"] = {"Activities": [
            {"StartTime": NOW, "StatusCode": "Successful", "Cause": "At 2026-01-08T12:00:00Z a user request changed capacity."}]}
        self.assertIn("Successful At 2026-01-08T12:00:00Z a user request", self.tools.asg_activity("proj-dev-workers"))

    def test_asg_activity_says_when_there_is_nothing(self):
        self.assertEqual(self.tools.asg_activity("proj-dev-workers"), "No scaling activities for proj-dev-workers.")

    def test_asg_activity_reads_only_dev_groups_and_caps_the_count(self):
        for bad in ["other-workers", "proj-dev", "proj-dev-", "Proj-dev-workers", "proj-dev-workers*", "../proj-dev-workers", ""]:
            with self.assertRaises(ValueError, msg=bad):
                self.tools.asg_activity(bad)
        self.assertEqual(self.calls, [])
        self.tools.asg_activity("proj-dev-workers", count=999)
        self.assertEqual(self.calls[-1][1]["MaxRecords"], 20)

    def test_asg_activity_masks_the_cause_text(self):
        account = "123456789012"
        self.responses["describe_scaling_activities"] = {"Activities": [
            self.activity(1, "Failed", "Launching a new EC2 instance", f"role arn:aws:iam::{account}:role/x token=s3cr3t",
                          f"account {account} has no capacity")]}
        with mock.patch.dict("os.environ", {"HERMES_MASK_IDENTIFIERS": "1"}):
            out = self.tools.asg_activity("proj-dev-workers")
        self.assertNotIn(account, out)
        self.assertNotIn("s3cr3t", out)
        self.assertIn("[account]", out)

    def test_ecs_services_counts_every_page(self):
        self.responses["list_clusters"] = {"clusterArns": ["arn:x:cluster/proj-dev"]}
        self.responses["list_services"] = lambda **p: (
            {"serviceArns": ["s2"]} if p.get("nextToken") else {"serviceArns": ["s1"], "nextToken": "t"})
        svc = {"s1": ("api", 1, 1), "s2": ("worker", 0, 1), "s3": ("old", 0, 0), "s4": ("drain", 1, 0)}
        self.responses["list_services"] = lambda **p: (
            {"serviceArns": ["s3", "s4"]} if p.get("nextToken") else {"serviceArns": ["s1", "s2"], "nextToken": "t"})
        self.responses["describe_services"] = lambda services, **_: {"services": [{
            "serviceName": svc[a][0], "status": "ACTIVE", "runningCount": svc[a][1], "desiredCount": svc[a][2],
            "pendingCount": 0, "taskDefinition": f"arn:x:task-definition/{svc[a][0]}:3"} for a in services]}
        self.aws.cap.limit = 10
        out = self.tools.ecs_services()
        self.assertEqual(out.splitlines()[0],
                         "proj-dev: 4 services, 2 running as desired (1 of them scaled to 0), 2 not: worker, drain")
        self.assertIn("worker: ACTIVE, running 0/1, pending 0, taskdef worker:3", out)

    def test_list_alarms_counts_states_across_pages(self):
        alarm = lambda n, s: {"AlarmName": n, "StateValue": s, "StateUpdatedTimestamp": NOW}
        self.responses["describe_alarms"] = lambda **p: (
            {"MetricAlarms": [alarm("c", "OK")]} if p.get("NextToken")
            else {"MetricAlarms": [alarm("a", "ALARM"), alarm("b", "OK")], "NextToken": "t"})
        self.assertEqual(self.tools.list_alarms().splitlines()[0], "3 metric alarms: 1 ALARM, 2 OK")

    def test_metric_draws_a_sparkline(self):
        self.responses["get_metric_statistics"] = {"Datapoints": [
            {"Timestamp": NOW - dt.timedelta(minutes=10 - i), "Average": float(i)} for i in range(8)]}
        out = self.tools.metric("AWS/ECS", "CPUUtilization", {"ServiceName": "api"}, hours=3)
        self.assertIn("▁▂▃▄▅▆▇█", out)
        stamp = lambda minutes: f"{NOW - dt.timedelta(minutes=minutes):%Y-%m-%d %H:%M}Z"
        self.assertIn(f"Average: min 0 at {stamp(10)}, max 7 at {stamp(3)}, last 7 at {stamp(3)}", out)
        self.assertEqual(self.calls[-1][1]["Dimensions"], [{"Name": "ServiceName", "Value": "api"}])

    def test_metric_end_moves_the_window_and_says_so(self):
        self.responses["get_metric_statistics"] = {"Datapoints": [
            {"Timestamp": NOW - dt.timedelta(days=2, minutes=5), "Sum": 1.0}]}
        out = self.tools.metric("AWS/Events", "TriggeredRules", {"RuleName": "proj-dev-event-rule"},
                                hours=3, stat="Sum", end="2026-01-06T12:00:00Z")
        params = self.calls[-1][1]
        end = dt.datetime(2026, 1, 6, 12, 0, tzinfo=dt.timezone.utc)
        self.assertEqual((params["EndTime"], params["StartTime"], params["Period"]), (end, end - dt.timedelta(hours=3), 60))
        self.assertEqual(out.splitlines()[0], "AWS/Events TriggeredRules Sum, 3 h up to 2026-01-06 12:00Z, 60 s points")

    def test_metric_end_defaults_to_now_and_never_looks_ahead(self):
        self.tools.metric("AWS/ECS", "CPUUtilization", hours=3)
        self.assertEqual(self.calls[-1][1]["EndTime"], NOW)
        self.tools.metric("AWS/ECS", "CPUUtilization", hours=3, end="2030-01-01T00:00:00Z")
        self.assertEqual(self.calls[-1][1]["EndTime"], NOW)

    def test_end_takes_a_zone_or_none_and_refuses_the_rest_before_any_call(self):
        self.tools.metric("AWS/ECS", "CPUUtilization", end="2026-01-08T10:00:00")
        self.assertEqual(self.calls[-1][1]["EndTime"], dt.datetime(2026, 1, 8, 10, 0, tzinfo=dt.timezone.utc))
        self.tools.metric("AWS/ECS", "CPUUtilization", end="2026-01-08T12:00:00+02:00")
        self.assertEqual(self.calls[-1][1]["EndTime"], dt.datetime(2026, 1, 8, 10, 0, tzinfo=dt.timezone.utc))
        count = len(self.calls)
        for bad in ["yesterday", "2026-13-01", "2025-12-01T00:00:00Z", "'; drop", "1" * 400]:
            with self.assertRaises(ValueError, msg=bad):
                self.tools.metric("AWS/ECS", "CPUUtilization", end=bad)
            with self.assertRaises(ValueError, msg=bad):
                self.tools.asg_activity("proj-dev-workers", end=bad)
        self.assertEqual(len(self.calls), count)

    def test_asg_activity_end_shows_what_happened_then(self):
        at = lambda hours: NOW - dt.timedelta(hours=hours)
        pages = iter([
            {"Activities": [{"StartTime": at(1), "StatusCode": "Successful", "Description": "today's launch"}], "NextToken": "p2"},
            {"Activities": [{"StartTime": at(50), "StatusCode": "Successful", "Description": "Terminating EC2 instance",
                             "Cause": "an EC2 health check indicating it has been terminated or stopped"},
                            {"StartTime": at(52), "StatusCode": "Successful", "Description": "older launch"}]}])
        self.responses["describe_scaling_activities"] = lambda **params: next(pages)
        out = self.tools.asg_activity("proj-dev-workers", count=1, end=f"{at(49):%Y-%m-%dT%H:%M:%S}Z")
        lines = out.splitlines()
        self.assertEqual(lines[0], f"newest 1 scaling activities of proj-dev-workers at or before {at(49):%Y-%m-%d %H:%M}Z, newest first; older ones exist")
        self.assertEqual(len(lines), 2)
        self.assertIn("Terminating EC2 instance", lines[1])
        self.assertNotIn("today's launch", out)
        self.assertEqual(self.calls[0][1], {"AutoScalingGroupName": "proj-dev-workers", "MaxRecords": 100})
        self.assertEqual(self.calls[1][1]["NextToken"], "p2")

    def test_asg_activity_end_includes_an_activity_exactly_at_end_and_stops_when_it_has_enough(self):
        self.responses["describe_scaling_activities"] = {"Activities": [
            {"StartTime": NOW - dt.timedelta(hours=2), "StatusCode": "Successful", "Description": "on the dot"}], "NextToken": "more"}
        out = self.tools.asg_activity("proj-dev-workers", count=1, end=f"{NOW - dt.timedelta(hours=2):%Y-%m-%dT%H:%M:%S}Z")
        self.assertIn("on the dot", out)
        self.assertEqual(len(self.calls), 1)

    def test_an_end_year_that_overflows_is_refused_like_any_bad_time(self):
        for bad in ["9999-12-31T23:59:59-01:00", "0001-01-01T00:00:00+00:01"]:
            with self.assertRaisesRegex(ValueError, "ISO time"):
                self.tools.metric("AWS/ECS", "CPUUtilization", end=bad)
        self.assertEqual(self.calls, [])

    def test_metric_older_than_15_days_asks_for_five_minute_points(self):
        self.tools.metric("AWS/ECS", "CPUUtilization", hours=30, end=f"{NOW - dt.timedelta(hours=335):%Y-%m-%dT%H:%M:%S}Z")
        self.assertEqual(self.calls[-1][1]["Period"] % 300, 0)
        self.tools.metric("AWS/ECS", "CPUUtilization", hours=3, end=f"{NOW - dt.timedelta(hours=10):%Y-%m-%dT%H:%M:%S}Z")
        self.assertEqual(self.calls[-1][1]["Period"], 60)

    def test_asg_activity_end_with_nothing_that_old_says_how_far_it_read(self):
        self.responses["describe_scaling_activities"] = {
            "Activities": [{"StartTime": NOW, "StatusCode": "Successful", "Description": "now"}], "NextToken": "more"}
        out = self.tools.asg_activity("proj-dev-workers", end="2026-01-01T00:00:00Z")
        self.assertEqual(len(self.calls), at.MAX_ASG_PAGES)
        self.assertIn("No scaling activities of proj-dev-workers at or before 2026-01-01 00:00Z", out)
        self.assertIn("older ones exist", out)

    def test_no_alarms_is_not_reported_as_healthy(self):
        self.assertEqual(self.tools.list_alarms(), "No alarms configured.")

    def test_budget_reads_each_named_budget(self):
        budgets = {
            "proj-dev-cost-cap": {"BudgetName": "proj-dev-cost-cap", "TimeUnit": "MONTHLY",
                                        "BudgetLimit": {"Amount": "50.0"}, "CalculatedSpend": {
                                            "ActualSpend": {"Amount": "10.25"},
                                            "ForecastedSpend": {"Amount": "30.50"}}},
            "proj-dev-usage-alert": {"BudgetName": "proj-dev-usage-alert", "TimeUnit": "MONTHLY",
                                         "BudgetLimit": {"Amount": "5.0"},
                                         "CalculatedSpend": {"ActualSpend": {"Amount": "0"}}}}
        self.responses["describe_budget"] = lambda BudgetName, **_: {"Budget": budgets[BudgetName]}
        self.assertEqual(self.tools.budget(),
                         "proj-dev-cost-cap: $10.25 of $50.00 this month, forecast $30.50\n"
                         "proj-dev-usage-alert: $0.00 of $5.00 this month")
        self.assertEqual([c[0] for c in self.calls], ["describe_budget", "describe_budget"])

    def test_recent_logs_follows_pages_and_keeps_the_newest(self):
        pages = {None: {"events": [], "nextToken": "a"},
                 "a": {"events": [{"timestamp": 1000 * i, "message": f"line {i}"} for i in range(3)],
                       "nextToken": "b"},
                 "b": {"events": [{"timestamp": 1000 * i, "message": f"line {i}"} for i in range(3, 5)]}}
        self.responses["filter_log_events"] = lambda nextToken=None, **_: pages[nextToken]
        out = self.tools.recent_logs("api", limit=3)
        self.assertEqual([line.split(" ", 2)[2] for line in out.splitlines()], ["line 2", "line 3", "line 4"])
        self.assertTrue(out.startswith("01-01 00:00:02Z line 2"))  # the date too: a search spans up to a day
        self.assertEqual(len(self.calls), 3)

    def test_recent_logs_says_when_it_stopped_early(self):
        self.aws.cap = None
        self.responses["filter_log_events"] = {"events": [], "nextToken": "more"}
        out = self.tools.recent_logs("api")
        self.assertIn("No log lines", out)
        self.assertIn("search stopped after 5 pages with no lines", out)

    def test_long_logs_keep_the_newest_lines_and_the_note(self):
        self.aws.cap = None
        self.responses["filter_log_events"] = {"nextToken": "more", "events": [
            {"timestamp": 1000 * i, "message": f"{'word ' * 80}line {i}"} for i in range(50)]}
        out = self.tools.recent_logs("api")
        self.assertTrue(out.startswith("[search stopped after 5 pages"))
        self.assertIn("[older lines cut", out)
        self.assertTrue(out.endswith("line 49"))
        first = out.split("[older lines cut at 12000 characters]\n", 1)[1].splitlines()[0]
        self.assertRegex(first, r"^01-01 00:00:\d\dZ word")  # a whole line, so its time can be cited

    def test_recent_logs_names_the_last_time_read_when_stopped(self):
        self.aws.cap = None
        self.responses["filter_log_events"] = {"events": [{"timestamp": 3_600_000, "message": "x"}],
                                               "nextToken": "more"}
        out = self.tools.recent_logs("api")
        self.assertIn("lines up to 01-01 01:00:00Z; newer lines were not read", out)
        self.assertEqual(self.calls[0][1]["limit"], 10000)

    def test_no_budget_names_says_so(self):
        self.tools.budget_names = ()
        self.assertEqual(self.tools.budget(), "No budgets.")


class RelayTest(Base):
    def alarm_body(self, state="ALARM"):
        return json.dumps({"Type": "Notification", "Subject": "ALARM: x", "Message": json.dumps({
            "AlarmName": "proj-dev-api-5xx", "NewStateValue": state,
            "NewStateReason": "Threshold crossed: 1 datapoint [7.0] >= 5", "StateChangeTime": "2026-01-08T12:00:00Z"})})

    def test_alarm_text(self):
        text = at.alarm_text(self.alarm_body())
        lines = text.split("\n")
        self.assertEqual(lines[0], at.RELAYED)
        self.assertEqual(lines[1], "🔴 proj-dev-api-5xx went to ALARM · AWS")
        self.assertTrue(lines[2].startswith('→ Reply "investigate"'))
        self.assertEqual(lines[3], "Why: Threshold crossed: 1 datapoint [7.0] >= 5")
        self.assertEqual(lines[4], "Changed 2026-01-08T12:00:00Z")
        self.assertEqual(lines[-1], "Runbook: vault note reviewed/runbook-proj-dev-api-5xx.md")
        self.assertLessEqual(len(lines), 7)
        ok = at.alarm_text(self.alarm_body("OK"))
        self.assertEqual(ok.split("\n")[1:3], ["✅ proj-dev-api-5xx is back to OK · AWS", "→ Nothing to do"])
        self.assertNotIn("investigate", ok)
        self.assertNotIn("Runbook", ok)

    def alarm_named(self, name):
        return at.alarm_text(json.dumps({"Message": json.dumps({"AlarmName": name, "NewStateValue": "ALARM"})}))

    def test_the_runbook_path_of_a_showable_alarm_name_is_readable(self):
        for name, path in {"demo-project-dev-api-errors": "reviewed/runbook-demo-project-dev-api-errors.md",
                           "Demo_Dev/API errors": "reviewed/runbook-demo_dev-api-errors.md"}.items():
            self.assertEqual(self.alarm_named(name).split("\n")[-1], f"Runbook: vault note {path}", name)

    def test_an_alarm_name_the_mask_changes_gets_no_runbook_path(self):
        key, account = "AKIAABCDEFGHIJKLMNOP", "123456789012"
        unsafe = {"an AWS key": (key, key), "a JWT": ("demo eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl", "eyJ"),
                  "a password": ("demo password=Hunter22x", "Hunter22x"), "40 characters": ("demo-" + "ab12" * 10, "ab12ab12"),
                  "an account ID": (f"demo-{account}-errors", account)}
        with mock.patch.dict("os.environ", {"HERMES_MASK_IDENTIFIERS": "1"}):
            for what, (name, secret) in unsafe.items():
                text = self.alarm_named(name)
                self.assertNotIn(secret.lower(), text.lower(), what)
                self.assertEqual(text.split("\n")[-1], "Runbook: not linked, the alarm name is masked or cut", what)

    def test_an_alarm_name_the_notice_cuts_gets_no_runbook_path(self):
        tail = "ab12" * 8
        text = self.alarm_named("demo " + "padding words " * 12 + tail + "." + "cd34" * 8)
        self.assertNotIn(tail, text)
        self.assertEqual(text.split("\n")[-1], "Runbook: not linked, the alarm name is masked or cut")

    def test_alarm_text_for_another_state(self):
        text = at.alarm_text(self.alarm_body("INSUFFICIENT_DATA"))
        self.assertEqual(text.split("\n")[1], "🟠 proj-dev-api-5xx is INSUFFICIENT_DATA · AWS")

    def test_plain_notices_are_masked(self):
        body = json.dumps({"Subject": "AWS Budgets", "Message": "spend alert password=abc123"})
        text = at.alarm_text(body)
        self.assertEqual(text.split("\n")[:2], [at.RELAYED, "🟠 AWS notice: AWS Budgets · AWS"])
        self.assertIn("spend alert password=[masked]", text)
        self.assertNotIn("abc123", text)

    def test_a_long_plain_notice_keeps_all_its_text(self):
        message = "\n".join(["Dear AWS Customer,"] + [f"line {n}" for n in range(1, 14)] + ["Amount: 142.00 USD"])
        text = at.alarm_text(json.dumps({"Subject": "AWS Budgets", "Message": message}))
        self.assertIn("line 13\nAmount: 142.00 USD", text)
        self.assertNotIn("not shown", text)

    def test_deletes_only_after_the_chat_accepted(self):
        self.responses["receive_message"] = {"Messages": [
            {"Body": self.alarm_body(), "ReceiptHandle": "r1"}, {"Body": "{}", "ReceiptHandle": "r2"}]}
        posted = []
        at.relay_once(self.aws, "q", lambda text: posted.append(text) or len(posted) == 1)
        deleted = [p["ReceiptHandle"] for op, p in self.calls if op == "delete_message"]
        self.assertEqual(deleted, ["r1"])
        self.assertEqual(len(posted), 2)

    def test_empty_polls_stay_out_of_the_audit_log(self):
        self.responses["receive_message"] = {}
        at.relay_once(self.aws, "q", lambda text: True)
        self.assertFalse(self.audit.exists())
        self.responses["receive_message"] = {"Messages": [{"Body": self.alarm_body(), "ReceiptHandle": "r1"}]}
        at.relay_once(self.aws, "q", lambda text: True)
        self.assertEqual([r["outcome"] for r in self.audit_lines()], ["ok: 1", "ok"])

    def test_signature_covers_timestamp_and_body(self):
        a = at.sign("k", b'{"text":"x"}', "100")
        self.assertNotEqual(a, at.sign("k", b'{"text":"y"}', "100"))
        self.assertNotEqual(a, at.sign("k", b'{"text":"x"}', "101"))


TOKEN = "t0k" * 11


class AuthTest(unittest.TestCase):
    def run_app(self, headers):
        sent = []

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})

        async def send(message):
            sent.append(message)

        asyncio.run(at.require_token(app, TOKEN, "AWS_TOOLS_TOKEN")({"type": "http", "headers": headers}, None, send))
        return sent[0]["status"]

    def run_scope(self, scope):
        """What the guard sent and whether the app behind it ran."""
        sent, reached = [], []

        async def app(scope, receive, send):
            reached.append(scope["type"])

        async def send(message):
            sent.append(message)

        asyncio.run(at.require_token(app, TOKEN, "AWS_TOOLS_TOKEN")(scope, None, send))
        return sent, reached

    def test_a_websocket_is_closed_even_with_the_token(self):
        for headers in ([], [(b"authorization", f"Bearer {TOKEN}".encode())]):
            sent, reached = self.run_scope({"type": "websocket", "headers": headers})
            self.assertEqual(sent, [{"type": "websocket.close", "code": 1008}])
            self.assertEqual(reached, [])

    def test_an_unknown_kind_of_connection_is_refused(self):
        reached = []
        with self.assertRaises(RuntimeError):
            reached = self.run_scope({"type": "webtransport", "headers": [(b"authorization", f"Bearer {TOKEN}".encode())]})[1]
        self.assertEqual(reached, [])

    def test_the_servers_own_start_and_stop_pass(self):
        self.assertEqual(self.run_scope({"type": "lifespan"}), ([], ["lifespan"]))

    def test_http_without_a_token_never_reaches_the_app(self):
        sent, reached = self.run_scope({"type": "http", "headers": []})
        self.assertEqual((sent[0]["status"], reached), (401, []))

    def test_requires_the_exact_bearer_token(self):
        self.assertEqual(self.run_app([(b"authorization", f"Bearer {TOKEN}".encode())]), 200)
        self.assertEqual(self.run_app([(b"authorization", f"Bearer {TOKEN}x".encode())]), 401)
        self.assertEqual(self.run_app([]), 401)

    def test_refuses_a_short_token(self):
        for short in ("", "t0k" * 10):
            with self.assertRaises(SystemExit):
                at.require_token(None, short, "AWS_TOOLS_TOKEN")


class McpTest(Base):
    def test_tools_are_listed_read_only(self):
        try:
            server = at.build_server(self.tools)
        except ImportError:
            self.skipTest("mcp is not installed")
        tools = asyncio.run(server.list_tools())
        self.assertEqual(len(tools), 11)
        self.assertTrue(all(t.annotations.read_only_hint for t in tools))

    def test_an_aws_refusal_is_reported_without_awss_text(self):
        class Denied(Exception):
            response = {"Error": {"Code": "AccessDenied", "Message": "User arn:aws:iam::123456789012:user/x is not authorized"}}
        self.responses["describe_scaling_activities"] = Denied()
        try:
            server = at.build_server(self.tools)
        except ImportError:
            self.skipTest("mcp is not installed")
        with self.assertRaises(Exception) as caught:
            asyncio.run(server.call_tool("asg_activity", {"group": "proj-dev-workers"}))
        self.assertIn("IAM policy does not allow it", str(caught.exception))
        self.assertNotIn("123456789012", str(caught.exception))


POLICY = Path(__file__).resolve().parent.parent / "policies" / "aws-tools.json"


class GuardTest(Base):
    def make(self, policy=True):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        if policy:
            shutil.copy(POLICY, d / "policy.json")
        return hermes_guard.Guard("aws-tools", str(d / "policy.json"), str(d / "audit.log")), d

    def server(self, guard):
        try:
            return at.build_server(self.tools, guard)
        except ImportError:
            self.skipTest("mcp is not installed")

    def test_the_policy_lists_exactly_the_tools_the_server_has(self):
        guard, _ = self.make()
        names = {t.name for t in asyncio.run(self.server(guard).list_tools())}
        self.assertEqual(names, set(json.loads(POLICY.read_text())["tools"]))
        hermes_guard.load_policy(str(POLICY))

    def test_a_call_leaves_one_audit_line(self):
        guard, d = self.make()
        asyncio.run(self.server(guard).call_tool("dashboards", {}))
        rows = [json.loads(line) for line in (d / "audit.log").read_text().splitlines()]
        self.assertEqual([(r["service"], r["tool"], r["outcome"]) for r in rows], [("aws-tools", "dashboards", "ok")])

    def test_a_tool_the_policy_does_not_list_is_refused_and_logged(self):
        guard, d = self.make()
        doc = json.loads((d / "policy.json").read_text())
        del doc["tools"]["budget"]
        (d / "policy.json").write_text(json.dumps(doc))
        with self.assertRaises(Exception) as caught:
            asyncio.run(self.server(guard).call_tool("budget", {}))
        self.assertIn("not allowed by the policy", str(caught.exception))
        self.assertIn('"outcome": "denied"', (d / "audit.log").read_text())

    def test_no_policy_file_refuses_every_tool(self):
        guard, _ = self.make(policy=False)
        with self.assertRaises(Exception) as caught:
            asyncio.run(self.server(guard).call_tool("dashboards", {}))
        self.assertIn("every call is refused", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
