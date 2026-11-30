"""What every caller's mask must do, written once. The coder gate runs `gate_contract` against its own `mask`
and the AWS, GitHub and vault tools run `tool_contract` against theirs, so a caller cannot drift from the shared
rules unnoticed. Needs requirements-dev.txt (Hypothesis)."""
import os
import re
import string
import unittest

from hypothesis import example, given, settings, strategies as st

# The same examples every run, so a failure is a bug, never a flake. HYPOTHESIS_PROFILE=explore searches afresh.
settings.register_profile("verify", derandomize=True, database=None, deadline=None, max_examples=300)
settings.register_profile("explore", deadline=None, max_examples=5000)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "verify"))

# Log-shaped text: the words, separators and placeholders the mask's rules react to, between random runs.
PIECES = st.sampled_from(["password", "token", "PASS", "secret", "cookie", "=", ":", " ", " ", "\n", "/", "-", "_",
                          "Bearer ", "AKIA", "ghp_", "github_pat_", "eyJ", ".", '"', "'", "://u:", "@",
                          "--password ", "[masked]", "[long-value]", "[token]", "cmd/svc/grpc/", "arn:aws:sns:eu-west-1:",
                          "arn%3Aaws%3Asqs%3A", "123456789012", "%22", "\\n"])
RUNS = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", min_size=1, max_size=45)
LOGISH = st.one_of(st.lists(st.one_of(PIECES, RUNS), max_size=25).map("".join), st.text(max_size=300))

# Values that start with a known token shape, so an earlier rule in the same pass puts a placeholder there.
TOKEN_STARTS = st.sampled_from(["ghp_" + "Ab3d" * 9, "AKIAIOSFODNN7EXAMPLE", "sk-ant-api03-" + "Ab1_" * 6,
                                "eyJabcdefgh.eyJabcdefgh.abcdefghij"])
NAMES = st.sampled_from(["password=", "DB_PASSWORD: ", "token=", "aws_secret=", "SECRET=", "--token ", "--password "])
VARIABLES = st.sampled_from(["DB_PASSWORD", "SSHPASS", "db_pass", "API_KEY", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN",
                             "session_cookie", "PGPASSWORD"])
# A tail that is part of a name (passwo, cookie) would be found in the kept name, not in a leaked value.
KEPT = "db_password aws_secret_access_key github_token session_cookie sshpass db_pass api_key pgpassword"
TAILS = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=6, max_size=20).filter(
    lambda tail: tail not in KEPT)


def mask_contract(mask):
    """A TestCase of the contract for one caller's mask, to subclass: `class MaskProperties(mask_contract(at.mask))`.
    Built per caller: Hypothesis refuses one test function shared by two test classes."""

    class MaskContract(unittest.TestCase):
        @given(LOGISH)
        # Found by the explore profile: a quoted value lost its quotes, so a second pass took the word after it,
        # and a flag's dash-led value became [long-value], which a second pass turned into [masked].
        @example('password="x"password')
        @example("--password -passwordpasswordpassword")
        @example("--password -AAAAAAAAAAAAAAAAAAAAAAAAA.x")
        # With the identifier flag on, a placeholder next to a word made a boundary the first pass did not see.
        @example("123456789012Bearer password")
        def test_masking_twice_changes_nothing(self, text):
            # CI lines are masked in log_excerpt and again in ci_text; a second pass must not hide more.
            once = mask(text)
            self.assertEqual(mask(once), once)

        @given(NAMES, TOKEN_STARTS, st.sampled_from(":@/#%!.~"), TAILS)
        # Found in review: the tail after [github-token] showed.
        @example("password=", "ghp_" + "Ab3d" * 9, ":", "hunter2")
        def test_a_value_after_a_secret_name_never_shows_however_it_starts(self, name, start, sep, tail):
            self.assertNotIn(tail, mask(f"x {name}{start}{sep}{tail} y"))

        @given(VARIABLES, st.sampled_from(["=", ": ", " = "]), TAILS)
        def test_a_value_after_a_whole_variable_name_never_shows(self, name, gap, tail):
            self.assertNotIn(tail, mask(f"env {name}{gap}{tail}\nnext line"))

        @given(st.sampled_from(["postgres", "mysql", "redis", "https", "amqp"]), TAILS)
        def test_a_password_in_a_url_never_shows(self, scheme, tail):
            self.assertEqual(mask(f"connect {scheme}://app:{tail}@db:5432/x failed"),
                             f"connect {scheme}://app:[masked]@db:5432/x failed")

        def test_secrets_the_old_tool_lists_let_through(self):
            cases = {
                "DB_PASSWORD=hunter2xyz": "DB_PASSWORD=[masked]",
                "SSHPASS=hunter2xyz": "SSHPASS=[masked]",
                "postgres://app:hunter2xyz@db:5432/x": "postgres://app:[masked]@db:5432/x",
                "GITHUB_TOKEN=ghp_" + "Ab3d" * 9: "GITHUB_TOKEN=[masked]",
                "leaked ghp_" + "Ab3d" * 9 + " in a log": "leaked [github-token] in a log",
                "mysql --password hunter2xyz": "mysql --password [masked]",
            }
            for raw, shown in cases.items():
                self.assertEqual(mask(raw), shown, raw)

        @given(st.sampled_from(["k", "sid", "request_id", "X-Amz-Signature"]),
               st.text(alphabet=string.ascii_letters + string.digits + "+/", min_size=43, max_size=43))
        def test_a_long_random_value_after_an_unknown_name_never_shows(self, name, value):
            # 32 random bytes in base64, with its padding: after any name, in a URL's query or alone.
            for text in (f"{name}={value}=", f"GET /x?{name}={value}=&next=1", f"{value}="):
                self.assertNotIn(value[:12], mask(text), text)

    return MaskContract


def gate_contract(mask):
    """The contract for the coder gate's mask, which also keeps what a person reads in a CI card."""

    class GateContract(mask_contract(mask)):
        def test_a_name_with_no_value_leaves_the_next_line_alone(self):
            for text in ("password:\nnext line stays", "$ jest --passWithNoTests\nPASS src/a.spec.ts (7 s)"):
                self.assertEqual(mask(text), text)

        def test_names_and_paths_stay_readable(self):
            for text in ("services/ledger/pkg/common/tracing/response-timing.middleware.py:86",
                         "PaymentGatewayServiceIntegrationTestSuite failed", "bypass=1 compass: north"):
                self.assertEqual(mask(text), text)

        def test_a_short_value_after_an_unknown_name_is_masked_with_its_name(self):
            # `=` is a key character, so name and value are one run of 24 or more and go together.
            for text in ("sid=Zx7Lm2PvR9tYw4Kc8Jd1", "SESSION_ID=Zx7Lm2PvR9tYw4Kc8Jd1Hs6",
                         "client_sig=3f2a9c1d4e5b6a7f8091a2b", "NPM_AUTH=npm_Zx7Lm2PvR9tYw4Kc8Jd"):
                self.assertEqual(mask(f"x {text} y"), "x [long-value] y", text)

    return GateContract


# The lists the tools carried on main before they shared hermes_mask.py, copied here as the reference: the AWS
# tools' list, and the GitHub and vault tools' list, which also had the GitHub-token rule.
OLD_AWS_MASKS = [
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[aws-key]"),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"), "[jwt]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 [token]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|cookie)"
                r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+"), r"\1\2[masked]"),
    (re.compile(r"[A-Za-z0-9+/_-]{40,}={0,2}"), "[long-value]"),
]
OLD_GITHUB_MASKS = [OLD_AWS_MASKS[0],
                    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,})"), "[github-token]"),
                    *OLD_AWS_MASKS[1:]]


def old_mask(text, masks):
    for pattern, replacement in masks:
        text = pattern.sub(replacement, text)
    return text


# Never part of the text around a planted secret, so finding the secret in the output means it shows.
SECRETS = st.text(alphabet="XZ0123456789xz", min_size=6, max_size=60)
GLUE = st.sampled_from(["", "", "-", "_", "/", "+", "=", "ghp_", "sk-ant-api03-", "AKIA", "eyJ", "github_pat_"])
BEFORE = st.sampled_from(["", " ", "=", ": ", ":\n    ", " =\n", '="', ": '", "Bearer ", "Bearer\n", "://u:", "--token ",
                          "password:\n", "secret = ", "token=", "api_key: ", "cookie=", "DB_PASSWORD=", "sid="])
AFTER = st.sampled_from(["", " ", "\n", '"', "'", "@host", ";", "=", "==", ".x", ":tail"])
AROUND = st.lists(st.one_of(PIECES, st.text(alphabet="abcdefghijklmnopqrstuvw", min_size=1, max_size=45)),
                  max_size=8).map("".join)


def tool_contract(mask):
    """The contract for a tool's mask (AWS, GitHub, vault): the shared checks, and nothing the tool masked on
    main shows now."""

    class ToolContract(mask_contract(mask)):
        @given(AROUND, BEFORE, GLUE, SECRETS, GLUE, SECRETS, AFTER, AROUND)
        # A token rule ahead of the long run would cut a 40-character run and show the rest of it.
        @example("", "", "", "X" * 30, "sk-ant-api03-", "Z" * 24, "", "")
        @example("", "", "ghp_", "X" * 24, "_", "Z" * 30, "", "")
        @example("", "Bearer\n", "", "X0Z1X2Z3", "", "", "", "")
        @example("", "password:\n    ", "", "X0Z1X2Z3X4", "", "", "", "")
        def test_nothing_the_old_tool_lists_masked_shows(self, head, before, glue, first, joint, second, after, tail):
            text = f"{head}{before}{glue}{first}{joint}{second}{after}{tail}"
            shown = mask(text)
            for masks in (OLD_AWS_MASKS, OLD_GITHUB_MASKS):
                was = old_mask(text, masks)
                for secret in (first, second):
                    if secret and secret not in was:
                        self.assertNotIn(secret, shown, (text, was))

        def test_a_value_on_the_line_below_its_name_is_masked(self):
            self.assertEqual(mask("password:\n    hunter2xyz"), "password:\n    [masked]")
            self.assertEqual(mask("secret =\nzzzTopSecret1 next"), "secret =\n[masked] next")

        def test_every_run_of_40_or_more_is_masked_even_one_that_reads_as_words(self):
            for run in ("my-release-token-for-the-payments-service_v2", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                        "3f2a9c1d4e5b6a7f8091a2b3c4d5e6f708192a3b", "q0Zx7+Lm2PvR9tYw4Kc8Jd1Hs6Nb3Vf5Ga0Ue/XiOoM="):
                self.assertEqual(mask(f"key {run} end"), "key [long-value] end")

        def test_ids_stay_readable(self):
            for text in ("(service api) (task 1dc5c17a4f0e4b6a8c2f9d3e7a1b5c60) failed container health checks.",
                         "REPORT RequestId: 8f3b2a10-5c4d-4e6f-9a7b-0c1d2e3f4a5b Duration: 12.3 ms",
                         "request_id=3f2a1b4c-1111-2222-3333-444455556666 trace_id=1dc5c17a4f0e4b6a8c2f9d3e7a1b5c60 "
                         "status=500", "glpat-AbCdEf0123456789xyZQ", "bypass=1 compass: north"):
                self.assertEqual(mask(text), text)

    return ToolContract
