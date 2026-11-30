"""The setup wizard against fake HTTP services and a fake `aws`: good and bad credentials, the ENABLE_* flags."""

import io
import json
import os
import stat
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import wizard

GOOD = {"tg": "123456:good-telegram", "gh": "ghp_goodtoken", "hc": "good-hetzner", "an": "sk-ant-good"}
SECRETS = [*GOOD.values(), "123456:bad-telegram"]
FAKE_AWS = """#!/bin/sh
case "$1 $2" in
  "configure list-profiles") printf 'work\\npersonal\\n'; exit 0 ;;
  "configure get") echo "${FAKE_AWS_REGION-eu-central-1}"; exit 0 ;;
esac
case "$FAKE_AWS_MODE" in
  bad) echo "An error occurred (InvalidClientTokenId)" >&2; exit 254 ;;
  root) echo '{"Account": "111122223333", "Arn": "arn:aws:iam::111122223333:root"}' ;;
  *) echo '{"Account": "111122223333", "Arn": "arn:aws:iam::111122223333:user/readonly"}' ;;
esac
"""


class Fake(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Fake.calls.append(self.path.split("?")[0].split(f":{GOOD['tg'].split(':')[1]}")[0])
        auth = self.headers.get("Authorization", "")
        if self.path.startswith("/bot"):
            if f"/bot{GOOD['tg']}/" not in self.path:
                return self.reply(401, {"ok": False})
            if "getChat" in self.path:
                return self.reply(200, {"ok": "chat_id=999" not in self.path})
            return self.reply(200, {"ok": True, "result": {"username": "good_bot"}})
        if self.path.startswith("/user"):
            return self.reply(200 if auth == f"Bearer {GOOD['gh']}" else 401, {})
        if self.path.startswith("/repos/"):
            ok = auth == f"Bearer {GOOD['gh']}" and self.path != "/repos/someone/private"
            return self.reply(200 if ok else 404, {})
        if self.path.startswith("/v1/servers"):
            return self.reply(200 if auth == f"Bearer {GOOD['hc']}" else 401, {"servers": []})
        if self.path.startswith("/v1/models"):
            return self.reply(200 if self.headers.get("x-api-key") == GOOD["an"] else 401, {})
        self.reply(404, {})


class WizardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Fake.calls.clear()
        self.tmp = Path(tempfile.mkdtemp())
        aws = self.tmp / "aws"
        aws.write_text(FAKE_AWS)
        aws.chmod(aws.stat().st_mode | stat.S_IXUSR)
        base = f"http://127.0.0.1:{self.server.server_port}"
        self.ep = wizard.Endpoints(base, base, base, base, str(aws))
        self.env = {
            "HERMES_SETUP_NONINTERACTIVE": "1", "INSTANCE_NAME": "demo", "AWS_TOOLS_NAME_PREFIX": "demo",
            "TELEGRAM_ALLOWED_USERS": "424242", "TELEGRAM_BOT_TOKEN": GOOD["tg"], "GITHUB_TOKEN": GOOD["gh"],
            "GITHUB_TOOLS_REPOS": "someone/public", "NOTES_REPO": "me/vault", "HCLOUD_TOKEN": GOOD["hc"],
            "WRITE_HETZNER_TFVARS": "no",
        }

    def go(self, extra=None, args=(), **kw):
        out = io.StringIO()
        with mock.patch.object(wizard.sys.stdin, "isatty", return_value=False):
            code = wizard.main(list(args), {**self.env, **(extra or {})}, self.ep, out, self.tmp / "instances", **kw)
        return code, out.getvalue()

    def env_file(self):
        return (self.tmp / "instances" / "demo" / "demo.env").read_text()

    def test_good_credentials_write_the_file_and_the_checklist(self):
        code, out = self.go()
        self.assertEqual(code, 0, out)
        text = self.env_file()
        self.assertIn("AWS_ACCOUNT_ID=111122223333", text)
        self.assertIn("TELEGRAM_ALLOWED_USERS=424242", text)
        self.assertIn("GITHUB_TOOLS_REPOS=someone/public", text)
        self.assertIn("NOTES_REPO=me/vault", text)
        self.assertIn('GITHUB_TOOLS_AUTHORS="*"', text.replace("'*'", '"*"'))
        self.assertIn("Telegram bot @good_bot accepted", out)
        for step in ("BotFather", "claude auth login", "github-tools-key.sh", "Tailscale", "bootstrap-all.sh"):
            self.assertIn(step, out)
        self.assertEqual(subprocess.run(["bash", "-n", str(self.tmp / "instances/demo/demo.env")]).returncode, 0)
        self.assertTrue((self.tmp / "instances/demo/deny-list.txt").is_file())

    def test_the_file_holds_only_example_keys_and_no_secret(self):
        self.env.update(HERMES_PROVIDER="api", ANTHROPIC_API_KEY=GOOD["an"])
        code, out = self.go()
        self.assertEqual(code, 0, out)
        text = self.env_file()
        self.assertEqual({e.key for e in wizard.parse_example(text)}, {e.key for e in wizard.parse_example(wizard.EXAMPLE.read_text())})
        self.assertIn("HERMES_PROVIDER=anthropic", text)
        for secret in GOOD.values():
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, out)

    def test_bad_telegram_token_stops_early_and_writes_nothing(self):
        code, out = self.go({"TELEGRAM_BOT_TOKEN": "123456:bad-telegram"})
        self.assertEqual(code, 1)
        self.assertIn("Telegram refused the bot token", out)
        self.assertNotIn("bad-telegram", out)
        self.assertFalse((self.tmp / "instances" / "demo" / "demo.env").exists())

    def test_bad_github_token_and_unreadable_repo(self):
        code, out = self.go({"GITHUB_TOKEN": "nope"})
        self.assertEqual(code, 1)
        self.assertIn("GitHub did not accept the token", out)
        code, out = self.go({"GITHUB_TOOLS_REPOS": "someone/public,someone/private"})
        self.assertEqual(code, 1)
        self.assertIn("cannot read someone/private", out)

    def test_bad_hetzner_and_anthropic_credentials(self):
        code, out = self.go({"HCLOUD_TOKEN": "nope"})
        self.assertEqual((code, "Hetzner refused" in out), (1, True))
        code, out = self.go({"HERMES_PROVIDER": "api", "ANTHROPIC_API_KEY": "nope"})
        self.assertEqual((code, "Anthropic refused" in out), (1, True))

    def test_aws_failure_wrong_account_and_root_warning(self):
        code, out = self.go({"FAKE_AWS_MODE": "bad"})
        self.assertEqual((code, "AWS refused" in out), (1, True))
        code, out = self.go({"AWS_ACCOUNT_ID": "999999999999"})
        self.assertEqual((code, "belong to account 111122223333" in out), (1, True))
        code, out = self.go({"FAKE_AWS_MODE": "root"})
        self.assertEqual(code, 0)
        self.assertIn("root user", out)

    def test_aws_failure_names_the_profile_that_was_tried(self):
        code, out = self.go({"FAKE_AWS_MODE": "bad", "AWS_PROFILE": "work"})
        self.assertIn("profile 'work'", out)
        code, out = self.go({"FAKE_AWS_MODE": "bad"})
        self.assertIn("default credentials", out)
        self.assertIn("aws configure list-profiles", out)

    def test_aws_cli_missing_is_a_clear_message(self):
        self.ep.aws = str(self.tmp / "no-such-aws")
        code, out = self.go()
        self.assertEqual((code, "could not run the AWS CLI" in out), (1, True))

    def test_a_token_with_a_control_character_never_reaches_a_traceback(self):
        for bad in (GOOD["tg"] + "\x01", GOOD["tg"] + " x"):
            code, out = self.go({"TELEGRAM_BOT_TOKEN": bad})
            self.assertEqual(code, 1)
            self.assertNotIn("good-telegram", out)
        # An unexpected error says only its type, never the message that may hold the token.
        with mock.patch.object(wizard, "check_telegram", side_effect=RuntimeError("boom " + GOOD["tg"])):
            code, out = self.go()
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError", out)
        self.assertNotIn(GOOD["tg"], out)

    def test_a_trailing_line_break_in_the_environment_is_stripped(self):
        code, out = self.go({"TELEGRAM_BOT_TOKEN": GOOD["tg"] + "\r\n"})
        self.assertEqual(code, 0, out)

    def test_a_redirect_is_a_refusal_and_the_token_goes_nowhere_else(self):
        seen = []

        class Sink(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append(dict(self.headers))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        self.addCleanup(sink.server_close)
        self.addCleanup(sink.shutdown)
        target = f"http://127.0.0.1:{sink.server_port}/steal"

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

        redirector = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=redirector.serve_forever, daemon=True).start()
        self.addCleanup(redirector.server_close)
        self.addCleanup(redirector.shutdown)
        base = f"http://127.0.0.1:{redirector.server_port}"
        self.ep = wizard.Endpoints(self.ep.telegram, base, base, base, self.ep.aws)
        for extra in ({"HCLOUD_TOKEN": GOOD["hc"]}, {"HERMES_PROVIDER": "api", "ANTHROPIC_API_KEY": GOOD["an"]},
                      {"GITHUB_TOKEN": GOOD["gh"]}):
            code, out = self.go(extra)
            self.assertEqual(code, 1, out)
        self.assertEqual(seen, [], "a token was sent to the redirect target")

    def test_github_off_skips_github_entirely(self):
        env = {k: v for k, v in self.env.items() if not k.startswith("GITHUB")}
        self.env = env
        code, out = self.go({"ENABLE_GITHUB": "no"})
        self.assertEqual(code, 0, out)
        self.assertNotIn("github-tools-key.sh", out)
        self.assertIn("ENABLE_GITHUB=no", self.env_file())
        self.assertFalse([c for c in Fake.calls if c.startswith("/repos") or c.startswith("/user")])

    def test_github_on_without_repos_is_refused(self):
        del self.env["GITHUB_TOOLS_REPOS"]
        code, out = self.go()
        self.assertEqual((code, "GITHUB_TOOLS_REPOS is required" in out), (1, True))

    def test_a_new_enable_flag_is_picked_up_without_code_changes(self):
        example = self.tmp / "example.env"
        example.write_text(wizard.EXAMPLE.read_text() + "# The security bot.\nENABLE_SECURITY=no\n")
        with mock.patch.object(wizard, "EXAMPLE", example):
            code, out = self.go({"ENABLE_SECURITY": "yes"})
            _, listing = self.go(args=["--list-modules"])
        self.assertEqual(code, 0, out)
        self.assertIn("ENABLE_SECURITY=yes", self.env_file())
        self.assertIn("ENABLE_SECURITY=yes: see docs/setup/ORDER.md", out)
        self.assertIn("ENABLE_SECURITY (default no)", listing)

    def test_a_bad_flag_value_is_refused(self):
        code, out = self.go({"ENABLE_SCANNER": "maybe"})
        self.assertEqual((code, "must be yes or no" in out), (1, True))

    def test_existing_instance_file_is_not_overwritten(self):
        self.assertEqual(self.go()[0], 0)
        code, out = self.go()
        self.assertEqual((code, "exists" in out), (1, True))
        self.assertEqual(self.go({"HERMES_SETUP_OVERWRITE": "1"})[0], 0)

    def test_offline_skips_the_checks_but_needs_the_account_id(self):
        code, out = self.go({"TELEGRAM_BOT_TOKEN": "anything"}, args=["--offline"])
        self.assertEqual((code, "AWS_ACCOUNT_ID is required" in out), (1, True))
        code, out = self.go({"TELEGRAM_BOT_TOKEN": "anything", "AWS_ACCOUNT_ID": "123412341234"}, args=["--offline"])
        self.assertEqual(code, 0, out)
        self.assertFalse(Fake.calls)

    def test_bad_values_are_refused(self):
        for key, value in (("INSTANCE_NAME", "Bad Name"), ("INSTANCE_NAME", "example"), ("TELEGRAM_ALLOWED_USERS", "me"),
                           ("GITHUB_TOOLS_REPOS", "not-a-repo")):
            code, out = self.go({key: value})
            self.assertEqual(code, 1, f"{key}={value}: {out}")

    def test_interactive_secrets_are_hidden_and_a_bad_one_is_asked_again(self):
        self.env = {"HERMES_SETUP_NONINTERACTIVE": "", "AWS_TOOLS_NAME_PREFIX": "demo", "INSTANCE_NAME": "demo",
                    "TELEGRAM_ALLOWED_USERS": "424242", "GITHUB_TOOLS_REPOS": "someone/public",
                    "NOTES_REPO": "me/vault"}
        hidden = []
        answers = iter(["bad-token", GOOD["tg"], GOOD["gh"]])
        with mock.patch.object(wizard.getpass, "getpass", side_effect=lambda prompt: hidden.append(prompt) or "") as gp, \
                mock.patch("builtins.input", return_value=""), mock.patch.object(wizard.sys.stdin, "isatty", return_value=True):
            gp.side_effect = lambda prompt: (hidden.append(prompt), "" if "Hetzner" in prompt else next(answers, ""))[1]
            out = io.StringIO()
            code = wizard.main(["--no-install"], dict(self.env), self.ep, out, self.tmp / "instances")
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("Telegram refused", out.getvalue())
        self.assertTrue(all("(hidden)" in p for p in hidden), hidden)
        self.assertGreaterEqual(len(hidden), 4)

    def test_an_empty_required_answer_is_asked_again_in_a_terminal(self):
        self.env = {"HERMES_SETUP_NONINTERACTIVE": "", "INSTANCE_NAME": "demo"}
        answers = iter(["", "", "demo"])
        out = io.StringIO()
        session = wizard.Session(self.env, True, self.ep, False, out)
        with mock.patch("builtins.input", side_effect=lambda prompt: next(answers)):
            value = session.ask("AWS_TOOLS_NAME_PREFIX", "Prefix", required=True)
        self.assertEqual(value, "demo")
        self.assertEqual(out.getvalue().count("cannot be empty"), 2)

    def test_three_empty_answers_stop_the_run_and_a_hidden_prompt_is_the_same(self):
        for secret, patch in ((False, "builtins.input"), (True, "getpass.getpass")):
            out = io.StringIO()
            session = wizard.Session({}, True, self.ep, False, out)
            with mock.patch(patch, return_value=""), self.assertRaises(wizard.Failure) as ctx:
                session.ask("KEY", "Prompt", required=True, secret=secret)
            self.assertIn("three bad answers", str(ctx.exception))
            self.assertEqual(out.getvalue().count("cannot be empty"), 3)

    def test_render_keeps_comments_and_untouched_keys(self):
        text = wizard.EXAMPLE.read_text()
        out = wizard.render_env(text, {"TS_HOSTNAME": "box", "DIGEST_SCHEDULE": "0 9 * * *"})
        self.assertIn("TS_HOSTNAME=box", out)
        self.assertIn("DIGEST_SCHEDULE='0 9 * * *'", out)
        self.assertEqual(wizard.parse_example('K="0 9 */2 * *"\n')[0].value, "0 9 */2 * *")
        self.assertEqual(len(out.splitlines()), len(text.splitlines()))
        with self.assertRaises(wizard.Failure):
            wizard.shell_value("a\nb")

    # ---- the second round: resume, --check, profile and region detection, tfvars ----

    def interactive(self, env, answers=None, secrets=None, args=("--no-install",)):
        """Run main() at a terminal. `answers` and `secrets` map a piece of the prompt to the replies given, in order
        (anything else gets Enter); `secrets` answer the hidden prompts."""
        answers = {k: iter(v if isinstance(v, list) else [v]) for k, v in (answers or {}).items()}
        secrets = {k: iter(v if isinstance(v, list) else [v]) for k, v in (secrets or {}).items()}
        prompts = []

        def reply(table, prompt):
            prompts.append(prompt)
            for key, it in table.items():
                if key in prompt:
                    return next(it, "")
            return ""

        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=lambda prompt: reply(answers, prompt)), \
                mock.patch.object(wizard.getpass, "getpass", side_effect=lambda prompt: reply(secrets, prompt)), \
                mock.patch.object(wizard.sys.stdin, "isatty", return_value=True):
            code = wizard.main(list(args), dict(env), self.ep, out, self.tmp / "instances")
        return code, out.getvalue(), prompts

    def test_a_failed_run_saves_the_answers_and_the_next_run_offers_them(self):
        env = {"INSTANCE_NAME": "demo", "AWS_TOOLS_NAME_PREFIX": "demo", "NOTES_REPO": "me/vault",
               "WRITE_HETZNER_TFVARS": "no"}
        code, out, _ = self.interactive(env, {"Server name": "my-host", "numeric Telegram": "424242"},
                                        {"Telegram bot token": ["bad", "bad", "bad"]})
        self.assertEqual(code, 1, out)
        draft = self.tmp / "instances/demo/setup-draft.json"
        self.assertIn("saved: run ./setup again", out)
        saved = json.loads(draft.read_text())
        self.assertEqual((saved["TS_HOSTNAME"], saved["TELEGRAM_ALLOWED_USERS"]), ("my-host", "424242"))
        for secret in ("bad", *GOOD.values()):
            self.assertNotIn(f'"{secret}"', draft.read_text())
        self.assertEqual(oct(draft.stat().st_mode & 0o777), "0o600")
        self.assertFalse((self.tmp / "instances/demo/demo.env").exists())
        env2 = {**env, "GITHUB_TOOLS_REPOS": "someone/public"}
        code, out, prompts = self.interactive(env2, secrets={"Telegram bot token": GOOD["tg"], "GitHub": GOOD["gh"]})
        self.assertEqual(code, 0, out)
        self.assertIn("Resuming", out)
        self.assertTrue(any("[my-host]" in p for p in prompts), prompts)
        self.assertIn("TS_HOSTNAME=my-host", self.env_file())
        self.assertIn("TELEGRAM_ALLOWED_USERS=424242", self.env_file())
        self.assertFalse(draft.exists())

    def test_the_draft_is_ignored_without_a_terminal(self):
        folder = self.tmp / "instances/demo"
        folder.mkdir(parents=True)
        (folder / "setup-draft.json").write_text(json.dumps({"TS_HOSTNAME": "stale"}))
        self.assertEqual(self.go()[0], 0)
        self.assertNotIn("stale", self.env_file())

    def test_a_corrupt_draft_is_ignored(self):
        folder = self.tmp / "instances/demo"
        folder.mkdir(parents=True)
        (folder / "setup-draft.json").write_text("{not json")
        code, out, _ = self.interactive(self.good_terminal_env(), secrets={"Telegram bot token": GOOD["tg"], "GitHub": GOOD["gh"]})
        self.assertEqual(code, 0, out)
        self.assertNotIn("Resuming", out)

    def good_terminal_env(self):
        return {"INSTANCE_NAME": "demo", "AWS_TOOLS_NAME_PREFIX": "demo", "NOTES_REPO": "me/vault",
                "TELEGRAM_ALLOWED_USERS": "424242", "GITHUB_TOOLS_REPOS": "someone/public", "WRITE_HETZNER_TFVARS": "no"}

    def test_the_aws_profile_is_picked_from_a_list_by_number(self):
        seen = []
        real = wizard.check_aws
        with mock.patch.object(wizard, "check_aws", side_effect=lambda ep, profile, *a: seen.append(profile) or real(ep, profile, *a)):
            code, out, _ = self.interactive(self.good_terminal_env(), {"AWS profile": "2"},
                                            {"Telegram bot token": GOOD["tg"], "GitHub": GOOD["gh"]})
        self.assertEqual(code, 0, out)
        self.assertIn("1) work, 2) personal", out)
        self.assertEqual(seen, ["personal"])

    def test_a_number_outside_the_list_is_a_profile_name(self):
        seen = []
        real = wizard.check_aws
        with mock.patch.object(wizard, "check_aws", side_effect=lambda ep, profile, *a: seen.append(profile) or real(ep, profile, *a)):
            code, out, _ = self.interactive(self.good_terminal_env(), {"AWS profile": "123456789012"},
                                            {"Telegram bot token": GOOD["tg"], "GitHub": GOOD["gh"]})
        self.assertEqual((code, seen), (0, ["123456789012"]))

    def test_a_pasted_token_is_never_saved_or_shown_again(self):
        token = "hcloud_" + "A1b2C3d4" * 6
        env = {**self.good_terminal_env(), "TELEGRAM_ALLOWED_USERS": "424242"}
        code, out, _ = self.interactive(env, {"Server name": token, "Budget names": token})
        self.assertEqual(code, 1)
        self.assertIn("lowercase letters", out)
        draft = self.tmp / "instances/demo/setup-draft.json"
        self.assertTrue(not draft.exists() or token not in draft.read_text())
        self.assertNotIn(token, out)
        # a free-text answer with no check that looks like a token is not remembered either
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text(json.dumps({"AWS_TOOLS_BUDGETS": token, "TS_HOSTNAME": "kept"}))
        code, out, prompts = self.interactive(env, secrets={"Telegram bot token": GOOD["tg"], "GitHub": GOOD["gh"]})
        self.assertEqual(code, 0, out)
        self.assertNotIn(token, "".join(prompts) + out)
        self.assertIn("TS_HOSTNAME=kept", self.env_file())

    def test_a_non_interactive_run_never_touches_the_draft(self):
        folder = self.tmp / "instances/demo"
        folder.mkdir(parents=True)
        draft = folder / "setup-draft.json"
        draft.write_text(json.dumps({"TS_HOSTNAME": "earlier"}))
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(json.loads(draft.read_text()), {"TS_HOSTNAME": "earlier"})
        code, out = self.go({"TELEGRAM_BOT_TOKEN": "123456:bad-telegram", "HERMES_SETUP_OVERWRITE": "1"})
        self.assertEqual(code, 1)
        self.assertNotIn("saved: run ./setup", out)
        self.assertEqual(json.loads(draft.read_text()), {"TS_HOSTNAME": "earlier"})

    def test_a_hostname_must_be_a_hostname(self):
        for bad in ("my_host x", "UPPER", "-lead", "a" * 64):
            code, out = self.go({"TS_HOSTNAME": bad})
            self.assertEqual((code, "lowercase letters" in out), (1, True), bad)

    def test_the_region_is_reported_and_a_foreign_one_is_flagged(self):
        code, out = self.go()
        self.assertIn("ok region eu-central-1", out)
        code, out = self.go({"FAKE_AWS_REGION": "us-east-1", "HERMES_SETUP_OVERWRITE": "1"})
        self.assertEqual(code, 0)
        self.assertIn("region us-east-1: the AWS tools read eu-central-1 only", out)
        code, out = self.go({"FAKE_AWS_REGION": "", "HERMES_SETUP_OVERWRITE": "1"})
        self.assertIn("no region set", out)

    def test_tfvars_are_written_from_the_answers(self):
        key = self.tmp / "key.pub"
        key.write_text("ssh-ed25519 AAAA test\n")
        code, out = self.go({"WRITE_HETZNER_TFVARS": "yes", "TS_HOSTNAME": "my-host", "SSH_PUBLIC_KEY_FILE": str(key),
                             "SSH_ALLOWED_IP": "8.8.8.8", "HCLOUD_LOCATION": "nbg1"})
        self.assertEqual(code, 0, out)
        text = (self.tmp / "instances/demo/hetzner.tfvars").read_text()
        for line in ('name                = "my-host"', 'firewall_name       = "my-host-ssh"', 'ssh_key_name        = "mac-my-host"',
                     f'ssh_public_key_file = "{key}"', 'server_type         = "cx23"', 'location            = "nbg1"',
                     'ssh_allowed_cidrs = ["8.8.8.8/32"]'):
            self.assertIn(line, text)
        self.assertNotIn("<", text.replace("<host>", "").split("\n", 1)[1])
        self.assertIn("terraform plan", out)
        self.assertNotIn("make an Ubuntu 24.04 server", out)

    def test_tfvars_need_a_public_ip_and_a_real_key_and_never_overwrite(self):
        key = self.tmp / "key.pub"
        key.write_text("x")
        base = {"WRITE_HETZNER_TFVARS": "yes", "SSH_PUBLIC_KEY_FILE": str(key)}
        for ip in ("10.0.0.5", "nonsense", ""):
            code, out = self.go({**base, "SSH_ALLOWED_IP": ip})
            self.assertEqual(code, 1, ip)
        code, out = self.go({**base, "SSH_ALLOWED_IP": "8.8.8.8", "SSH_PUBLIC_KEY_FILE": str(self.tmp / "missing.pub")})
        self.assertEqual((code, "no such file" in out), (1, True))
        self.assertFalse((self.tmp / "instances/demo/hetzner.tfvars").exists())
        self.assertEqual(self.go({**base, "SSH_ALLOWED_IP": "8.8.8.8"})[0], 0)
        mine = self.tmp / "instances/demo/hetzner.tfvars"
        mine.write_text("mine\n")
        code, out = self.go({**base, "SSH_ALLOWED_IP": "8.8.4.4", "HERMES_SETUP_OVERWRITE": "1"})
        self.assertEqual(code, 0, out)
        self.assertEqual(mine.read_text(), "mine\n")
        self.assertIn("left as it is", out)

    def test_a_hetzner_token_alone_does_not_break_a_scripted_run(self):
        self.env.pop("WRITE_HETZNER_TFVARS")
        code, out = self.go()
        self.assertEqual(code, 0, out)
        self.assertFalse((self.tmp / "instances/demo/hetzner.tfvars").exists())

    def test_tfvars_refuse_hcl_metacharacters_and_make_a_relative_key_absolute(self):
        key = self.tmp / "key.pub"
        key.write_text("x")
        base = {"WRITE_HETZNER_TFVARS": "yes", "SSH_ALLOWED_IP": "8.8.8.8"}
        for bad in ('/tmp/${path}.pub', '/tmp/a"b.pub', "/tmp/a\\b.pub", "/tmp/a%{b}.pub"):
            code, out = self.go({**base, "SSH_PUBLIC_KEY_FILE": bad})
            self.assertEqual((code, "use only letters" in out), (1, True), bad)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            code, out = self.go({**base, "SSH_PUBLIC_KEY_FILE": "key.pub"})
            expected = os.path.abspath("key.pub")
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0, out)
        self.assertIn(f'ssh_public_key_file = "{expected}"', (self.tmp / "instances/demo/hetzner.tfvars").read_text())

    def test_check_passes_on_a_file_the_wizard_wrote(self):
        self.assertEqual(self.go()[0], 0)
        code, out = self.go(args=["--check", "demo"])
        self.assertEqual(code, 0, out)
        for line in ("the file is complete", "AWS account 111122223333", "ok region eu-central-1", "Telegram bot @good_bot",
                     "Hetzner", "GitHub token accepted", "All checks passed"):
            self.assertIn(line, out)

    def test_check_without_secrets_says_what_it_skipped(self):
        self.assertEqual(self.go()[0], 0)
        code, out = self.go({"TELEGRAM_BOT_TOKEN": "", "GITHUB_TOKEN": "", "HCLOUD_TOKEN": ""}, args=["--check", "demo"])
        self.assertEqual(code, 0, out)
        self.assertIn("Telegram: not checked (TELEGRAM_BOT_TOKEN is not in the environment)", out)

    def test_check_reports_every_problem_and_never_prints_a_secret(self):
        self.assertEqual(self.go()[0], 0)
        path = self.tmp / "instances/demo/demo.env"
        text = path.read_text().replace("AWS_ACCOUNT_ID=111122223333", "AWS_ACCOUNT_ID=12").replace("ENABLE_GITHUB=yes", "ENABLE_GITHUB=maybe")
        text = "\n".join(line for line in text.splitlines() if not line.startswith("NOTES_REPO=")) + "\nSTRAY=1\n"
        path.write_text(text)
        code, out = self.go({"TELEGRAM_BOT_TOKEN": "123456:bad-telegram"}, args=["--check", "demo"])
        self.assertEqual(code, 1)
        for line in ("NOTES_REPO is missing", "ENABLE_GITHUB must be yes or no", "AWS_ACCOUNT_ID: an AWS account ID",
                     "STRAY is not in example.env", "Telegram: Telegram refused the bot token", "problem(s) found"):
            self.assertIn(line, out)
        self.assertNotIn("bad-telegram", out)

    def test_check_flags_the_wrong_account_and_a_missing_file(self):
        self.assertEqual(self.go()[0], 0)
        code, out = self.go({"FAKE_AWS_MODE": "bad"}, args=["--check", "demo"])
        self.assertEqual((code, "AWS: AWS refused" in out), (1, True))
        code, out = self.go(args=["--check", "nothing"])
        self.assertEqual((code, "there is no instance file" in out), (1, True))
        code, out = self.go(args=["--check", "../etc"])
        self.assertEqual(code, 1)

    def test_check_reads_the_file_the_way_bash_does(self):
        self.assertEqual(self.go()[0], 0)
        path = self.tmp / "instances/demo/demo.env"
        text = path.read_text().replace("NOTES_REPO=me/vault", "NOTES_REPO=me/vault touch /tmp/pwned")
        path.write_text(text + "touch /tmp/also\n")
        code, out = self.go(args=["--check", "demo", "--offline"])
        self.assertEqual(code, 1)
        self.assertIn("NOTES_REPO holds 3 words", out)
        self.assertIn("is not KEY=value", out)
        path.write_text(text.replace("NOTES_REPO=me/vault touch /tmp/pwned", "NOTES_REPO='me/vault"))
        code, out = self.go(args=["--check", "demo", "--offline"])
        self.assertEqual((code, "unclosed quote" in out), (1, True))
        self.assertNotIn("unexpected error", out)

    def test_check_refuses_a_name_that_climbs_out_of_instances(self):
        self.assertEqual(self.go()[0], 0)
        (self.tmp / "x").mkdir()
        (self.tmp / "x.env").write_text((self.tmp / "instances/demo/demo.env").read_text())
        code, out = self.go(args=["--check", "../x", "--offline"])
        self.assertEqual((code, "All checks passed" in out), (1, False))

    def test_check_works_offline_without_the_cli(self):
        self.assertEqual(self.go()[0], 0)
        self.ep.aws = str(self.tmp / "no-such-aws")
        Fake.calls.clear()
        code, out = self.go(args=["--check", "demo", "--offline"])
        self.assertEqual(code, 0, out)
        self.assertFalse(Fake.calls)

    def test_the_launcher_runs(self):
        run = subprocess.run([str(wizard.REPO / "setup"), "--list-modules"], capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("ENABLE_GITHUB", run.stdout)


if __name__ == "__main__":
    os.environ.pop("AWS_PROFILE", None)
    unittest.main()
