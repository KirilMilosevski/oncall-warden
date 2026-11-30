#!/usr/bin/env python3
"""Tests for hermes_gate.py and hermes_mcp.py, the code the gates and the tool servers share.
Run with: cd generic/lib && python3 -m unittest discover -p 'test_*.py'"""
import asyncio
import contextlib
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import hermes_gate
import hermes_mask
import hermes_mcp


class Gate(unittest.TestCase):
    def test_a_failed_write_leaves_the_old_file_and_no_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text("old")
            with mock.patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
                hermes_gate.write_atomic(path, "new")
            self.assertEqual(path.read_text(), "old")
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["state.json"])

    def test_the_log_line_shows_the_text_of_a_safe_error_only(self):
        def line(error, **kwargs):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                hermes_gate.log_error("some-gate", error, **kwargs)
            return out.getvalue()
        self.assertEqual(line(hermes_gate.TelegramError(409, "Conflict")), "some-gate: 409 Conflict\n")
        self.assertEqual(line(OSError("https://api.telegram.org/bot123:SECRET/x")), "some-gate: OSError\n")
        self.assertEqual(line("a plain string", safe=(str,)), "some-gate: a plain string\n")

    def test_only_a_hung_poll_is_retried_at_once(self):
        self.assertEqual(hermes_gate.retry_delay(TimeoutError()), 0)
        self.assertEqual(hermes_gate.retry_delay(OSError()), 30)

    def test_an_http_error_becomes_a_telegram_error_without_the_url(self):
        class Bot(hermes_gate.Telegram):
            allowed_updates = '["x"]'
        error = urllib.error.HTTPError("https://api.telegram.org/botTOKEN/getUpdates", 409, "c", {},
                                       io.BytesIO(b'{"description": "Conflict"}'))
        with mock.patch("urllib.request.urlopen", side_effect=error), self.assertRaises(hermes_gate.TelegramError) as caught:
            Bot("TOKEN", 1).updates(5)
        self.assertEqual((caught.exception.code, str(caught.exception)), (409, "409 Conflict"))


class Mcp(unittest.TestCase):
    def test_the_cap_names_its_service(self):
        class Cap(hermes_mcp.CallCap):
            service = "Some"
        cap = Cap(1, clock=lambda: 0)
        cap.take()
        with self.assertRaises(hermes_mcp.CapReached) as caught:
            cap.take()
        self.assertEqual(str(caught.exception), "hourly Some call cap of 1 reached; try again later")

    def test_a_short_token_names_the_variable_it_came_from(self):
        with self.assertRaises(SystemExit) as caught:
            hermes_mcp.require_token(None, "short", "SOME_TOKEN")
        self.assertIn("SOME_TOKEN is shorter than 32 characters", str(caught.exception))

    def test_only_the_bearer_token_passes(self):
        reached = []

        async def app(scope, receive, send):
            reached.append(scope["type"])

        guarded = hermes_mcp.require_token(app, "t" * 32, "SOME_TOKEN")
        sent = []

        async def send(message):
            sent.append(message)

        for headers in ([], [(b"authorization", b"Bearer " + b"t" * 31)], [(b"authorization", b"Bearer " + b"t" * 32)]):
            asyncio.run(guarded({"type": "http", "headers": headers}, None, send))
        self.assertEqual([m["status"] for m in sent if m["type"] == "http.response.start"], [401, 401])
        self.assertEqual(reached, ["http"])

    def test_clip_marks_the_cut(self):
        self.assertEqual(hermes_mcp.clip("abc", 5), "abc")
        self.assertEqual(hermes_mcp.clip("abcdef", 3), "abc\n[cut at 3 characters]")


ACCOUNT = "123456789012"


class IdentifierMask(unittest.TestCase):
    def masked(self, text, flag="1"):
        with mock.patch.dict("os.environ", {"HERMES_MASK_IDENTIFIERS": flag}):
            return hermes_mask.mask_tool_output(text)

    def test_the_flag_hides_account_ids_and_arn_names_but_keeps_the_service(self):
        cases = {
            f"arn:aws:cloudwatch:eu-west-1:{ACCOUNT}:alarm:proj-dev-api-5xx fired":
                "arn:aws:cloudwatch:eu-west-1:[account]:alarm:[name] fired",
            f"arn:aws:ecs:eu-west-1:{ACCOUNT}:service/dev/api": "arn:aws:ecs:eu-west-1:[account]:service/[name]",
            f"arn:aws:iam::{ACCOUNT}:role/deployer": "arn:aws:iam::[account]:role/[name]",
            "arn:aws:s3:::some-bucket/key.json": "arn:aws:s3:::[name]",
            f"https://sqs.eu-west-1.amazonaws.com/{ACCOUNT}/proj-q (account {ACCOUNT}.)":
                "https://sqs.eu-west-1.amazonaws.com/[account]/proj-q (account [account].)",
            # Resources with no type prefix: the first part is the name, so it goes.
            f"arn:aws:sns:eu-west-1:{ACCOUNT}:proj-alarms:sub-1": "arn:aws:sns:eu-west-1:[account]:[name]",
            f"arn:aws:execute-api:eu-west-1:{ACCOUNT}:a1b2c3d4e5/prod/GET/x": "arn:aws:execute-api:eu-west-1:[account]:[name]",
            f"role_arn:aws:iam::{ACCOUNT}:role/deployer": "role_arn:aws:iam::[account]:role/[name]",
            f"topic arn%3Aaws%3Asns%3Aeu-west-1%3A{ACCOUNT}%3Aproj-alarms": "topic arn%3Aaws%3Asns%3Aeu-west-1%3A[account]%3A[name]",
            "acct123456789012": "acct[account]",
            # An ARN after an encoded or escaped character, or encoded twice, loses its name too.
            f"q=%22arn%3Aaws%3Asns%3Aeu-west-1%3A{ACCOUNT}%3Aprod-alerts%22":
                "q=%22arn%3Aaws%3Asns%3Aeu-west-1%3A[account]%3A[name]%22",
            f"filter%3Darn%3Aaws%3Asns%3Aeu-west-1%3A{ACCOUNT}%3Aprod-alerts": "filter%3Darn%3Aaws%3Asns%3Aeu-west-1%3A[account]%3A[name]",
            f"failed\\narn:aws:sns:eu-west-1:{ACCOUNT}:prod-alerts": "failed\\narn:aws:sns:eu-west-1:[account]:[name]",
            f"arn%253Aaws%253Asns%253Aeu-west-1%253A{ACCOUNT}%253Aprod-alerts": "arn%3Aaws%3Asns%3Aeu-west-1%3A[account]%3A[name]",
            # An account ID after an escape whose last character is a digit.
            f"account%20{ACCOUNT}": "account%20[account]",
            f"user%40{ACCOUNT}": "user%40[account]",
            f"x\\u0020{ACCOUNT}": "x\\u0020[account]",
            f"q=%2522{ACCOUNT}%2522": "q=%2522[account]%2522",
            f"a*20{ACCOUNT}": "a*20[account]",
            f"a\\x20{ACCOUNT}": "a\\x20[account]",
            f"GET /event-source-mappings/functions/arn:aws:lambda:eu-west-1:{ACCOUNT}:function:prod-payments-handler":
                "GET /event-source-mappings/functions/arn:aws:lambda:eu-west-1:[account]:function:[name]",
            # A dash and four hex characters before an ID is not a UUID unless the whole UUID is there.
            f"report-2024-{ACCOUNT}.csv": "report-2024-[account].csv",
            f"logs-beef-{ACCOUNT}": "logs-beef-[account]",
        }
        for raw, expected in cases.items():
            self.assertEqual(self.masked(raw), expected, raw)

    def test_the_tail_of_an_arn_name_never_shows_after_a_long_value_was_cut_out(self):
        tail = "joan.bloggsworth@example.com"
        for resource in (f"assumed-role/AWSReservedSSO_AdministratorAccess_0123456789abcdef0123/{tail}", f"role/svc.{'x' * 45}.{tail}"):
            out = self.masked(f"arn:aws:sts::{ACCOUNT}:{resource}")
            self.assertNotIn("bloggsworth", out)
            self.assertNotIn(ACCOUNT, out)

    def test_masking_twice_changes_nothing(self):
        once = self.masked(f"arn:aws:s3:::my-bucket and arn:aws:iam::{ACCOUNT}:role/{'x' * 50}")
        self.assertEqual(self.masked(once), once)

    def test_the_flag_off_leaves_them_alone(self):
        text = f"arn:aws:sqs:eu-west-1:{ACCOUNT}:q"
        self.assertEqual(self.masked(text, flag=""), text)
        self.assertEqual(self.masked(text, flag="0"), text)

    def test_other_digit_runs_are_not_account_ids(self):
        text = "epoch ms 1700000000000, port 47321, request 8f3b2a10-5c4d-4e6f-9a7b-012345678901"
        self.assertEqual(self.masked(text), text)

    def test_a_placeholder_never_cuts_a_key_so_that_a_piece_of_it_shows(self):
        key = f"AbCdEfGhIjKlMnOpQrStUvWxYz0123-{ACCOUNT}-ZyXwVuTsRqPo"
        for flag in ("1", ""):
            out = self.masked(key, flag=flag)
            self.assertNotIn("AbCdEf", out)
            self.assertNotIn("ZyXwVu", out)


if __name__ == "__main__":
    unittest.main()
