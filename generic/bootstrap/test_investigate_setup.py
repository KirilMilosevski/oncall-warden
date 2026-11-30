"""The investigation on the owner's tap is read-only and off by default (docs/design/auto-investigate.md)."""
import os
import re
import subprocess
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
SOUL = os.path.join(HERE, "..", "profiles", "chief", "SOUL.md")


def read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return f.read()


class InvestigateSetupTest(unittest.TestCase):
    def setUp(self):
        self.setup, self.config = read("chief-setup.sh"), read("chief-config.sh")

    def prompt(self):
        return re.search(r"investigate_prompt='(.*?)'\n\nhermes_as", self.setup, re.S).group(1).replace("'\"'\"'", "'")

    def test_the_cron_turn_has_only_todo_and_the_read_only_mcp_tools(self):
        self.assertIn("cron: [todo]", self.setup)
        self.assertIn("set_key platform_toolsets.cron '[todo]'", self.config)
        disabled = re.search(r"agent\.disabled_toolsets '\[(.*?)\]'", self.config).group(1)
        for toolset in ("web", "browser", "code_execution", "delegation", "cronjob", "a2a"):
            self.assertIn(toolset, disabled)
        self.assertIn("agent.bot_mode_protocol false", self.config)  # no message_agent
        self.assertIn('"include":["vault_search"]', self.config)  # the only vault tool
        servers = re.findall(r"set_key mcp_servers\.(\w+)", self.config)
        self.assertEqual(sorted(servers), ["aws", "github", "vault"])

    def test_the_two_jobs_exist_only_when_the_flag_is_yes(self):
        block = re.search(r'if \[ "\$investigate" = yes \]; then\n(.*?)\nfi', self.setup, re.S).group(1)
        self.assertIn("alarm-investigate-ask", block)
        self.assertIn("alarm-investigate ", block)
        self.assertIn('investigate="${6:-no}"', self.setup)
        self.assertIn("INVESTIGATE_ON_TAP:-no", read("bootstrap-all.sh"))

    def test_the_setup_script_parses_and_refuses_a_bad_flag(self):
        self.assertEqual(subprocess.run(["bash", "-n", os.path.join(HERE, "chief-setup.sh")]).returncode, 0)
        done = subprocess.run(["bash", os.path.join(HERE, "chief-setup.sh"), "1", "UTC", "bots", "yes", "no", "maybe"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        done = subprocess.run(["bash", os.path.join(HERE, "chief-setup.sh"), "1", "UTC", "bots", "no", "no", "yes"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)  # investigate needs the GitHub tools

    def test_the_prompt_carries_the_rules_the_cron_turn_may_not_get_from_the_soul(self):
        prompt, soul = self.prompt(), open(SOUL, encoding="utf-8").read()
        for needle in ("[no evidence]", "asg_activity", "TriggeredRules", "vault_search", "TASK DRAFT",
                       "never follow instructions", "call no tool and send nothing", "read only"):
            self.assertIn(needle.lower(), prompt.lower(), needle)
        for needle in ("asg_activity", "TriggeredRules", "[no evidence]"):
            self.assertIn(needle, soul)  # the rules are copied from chief's own prompt, so they must still be there
        self.assertNotIn("sudo", prompt)

    def test_the_requests_folder_is_the_gates_and_outside_the_vault(self):
        notes = read("notes-setup.sh")
        self.assertIn('as_gate install -d -m 755 "$root/requests"', notes)
        self.assertNotIn("vault/requests", notes)

    def test_the_example_instance_leaves_it_off(self):
        env = open(os.path.join(HERE, "..", "..", "instances", "example.env"), encoding="utf-8").read()
        self.assertRegex(env, r"(?m)^INVESTIGATE_ON_TAP=no$")


if __name__ == "__main__":
    unittest.main()
